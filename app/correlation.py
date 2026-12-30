"""Evidence links and summaries built only from local, normalized observations."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from .actions import correlate
from .engine import NEGATIVE, Assessment, Link, Milestone, nearby
from .incident import Insights
from .knowledge import KB
from .tracing import BASIS_TEXT, compatible, journeys, service_relations

if TYPE_CHECKING:
    from .analysis import Event

RESOURCE = {"storage": "disk_pct", "pool": "pool_pct", "memory": "memory_pct"}
LABEL = {"storage": "Disk", "pool": "Pool", "memory": "Memory"}


def connections(
    events: list[Event], assessment: Assessment, insights: Insights
) -> list[Link]:
    """Only explicit mechanism clues support a possible cause. Time alone is context."""
    edges = []

    def add(a, b, kind, explanation, confidence="observed"):
        edges.append(
            Link(
                source=a,
                target=b,
                kind=kind,
                explanation=explanation,
                confidence=confidence,
            )
        )

    positions = {e.id: i for i, e in enumerate(events)}
    resolved = defaultdict(list)
    opening = defaultdict(list)
    previous = {}
    for ep in assessment.episodes:
        key = ep.service, ep.rule
        if ep.recovery:
            resolved[ep.recovery].append(ep.rule)
            add(
                ep.last,
                ep.recovery,
                "restoration",
                f"{ep.rule.capitalize()} recovery was reported.",
            )
        if key in previous:
            last = previous[key]
            if last.recovery and correlate(
                events[positions[last.recovery]], events[positions[ep.first]]
            ):
                add(
                    last.recovery,
                    ep.first,
                    "recurrence",
                    f"The {ep.rule} signal returned.",
                )
        previous[key] = ep
        for hit in ep.hits:
            opening[hit].append(ep.rule)
    active = defaultdict(dict)
    prior = {}
    for i, event in enumerate(events):
        svc = event.service
        for rule in resolved[event.id]:
            active[svc].pop(rule, None)
            prior.pop(svc, None)
        if (
            event.level == "ERROR"
            and not event.http
            and not NEGATIVE.search(event.message)
        ):
            for rule, source in active[svc].items():
                spec = KB.rules[rule]
                if (
                    compatible(events[source], event)
                    and nearby(events, source, i)
                    and spec.matchers["consequences"].search(event.message)
                ):
                    add(
                        events[source].id,
                        event.id,
                        "possible_cause",
                        spec.consequence_note,
                        "moderate",
                    )
            prior[svc] = i
        elif event.http and event.http.status >= 500:
            src = prior.get(svc)
            if (
                src is not None
                and compatible(events[src], event)
                and nearby(events, src, i)
            ):
                add(
                    events[src].id,
                    event.id,
                    "possible_impact",
                    "A server error followed in the same service. Timing alone cannot establish a dependency.",
                    "limited",
                )
        for rule in opening[event.id]:
            if KB.rules[rule].consequences:
                active[svc][rule] = i
    for item in insights.interventions:
        if item.after:
            add(
                item.id,
                item.after.id,
                "measurement",
                f"The next {item.metric.removesuffix('_pct')} reading was {item.effect}.",
            )
            if item.relapse:
                add(
                    item.after.id,
                    item.relapse,
                    "rebound",
                    "Resource use rose again after a measured decrease.",
                )
    for endpoint in insights.impact.endpoints:
        for episode in endpoint.episodes:
            if episode.recovery:
                add(
                    episode.first,
                    episode.recovery,
                    "http_recovery",
                    "The same service, method and path returned a 2xx.",
                )
            if episode.previous_recovery:
                add(
                    episode.previous_recovery,
                    episode.first,
                    "http_relapse",
                    "A new 5xx followed a matching 2xx.",
                )
    for flow in assessment.flows:
        for hop in flow.hops:
            basis = BASIS_TEXT[hop.basis]
            add(
                hop.source,
                hop.target,
                "possible_propagation",
                f"{basis}. The second failure followed {hop.seconds:g} s later in {flow.label}.",
                "moderate" if flow.label.startswith("T") else "limited",
            )
    return sorted(edges, key=lambda edge: positions[edge.target])


def explain(events: list[Event], a: Assessment, info: Insights):
    a.flows = journeys(events)
    a.service_relations = service_relations(events, a.flows)
    a.links = connections(events, a, info)
    if not a.ranked:
        return
    lead = a.ranked[0]
    by_id = {e.id: e for e in events}
    episodes = [
        ep for ep in a.episodes if (ep.rule, ep.service) == (lead.rule, lead.service)
    ]
    start = by_id[episodes[0].first]
    metric = RESOURCE.get(lead.rule)
    series = next(
        (s for s in info.series if s.scope == lead.service and s.name == metric), None
    )
    rows = [
        r for r in info.impact.endpoints if r.service == lead.service and r.episodes
    ]
    notes = [lead.observation]
    hits = {line for ep in episodes for line in ep.hits}
    linked = next(
        (group for flow in a.flows for group in flow.groups if group.origin in hits),
        None,
    )
    if linked:
        notes.append(
            f"Linked failures across {len(linked.affected_services) + 1} services suggest possible propagation. Verify the dependency calls in the trace."
        )
    if series:
        first = series.points[0]
        peak = series.peak
        if first.value < peak.value:
            notes.append(
                f"{LABEL[lead.rule]} utilization rose from {first.value:g}% to {peak.value:g}%."
            )
        else:
            notes.append(
                f"Peak {LABEL[lead.rule].lower()} utilization was {peak.value:g}%."
            )
        if lead.rule == "storage":
            lead.missing = "Usage by mount and writer, inode counts and quota limits"
    if any(
        edge.kind == "possible_cause"
        and edge.explanation == KB.rules[lead.rule].consequence_note
        and by_id[edge.source].service == lead.service
        for edge in a.links
    ):
        notes.append(KB.rules[lead.rule].consequence_note)
    actions = [
        item
        for item in info.interventions
        if item.service == lead.service
        and item.metric == metric
        and item.after
        and correlate(start, by_id[item.id])
    ]
    if actions:
        item = actions[-1]
        label = f"Removal of {item.removed}" if item.removed else item.label
        notes.append(
            f"{label} was followed by a change from {item.before.value:g}% to {item.after.value:g}%."
            if item.effect != "unchanged"
            else f"Utilization stayed at {item.after.value:g}% after the action."
        )
        if item.relapse:
            point = by_id[item.relapse].measurements[metric]
            delay = (
                f" in {item.relapse_after_s:g} s"
                if item.relapse_after_s is not None
                else ""
            )
            notes.append(f"Usage then rose to {point:g}%{delay}.")
    if len(episodes) > 1:
        if lead.rule == "storage":
            lead.title = "Recurring storage exhaustion"
        gap = episodes[-1].relapse_after_s
        delay = (
            f" {gap:g} s after reported recovery"
            if gap is not None
            else " after reported recovery"
        )
        notes.append(f"The {lead.rule} signal returned{delay}.")
        if lead.rule == "storage":
            lead.check = (
                "Identify the affected mount and compare growth by file and writer before and after cleanup. Check free blocks, inodes and quota limits."
                if actions
                else "Check the affected mount for recurring growth by file and writer, inode exhaustion and quota limits."
            )
    recurring = next((r for r in rows if len(r.episodes) > 1), None)
    if recurring:
        seconds = recurring.episodes[-1].relapse_after_s
        delay = f" {seconds:g} s later" if seconds is not None else " later"
        # Avoid placing free-form paths, query values or apparent line IDs in prose.
        route = (
            recurring.route
            if re.fullmatch(r"[A-Z]+ /[a-z/_-]{1,48}", recurring.route)
            else "A route"
        )
        notes.append(f"{route} returned 2xx and failed again{delay}.")
    if rows:
        row = recurring or max(rows, key=lambda r: r.failures)
        scope = "|".join(filter(None, (row.service, row.route)))
        timing = next(
            (s for s in info.series if s.scope == scope and s.name == "latency_ms"),
            None,
        )
        if timing and timing.peak_multiple and timing.peak_multiple >= 2:
            notes.append(
                f"Request latency peaked at {timing.peak.value:g} ms ({timing.peak_multiple:g}× its first reading)."
            )
    if rows:
        open_count = sum(r.episodes[-1].recovery is None for r in rows)
        if open_count:
            notes.append(
                f"{open_count} affected {'route has' if open_count == 1 else 'routes have'} no later matching success."
            )
        else:
            notes.append("All affected routes have a subsequent matching 2xx.")
    # Whole sentences only. The portable finding contract caps prose at 600 characters.
    lead.observation = notes[0]
    for note in notes[1:]:
        if len(lead.observation) + 1 + len(note) <= 600:
            lead.observation += " " + note


def select_evidence(
    events: list[Event], a: Assessment, info: Insights, extended: bool = False
) -> list[str]:
    """Allocate evidence to the main diagnosis, interventions and complete HTTP episodes."""
    a.extended_evidence = extended
    limit = 16 if extended else 10
    lead = a.ranked[0] if a.ranked else None
    main = lead.service if lead else None
    chosen = {}

    def take(why, *ids):
        for id in ids:
            if id and len(chosen) < limit:
                chosen.setdefault(id, why)

    if lead:
        take("Primary diagnosis", *lead.evidence)
    if a.flows:
        top_flow = a.flows[0]
        if top_flow.path:
            take("Possible failure origin", top_flow.path[0])
            take("Linked failure", top_flow.path[-1], *top_flow.path[1:5])
            # Keep the immediate parent of an additional terminal in the preview.
            parents = {hop.target: hop.source for hop in top_flow.hops}
            branch = next(
                (
                    tip
                    for tree in top_flow.groups
                    for tip in tree.tips
                    if tip != top_flow.path[-1]
                ),
                None,
            )
            if branch and len(chosen) <= limit - 2:
                take("Parallel failure", parents[branch], branch)
        elif top_flow.failures:
            take(
                "Shared request",
                top_flow.failures[0],
                top_flow.events[0],
                top_flow.events[-1],
            )
    rows = sorted(
        (r for r in info.impact.endpoints if r.episodes),
        key=lambda r: (r.service != main, -len(r.episodes), -r.failures),
    )
    actions = sorted(
        info.interventions,
        key=lambda item: (
            item.service != main,
            item.metric != RESOURCE.get(lead.rule) if lead else False,
            item.after is None,
            -int(item.id[1:]),
        ),
    )
    top = next((item for item in actions if item.after and item.service == main), None)
    if top:
        take("Measured response", top.id, top.before.id, top.after.id)
    if rows:
        row = rows[0]
        latest = row.episodes[-1]
        if latest.previous_recovery:
            take("Failure before recovery", row.episodes[-2].first)
            take("Recovery before relapse", latest.previous_recovery)
        take("Route failure", latest.first)
        take("Route recovery", latest.recovery)
    if actions and not top:
        take("Mitigation", actions[0].id)
    for row in rows[1:]:
        ep = row.episodes[-1]
        if ep.recovery and row.service != main:
            take("Other service failure", ep.first)
            take("Other service recovery", ep.recovery)
            break
    if top:
        take("Renewed pressure", top.relapse)
    if lead:
        for ep in reversed(a.episodes):
            if ep.rule == lead.rule and ep.service == main and ep.recovery:
                take("Recovery of leading signal", ep.recovery)
                break
    for edge in a.links:
        if edge.kind == "possible_cause":
            take("Possible downstream effect", edge.source, edge.target)
            break
    for row in rows:
        if not row.episodes[-1].recovery:
            take("Unresolved route", row.episodes[-1].first)
    if rows:
        target = "|".join(filter(None, [rows[0].service, rows[0].route]))
        for s in info.series:
            if s.scope == target and s.name == "latency_ms":
                take("Peak latency", s.peak.id)
    for step in info.phases:
        if step.service == main and step.stage == "escalation":
            take("Escalation", step.id)
    for t in a.timeline:
        take(t.label, t.id)
    for other in a.ranked[1:]:
        take("Alternative explanation", *other.evidence, other.recovery)
    for ep in a.episodes:
        take("Signal history", ep.first, ep.recovery)
    priority = {"ERROR": 0, "WARN": 1, "INFO": 2}
    unique = {
        e.pattern: e.id for e in sorted(events, key=lambda e: priority.get(e.level, 3))
    }
    take("Additional context", *unique.values())
    a.sample_reasons = {e.id: chosen[e.id] for e in events if e.id in chosen}
    if lead:
        timeline = {t.id: t.label for t in a.timeline}
        if top:
            timeline.update(
                {
                    top.before.id: "Before action",
                    top.id: top.label,
                    top.after.id: "After action",
                }
            )
            if top.relapse:
                timeline[top.relapse] = "Renewed pressure"
        if rows and rows[0].service == main:
            ep = rows[0].episodes[-1]
            if ep.previous_recovery:
                timeline[ep.previous_recovery] = "Temporary HTTP recovery"
                timeline[ep.first] = "HTTP failure returned"
        a.timeline = [
            Milestone(id=e.id, label=timeline[e.id]) for e in events if e.id in timeline
        ]
    return list(a.sample_reasons)
