"""Rank specific failures across every sanitized event, then budget evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel

from .incident import DEPLOY, FAILED_ACTION
from .knowledge import KB, Category, Severity
from .telemetry import elapsed

if TYPE_CHECKING:
    from .analysis import Event


class Signal(BaseModel):
    rule: str
    service: str = ""
    category: Category
    title: str
    term: str
    score: int
    points: dict[str, int]
    matches: int
    errors: int
    severity: Severity
    reason: str
    evidence: list[str]
    observation: str
    check: str
    missing: str
    recovery: str | None = None
    last_match: str = ""


class Milestone(BaseModel):
    id: str
    label: str


class Assessment(BaseModel):
    version: str
    scanned: int
    ranked: list[Signal]
    timeline: list[Milestone]


@dataclass
class Cluster:
    key: str
    hits: list[tuple[int, str]] = field(default_factory=list)
    support: list[tuple[int, str]] = field(default_factory=list)
    diagnostic: set[int] = field(default_factory=set)
    recovery: int | None = None

    @property
    def last(self) -> int:
        return self.hits[-1][0]


# Interpret contextual cues only within a short, forward-moving window.
def nearby(events: list[Event], start: int, end: int) -> bool:
    if events[start].service != events[end].service or not 0 <= end - start <= 30:
        return False
    a, b = events[start].time, events[end].time
    if not a or not b:
        return True
    seconds = elapsed(a, b)
    return seconds is not None and seconds <= 300


NEGATIVE = re.compile(
    r"\b(?:no (?!space left|route to host|free blocks|such host)|without |zero |not (?:an? )?(?:experiencing|seeing) |false alarm|no longer|deprecated|health check passed|check passed|successfully completed|resolved successfully|no errors|working normally|operating normally)\b",
    re.I,
)
SPLIT = re.compile(r"[,;\n]|\b(?:but|however)\b", re.I)
RESET = re.compile(r"\b(?:connection )?pool (?:reset|restarted|reinitialized)\b", re.I)

RETRY = re.compile(r"\bretry (?:succeeded|successful)\b", re.I)


def collect(events: list[Event]) -> dict[tuple[str, str], Cluster]:
    groups: dict[tuple[str, str], Cluster] = {}
    for i, event in enumerate(events):
        if event.level not in {"WARN", "ERROR"}:
            continue
        # Only the most specific rule in each clause earns the vote. One vote
        # per event per rule prevents repeated words from inflating the score.
        seen = set()
        for clause in SPLIT.split(event.message):
            if not clause.strip() or NEGATIVE.search(clause):
                continue
            candidates = []
            for key, rule in KB.rules.items():
                if term := rule.match(clause):
                    candidates.append((rule.weight, len(term), key, term))
            if candidates:
                _, _, key, term = max(candidates)
                if key not in seen:
                    groups.setdefault((event.service, key), Cluster(key)).hits.append(
                        (i, term)
                    )
                    seen.add(key)
    for group in groups.values():
        link_context(events, group, groups)
    return groups


def link_context(
    events: list[Event], group: Cluster, groups: dict[tuple[str, str], Cluster]
) -> None:
    rule = KB.rules[group.key]
    begin = group.hits[0][0]
    for i in range(max(0, begin - 30), min(len(events), group.last + 31)):
        e = events[i]
        if (
            e.service != events[begin].service
            or e.level not in {"WARN", "ERROR", "INFO"}
            or NEGATIVE.search(e.message)
        ):
            continue
        if e.level in {"WARN", "ERROR"} and (
            term := rule.matchers["diagnostic"].search(e.message)
            or rule.matchers["support"].search(e.message)
        ):
            if any(
                nearby(events, min(i, h), max(i, h))
                for h, _ in group.hits
                if abs(i - h) <= 30
            ):
                group.support.append((i, term[0].lower()))
                if term.re is rule.matchers["diagnostic"]:
                    group.diagnostic.add(i)
        if i <= group.last or e.level != "INFO" or not nearby(events, group.last, i):
            continue
        # A generic retry can resolve only the immediately preceding single
        # rule. A health check or reset alone never closes an incident.
        retry = (
            i == group.last + 1
            and RETRY.search(e.message)
            and sum(g.last == group.last for g in groups.values()) == 1
        )
        if (
            group.recovery is None
            and not FAILED_ACTION.search(e.message)
            and (retry or rule.matchers["recovery"].search(e.message))
        ):
            group.recovery = i


def rank(events: list[Event], group: Cluster) -> Signal:
    rule = KB.rules[group.key]
    errors = [hit for hit in group.hits if events[hit[0]].level == "ERROR"]
    # Strong direct evidence wins over a later symptom of the same fault.
    index, term = max(
        group.hits,
        key=lambda h: (h[1] in rule.primary, events[h[0]].level == "ERROR", h[0]),
    )
    evidence = [events[index].id]
    # Prefer an independent mechanism clue over another copy of the error.
    supports = sorted(
        group.support,
        key=lambda hit: (hit[0] in group.diagnostic, hit[0]),
        reverse=True,
    )
    secondary = next((i for i, _ in supports + group.hits if i != index), None)
    if secondary is not None:
        evidence.append(events[secondary].id)
    points = {
        "specificity": rule.weight,
        "error": 2 if errors else 0,
        "repeat": min(3, len(group.hits) - 1),
        "context": min(2, len({t for _, t in supports})),
        "recovery": -6 if group.recovery is not None else 0,
    }
    if any(events[i].critical for i, _ in errors):
        severity, reason = (
            "critical",
            "A matching event carried an explicit fatal or critical level.",
        )
    elif len(errors) >= 2 or (errors and rule.high_impact):
        severity, reason = (
            "high",
            "Repeated matching errors."
            if len(errors) >= 2
            else "An explicit resource or dependency failure.",
        )
    elif errors:
        severity, reason = "medium", "One matching error."
    else:
        severity, reason = "low", "Only warnings matched this rule."
    title = rule.title
    observation = rule.observation
    direct_count = sum(t in rule.primary for _, t in group.hits)
    if direct_count:
        title = rule.primary_title or title
        if rule.primary_summary:
            observation = f"The logs show {direct_count} report{'s' if direct_count != 1 else ''} of {rule.primary_summary}."
    if group.diagnostic:
        observation += " " + rule.diagnostic_note
    return Signal(
        rule=group.key,
        service=events[index].service,
        title=title,
        category=rule.category,
        term=term,
        score=sum(points.values()),
        points=points,
        matches=len(group.hits),
        errors=len(errors),
        evidence=evidence,
        severity=severity,
        reason=reason,
        observation=observation,
        last_match=events[group.last].id,
        recovery=events[group.recovery].id if group.recovery is not None else None,
        check=rule.check,
        missing=rule.missing,
    )


def milestones(events: list[Event], lead: Cluster, signal: Signal) -> list[Milestone]:
    first, last = lead.hits[0][0], lead.last
    steps = {first: "First matching signal"}
    for i, e in enumerate(events):
        if e.id in signal.evidence:
            steps[i] = (
                "Primary evidence"
                if e.id == signal.evidence[0]
                else "Supporting evidence"
            )
    if lead.recovery is not None:
        steps[lead.recovery] = "Recovery signal"
    deploy = reset = success = impact = None
    failures = {}
    for i, e in enumerate(events):
        if (
            i < first
            and nearby(events, i, first)
            and e.level == "INFO"
            and not FAILED_ACTION.search(e.message)
            and DEPLOY.search(e.message)
        ):
            deploy = i
        if i < first or not nearby(events, min(last, i), max(last, i)):
            continue
        if (
            lead.key == "pool"
            and i > last
            and e.level == "INFO"
            and not FAILED_ACTION.search(e.message)
            and RESET.search(e.message)
            and not NEGATIVE.search(e.message)
        ):
            reset = i
        if match := e.http:
            route = match.route
            if match.status >= 500:
                failures[route] = i
                if impact is None:
                    impact = i
                if success is not None and route == success[1]:
                    success = None
            elif (
                200 <= match.status < 300
                and i > last
                and route in failures
                and nearby(events, failures[route], i)
            ):
                success = i, route
    if deploy is not None:
        steps[deploy] = "Earlier deployment"
    if success:
        impact = failures[success[1]]
    if impact is not None:
        steps.setdefault(impact, "Nearby HTTP 5xx")
    if reset is not None:
        steps[reset] = "Pool reset"
    if success:
        steps[success[0]] = "Same endpoint returned 2xx"
    return [
        Milestone(id=events[i].id, label=label) for i, label in sorted(steps.items())
    ]


def assess(events: list[Event]) -> tuple[Assessment, list[str]]:
    groups = collect(events)
    signals = [rank(events, group) for group in groups.values()]
    signals.sort(
        key=lambda s: (
            -s.score,
            -s.points["specificity"],
            -groups[s.service, s.rule].last,
            s.rule,
        )
    )
    ranked = signals[:3]
    timeline = (
        milestones(events, groups[ranked[0].service, ranked[0].rule], ranked[0])
        if ranked
        else []
    )
    selected = []
    if ranked:
        selected.extend(ranked[0].evidence)
        selected.extend(t.id for t in timeline if t.label != "Earlier deployment")
        selected.extend(s.evidence[0] for s in ranked[1:])
        selected.extend(t.id for t in timeline)
        selected.extend(s.evidence[-1] for s in ranked[1:])
    # Fill any remaining slots with diverse patterns, preferring recent copies.
    priority = {"ERROR": 0, "WARN": 1, "INFO": 2}
    unique = {
        e.pattern: e.id for e in sorted(events, key=lambda e: priority.get(e.level, 3))
    }
    selected.extend(unique.values())
    ids = set(list(dict.fromkeys(selected))[:10])
    return Assessment(
        version=KB.version, scanned=len(events), ranked=ranked, timeline=timeline
    ), [e.id for e in events if e.id in ids]
