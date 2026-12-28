"""Conservative lifecycle and impact reconstruction in source order."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel

from .actions import (
    FAILED_ACTION,
    START,
    Intervention,
    action,
    correlate,
    measure_actions,
)
from .knowledge import KB
from .telemetry import Series, elapsed, summarize

if TYPE_CHECKING:
    from .analysis import Event
    from .engine import Assessment

DEPLOY = re.compile(r"\bdeploy(?:ment|ed)?\b", re.I)
BENIGN = re.compile(
    r"\b(?:no (?:database )?errors?|no exception|deprecated|check passed|false alarm|test only)\b",
    re.I,
)


class Phase(BaseModel):
    stage: str
    id: str
    service: str
    reason: str


class Episode(BaseModel):
    first: str
    last: str
    failures: int = 1
    recovery: str | None = None
    seconds: float | None = None
    deployment: str | None = None
    deploy_gap_s: float | None = None
    previous_recovery: str | None = None
    relapse_after_s: float | None = None


class Endpoint(BaseModel):
    service: str
    route: str
    requests: int = 0
    failures: int = 0
    client_errors: int = 0
    episodes: list[Episode] = []
    statuses: dict[str, int] = {}


class Repeat(BaseModel):
    service: str
    pattern: str
    count: int
    first: str
    last: str


class Impact(BaseModel):
    endpoints: list[Endpoint]
    affected_services: list[str]
    operations: list[str]
    degraded_operations: list[str] = []
    client_errors: int
    server_errors: int
    requests: int


class Insights(BaseModel):
    series: list[Series]
    repeats: list[Repeat]
    phases: list[Phase]
    state: str
    impact: Impact
    service_states: dict[str, str]
    interventions: list[Intervention] = []


@dataclass
class Track:
    started: bool = False
    warnings: int = 0
    failed: bool = False
    mitigated: bool = False
    recovered: bool = False
    deployment: Event | None = None
    latest_issue: Event | None = None
    last_error: Event | None = None
    routes: dict[str, Endpoint] = field(default_factory=dict)

    def state(self) -> str:
        outcomes = [
            route.episodes[-1].recovery is not None
            for route in self.routes.values()
            if route.episodes
        ]
        if outcomes and any(outcomes):
            if not all(outcomes) or not self.recovered:
                return "partial"
            return "observed"
        if outcomes:
            return "mitigated" if self.mitigated else "open"
        if self.recovered:
            return "observed"
        if self.mitigated:
            return "mitigated"
        if self.failed:
            return "open"
        return "warning" if self.started else "quiet"


def aggregate(states: list[str]) -> str:
    active = set(states) - {"quiet"}
    if "partial" in active or ("observed" in active and active & {"open", "mitigated"}):
        return "partial"
    return next(
        (s for s in ("open", "mitigated", "observed", "warning") if s in active),
        "quiet",
    )


def update_route(track: Track, event: Event, by_id: dict[str, Event]) -> bool:
    """A new 5xx after a 2xx starts a fresh episode, retaining the old one."""
    http = event.http
    if not http:
        return False
    row = track.routes.setdefault(
        http.route, Endpoint(service=event.service, route=http.route)
    )
    row.requests += 1
    code = http.status
    row.statuses[str(code)] = row.statuses.get(str(code), 0) + 1
    if 400 <= code < 500:
        row.client_errors += 1
    current = row.episodes[-1] if row.episodes else None
    if code >= 500:
        row.failures += 1
        if current is None or current.recovery:
            previous = current.recovery if current else None
            current = Episode(first=event.id, last=event.id, previous_recovery=previous)
            if previous:
                current.relapse_after_s = elapsed(by_id[previous].time, event.time)
            if track.deployment and correlate(track.deployment, event):
                current.deployment = track.deployment.id
                current.deploy_gap_s = elapsed(track.deployment.time, event.time)
            row.episodes.append(current)
        else:
            current.failures += 1
            current.last = event.id
    elif 200 <= code < 300 and current and not current.recovery:
        first = by_id[current.first]
        if correlate(by_id[current.last], event) and correlate(first, event):
            current.recovery = event.id
            current.seconds = elapsed(first.time, event.time)
            return True
    return False


def investigate_events(events: list[Event], assessment: Assessment) -> Insights:
    by_id = {e.id: e for e in events}
    series = summarize(events)
    breaches = {line for s in series for line in s.breaches}
    # A recovery message only applies to the signal it followed.
    recovery_for = {(r.recovery, r.last) for r in assessment.episodes if r.recovery}
    signals = {r.recovery: r for r in assessment.episodes if r.recovery}
    interventions = []
    phases = []
    services, operations, degraded = set(), set(), set()
    tracks = defaultdict(Track)
    repeated = defaultdict(list)
    for event in events:
        svc = event.service
        track = tracks[svc]
        text = event.message
        http = event.http
        failed = bool(http and http.status >= 500) or (
            event.level == "ERROR" and not http and not BENIGN.search(text)
        )
        warning = event.id in breaches or (
            event.level == "WARN" and not BENIGN.search(text)
        )
        if (
            event.level == "INFO"
            and DEPLOY.search(text)
            and not FAILED_ACTION.search(text)
        ):
            track.deployment = event
        recovered = update_route(track, event, by_id)

        def record(stage: str, reason: str, event=event, svc=svc):
            phases.append(Phase(stage=stage, id=event.id, service=svc, reason=reason))

        if (
            track.started
            and track.latest_issue
            and event.level == "WARN"
            and START.search(text)
            and not FAILED_ACTION.search(text)
            and not failed
            and correlate(track.latest_issue, event)
        ):
            record("response", "Recovery work started")
            continue
        if warning and not failed and event.operation:
            degraded.add("|".join(filter(None, (svc, event.operation))))
        if failed or (warning and not recovered):
            if track.recovered:
                track.started = track.failed = track.recovered = track.mitigated = False
                track.warnings = 0
            if not track.started:
                record(
                    "onset",
                    "First failure"
                    if failed
                    else "Threshold exceeded"
                    if event.id in breaches
                    else "First warning",
                )
                track.started = True
            if failed:
                if (
                    http
                    and track.routes[http.route].episodes[-1].first == event.id
                    and len(track.routes[http.route].episodes) > 1
                ):
                    record("relapse", f"{http.route} returned {http.status}")
                if not track.failed or track.mitigated:
                    record(
                        "failure", f"HTTP {http.status}" if http else "Error reported"
                    )
                track.failed = True
                track.mitigated = False
                if svc:
                    services.add(svc)
                if event.operation:
                    operations.add("|".join(filter(None, (svc, event.operation))))
            elif not track.failed:
                track.warnings += 1
                if track.warnings == 2:
                    record("escalation", "Repeated warning or threshold breach")
            if failed:
                track.last_error = event
            track.latest_issue = event
            # JSON messages can have identical bodies but different routes or jobs.
            repeated[
                svc,
                event.pattern,
                event.operation,
                http.route if http else "",
                http.status if http else None,
            ].append(event.id)
        elif (
            track.started
            and track.latest_issue
            and correlate(track.latest_issue, event)
        ):
            target = track.last_error if track.failed else track.latest_issue
            if recovered or (event.id, target.id) in recovery_for:
                record(
                    "recovery",
                    f"{http.route} returned {http.status}"
                    if recovered
                    else f"{('DNS' if signals[event.id].rule == 'dns' else signals[event.id].rule.capitalize())} recovery signal",
                )
                # A route success cannot resolve a newer non-HTTP error.
                if not recovered or target.http is not None:
                    track.recovered = True
            elif event.id in signals:
                record(
                    "restoration",
                    f"{('DNS' if signals[event.id].rule == 'dns' else signals[event.id].rule.capitalize())} recovery signal",
                )
            elif (
                not track.recovered
                and event.level == "INFO"
                and not FAILED_ACTION.search(text)
            ):
                if START.search(text):
                    record("response", "Recovery work started")
                elif item := action(event):
                    record("mitigation", item.label)
                    interventions.append(item)
                    track.mitigated = True
    measure_actions(events, series, interventions)
    endpoints = [r for track in tracks.values() for r in track.routes.values()]
    impact = Impact(
        endpoints=endpoints,
        affected_services=sorted(services),
        operations=sorted(operations),
        degraded_operations=sorted(degraded),
        client_errors=sum(r.client_errors for r in endpoints),
        server_errors=sum(r.failures for r in endpoints),
        requests=sum(r.requests for r in endpoints),
    )
    repeats = [
        Repeat(service=svc, pattern=pattern, count=len(ids), first=ids[0], last=ids[-1])
        for (svc, pattern, *_), ids in repeated.items()
        if len(ids) > 1
    ]
    states = {svc: track.state() for svc, track in tracks.items()}
    # One recovered signal must not clear a separate unresolved failure.
    restored = {ep.service for ep in assessment.episodes if ep.recovery}
    measurements = {(s.scope, s.name): s.points for s in series}
    for ep in assessment.episodes:
        metric = KB.rules[ep.rule].metric
        if (
            states[ep.service] == "observed"
            and not ep.recovery
            and (ep.service in restored or metric)
            and any(by_id[id].level == "ERROR" and not by_id[id].http for id in ep.hits)
        ):
            # A matching HTTP success plus a resource drop across the failure
            # corroborates improvement, even without a literal recovery phrase.
            points = measurements.get((ep.service, metric), [])
            if points and any(
                row.episodes
                and row.episodes[-1].recovery
                and correlate(by_id[ep.last], by_id[row.episodes[-1].recovery])
                for row in tracks[ep.service].routes.values()
            ):
                latest = points[-1]
                if (
                    correlate(by_id[ep.last], by_id[latest.id])
                    and (latest.limit is None or latest.value <= latest.limit)
                    and any(
                        p.value > latest.value
                        and (p.id == ep.last or correlate(by_id[p.id], by_id[ep.last]))
                        for p in points
                    )
                ):
                    continue
            states[ep.service] = "partial"
    return Insights(
        series=series,
        interventions=interventions,
        phases=phases,
        impact=impact,
        state=aggregate(list(states.values())),
        service_states=states,
        repeats=sorted(repeats, key=lambda r: -r.count),
    )
