"""Source-scoped incidents. Polls, evidence and checkpoints share one transaction."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, Column, Integer, String, Table, select
from sqlalchemy.dialects.sqlite import insert

from .actions import FAILED_ACTION
from .engine import NEGATIVE
from .knowledge import KB
from .storage import metadata, source_state
from .telemetry import elapsed
from .tracing import failure

cases = Table(
    "incidents",
    metadata,
    Column("id", String, primary_key=True),
    Column("source", String, nullable=False, index=True),
    Column("state", JSON, nullable=False),
)
activity = Table(
    "incident_activity",
    metadata,
    Column("seq", Integer, primary_key=True),
    Column("incident", String, nullable=False, index=True),
    Column("report", String, index=True),
    Column("data", JSON, nullable=False),
)


class Bridge(BaseModel):
    """Bounded recent failures in the private source checkpoint."""

    token: str
    request: str
    parent: str
    service: str
    time: str
    start: str
    case: str
    report: str
    line: str


class Change(BaseModel):
    kind: Literal["failure", "impact", "recovery", "investigate", "resolve", "reopen"]
    time: str
    service: str = ""
    report: str | None = None
    line: str = ""
    batch: int = 0
    detail: str = ""
    severity: str = ""
    late: bool = False
    previous_report: str = ""
    previous_line: str = ""


class Incident(BaseModel):
    id: str
    source: str
    service: str
    rule: str
    title: str
    state: Literal["open", "investigating", "recovering", "resolved"] = "open"
    revision: str = ""
    severity: str = "medium"
    failures: int = 0
    impacts: int = 0
    recurrences: int = 0
    batches: int = 0
    first_seen: str = ""
    last_seen: str = ""
    updated: str = ""
    latest_report: str = ""
    services: list[str] = []

    def apply(self, change: Change):
        if change.kind in ("failure", "impact"):
            # Only dated records can establish late delivery across days.
            change.late = len(change.time) >= 19 and bool(
                elapsed(change.time, self.last_seen)
            )
            if not change.late and self.state in ("recovering", "resolved"):
                self.state = "open"
                self.recurrences += 1
            if change.kind == "failure":
                self.failures += 1
            else:
                self.impacts += 1
            if change.severity == "critical":
                self.severity = "critical"
            elif self.severity != "critical" and (
                change.severity == "high" or self.failures >= 2
            ):
                self.severity = "high"
        else:
            self.state = {
                "recovery": "recovering",
                "investigate": "investigating",
                "resolve": "resolved",
                "reopen": "open",
            }[change.kind]
        if change.report:
            if not self.first_seen:
                self.first_seen = change.time
            if not change.late:
                self.last_seen = change.time
            if change.report != self.latest_report:
                self.batches += 1
                self.latest_report = change.report
            if change.service and change.service not in self.services:
                self.services.append(change.service)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["investigate", "resolve", "reopen"]
    revision: str


class Conflict(Exception):
    pass


def save(conn, case: Incident, updates: list[Change]):
    if updates:
        conn.execute(
            activity.insert(),
            [
                dict(incident=case.id, report=row.report, data=row.model_dump())
                for row in updates
            ],
        )
    case.revision = uuid4().hex
    case.updated = datetime.now(UTC).isoformat()
    state = case.model_dump()
    conn.execute(
        insert(cases)
        .values(id=case.id, source=case.source, state=state)
        .on_conflict_do_update(index_elements=[cases.c.id], set_={"state": state})
    )


def case_id(source, service, rule):
    return uuid5(NAMESPACE_URL, json.dumps([source, service, rule])).hex


def load_cases(conn, source=None):
    query = select(cases.c.state)
    if source:
        query = query.where(cases.c.source == source)
    return [Incident.model_validate(row) for row in conn.scalars(query)]


def board(store):
    with store.engine.connect() as conn:
        rows = load_cases(conn)
    return sorted(rows, key=lambda item: item.updated, reverse=True)


def timeline(conn, key):
    stmt = (
        select(activity.c.data)
        .where(activity.c.incident == key)
        .order_by(activity.c.seq)
    )
    return [Change.model_validate(row) for row in conn.scalars(stmt)]


def detail(store, key):
    with store.engine.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        row = conn.scalar(select(cases.c.state).where(cases.c.id == key))
        if not row:
            return None
        return {"incident": row, "activity": timeline(conn, key)}


def transition(store, key, action: Action):
    with store.engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        state = conn.scalar(select(cases.c.state).where(cases.c.id == key))
        if not state:
            return None
        case = Incident.model_validate(state)
        allowed = {
            "investigate": {"open"},
            "resolve": {"open", "investigating", "recovering"},
            "reopen": {"resolved"},
        }
        if case.revision != action.revision or case.state not in allowed[action.action]:
            raise Conflict
        change = Change(
            kind=action.action,
            time=datetime.now(UTC).isoformat(),
            detail={
                "investigate": "Investigation started",
                "resolve": "Resolution confirmed by operator",
                "reopen": "Reopened by operator",
            }[action.action],
        )
        case.apply(change)
        if change.kind == "resolve":
            clear_trail(conn, {case.id}, case.source)
        save(conn, case, [change])
        return case


def matches_recovery(event, case):
    if (
        case.state not in ("open", "investigating")
        or event.invalid_time
        or event.level not in ("INFO", "OTHER")
    ):
        return False
    gap = elapsed(case.last_seen, event.time)
    if not gap or gap > 86400:
        return False
    if case.rule.startswith("http "):
        return bool(
            event.http
            and 200 <= event.http.status < 300
            and case.rule == "http " + event.http.route
        )
    if (
        event.level != "INFO"
        or (event.http and event.http.status >= 400)
        or case.rule not in KB.rules
        or FAILED_ACTION.search(event.message)
        or NEGATIVE.search(event.message)
    ):
        return False
    return bool(KB.rules[case.rule].matchers["recovery"].search(event.message))


def track(conn, cursor, report, report_id):
    """Reduce the batch in file order. Never compare report-local T1/R1 labels."""
    analysis = report.analysis
    tokens = analysis._tokens
    previous = load_cases(conn, cursor.name)
    index = {item.id: item for item in previous}
    by_service = defaultdict(list)
    for item in previous:
        by_service[item.service].append(item)
    pending = defaultdict(list)
    hits = defaultdict(list)
    for episode in analysis.assessment.episodes:
        for line in episode.hits:
            hits[line].append(episode.rule)
    trail = [entry for entry in cursor.trail if entry.case in index]

    def record(item, event, kind, message, predecessor=None, severity=""):
        change = Change(
            kind=kind,
            time=event.time,
            service=event.service,
            detail=message,
            line=event.id,
            batch=cursor.batches,
            report=report_id,
            severity=severity,
            previous_report=predecessor.report if predecessor else "",
            previous_line=predecessor.line if predecessor else "",
        )
        item.apply(change)
        pending[item.id].append(change)
        return change

    for event in analysis.events:
        if event.excluded:
            continue
        ctx = event.context
        token = tokens.get(ctx.key, "")
        request = tokens.get(ctx.request, "")
        svc = event.service
        if not failure(event):
            if token and event.http and 200 <= event.http.status < 300:
                trail = [b for b in trail if (b.token, b.service) != (token, svc)]
            if event.time:
                for item in by_service[svc]:
                    if matches_recovery(event, item):
                        record(
                            item,
                            event,
                            "recovery",
                            "Matching recovery signal. Verify sustained health.",
                        )
                        trail = [b for b in trail if b.case != item.id]
            continue
        # A common ID without the name of the failed upstream is only context.
        predecessor = None
        if (
            token
            and ctx.dependency
            and svc
            and svc != ctx.dependency
            and not event.invalid_time
        ):
            candidate = next(
                (
                    b
                    for b in reversed(trail)
                    if b.token == token and b.service == ctx.dependency
                ),
                None,
            )
            if candidate:
                gap = elapsed(candidate.start, event.time)
                delay = elapsed(candidate.time, event.time)
                span = tokens.get(ctx.span, "")
                if (
                    gap is not None
                    and gap <= 300
                    and delay
                    and not (
                        candidate.request and request and candidate.request != request
                    )
                    and not (candidate.parent and span and candidate.parent != span)
                    and index[candidate.case].state in ("open", "investigating")
                ):
                    predecessor = candidate
        if predecessor:
            item = index[predecessor.case]
            message = (
                f"Failed {delay:g} s after {predecessor.service} on the same request."
            )
            if event.http:
                message += f" HTTP {event.http.status}."
            change = record(item, event, "impact", message, predecessor)
        else:
            if event.http:
                rule = "http " + event.http.route
                title = event.http.route + " returned 5xx"
            elif hits[event.id]:
                rule = max(hits[event.id], key=lambda k: KB.rules[k].weight)
                title = KB.rules[rule].title
            else:
                rule = "other " + (event.operation or "error")
                title = f"{event.operation or 'Unclassified'} failure"
            key = case_id(cursor.name, svc, rule)
            if key not in index:
                index[key] = Incident(
                    id=key, service=svc, source=cursor.name, rule=rule, title=title
                )
                by_service[svc].append(index[key])
            item = index[key]
            important = rule in KB.rules and KB.rules[rule].high_impact
            priority = (
                "critical" if event.critical else "high" if important else "medium"
            )
            change = record(item, event, "failure", title, severity=priority)
        if token and svc and event.time and not event.invalid_time and not change.late:
            trail.append(
                Bridge(
                    token=token,
                    request=request or (predecessor.request if predecessor else ""),
                    parent=tokens.get(ctx.parent, ""),
                    service=svc,
                    time=event.time,
                    start=predecessor.start if predecessor else event.time,
                    case=item.id,
                    report=report_id,
                    line=event.id,
                )
            )
            trail = trail[-256:]
    cursor.trail = trail
    for key, updates in pending.items():
        save(conn, index[key], updates)
    return bool(pending)


def remove_evidence(conn, ids):
    """Replay retained evidence on explicit history deletion, including chained impacts."""
    removed = set(ids)
    affected = set(
        conn.scalars(select(activity.c.incident).where(activity.c.report.in_(ids)))
    )
    if not affected:
        return
    for key in affected:
        old = Incident.model_validate(
            conn.scalar(select(cases.c.state).where(cases.c.id == key))
        )
        item = Incident(
            id=key,
            source=old.source,
            service=old.service,
            title=old.title,
            rule=old.rule,
        )
        rows = timeline(conn, key)
        conn.execute(activity.delete().where(activity.c.incident == key))
        retained = []
        seen = set()
        for row in rows:
            if row.report in removed or (not item.failures and row.kind != "failure"):
                continue
            if (
                row.previous_report
                and (row.previous_report, row.previous_line) not in seen
            ):
                continue
            if row.report:
                seen.add((row.report, row.line))
            item.apply(row)
            retained.append(row)
        if retained:
            save(conn, item, retained)
        else:
            conn.execute(cases.delete().where(cases.c.id == key))
    clear_trail(conn, affected)


def clear_trail(conn, affected, source=None):
    # Invalidate in-flight readers so stale bridges cannot reappear after a write.
    query = select(source_state)
    if source:
        query = query.where(source_state.c.name == source)
    for row in conn.execute(query).all():
        state = row.state
        if any(b["case"] in affected for b in state.get("trail", [])):
            state["trail"] = [b for b in state["trail"] if b["case"] not in affected]
            state["version"] = row.version + 1
            conn.execute(
                source_state.update()
                .where(source_state.c.name == row.name)
                .values(state=state, version=state["version"])
            )
