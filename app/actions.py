"""Corrective actions and nearby measurements. Never attribute causation by timing alone."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pydantic import BaseModel

from .knowledge import KB
from .telemetry import NUMBER, Reading, elapsed

if TYPE_CHECKING:
    from .analysis import Event
    from .telemetry import Series

FAILED_ACTION = re.compile(
    r"\b(?:failed|pending|attempting|cancelled|canceled|planned|scheduled|not|never|no|disabled|skipped|unsuccessful|simulation|dry.run|would|will|unable|aborted)\b",
    re.I,
)
START = re.compile(
    r"\b(?:automatic recovery|mitigation|(?:archive|disk|file) cleanup) (?:started|initiated|in progress)\b",
    re.I,
)
GENERAL = re.compile(
    r"\b(?:rollback completed|rolled back|failover completed|(?:service|worker|process|server) restarted|restart completed|scaled (?:up|down)|scaling .{0,50} (?:up|down)|mitigation applied)\b",
    re.I,
)
REMOVED = re.compile(
    rf"\b(?:size[=:]\s*|freed\s+|reclaimed\s+|removed\s+|deleted\s+)({NUMBER})\s*([kmgt]i?b|bytes?)\b",
    re.I,
)


def correlate(start: Event, end: Event) -> bool:
    distance = int(end.id[1:]) - int(start.id[1:])
    if start.service != end.service or distance <= 0:
        return False
    if start.invalid_time or end.invalid_time:
        return False
    if not start.time or not end.time:
        return not (start.time or end.time) and distance <= 30
    seconds = elapsed(start.time, end.time)
    return seconds is not None and seconds <= 300


class Intervention(BaseModel):
    id: str
    service: str
    label: str
    metric: str = ""
    before: Reading | None = None
    after: Reading | None = None
    removed: str | None = None
    bytes_removed: int | None = None
    effect: str = "unverified"
    relapse: str | None = None
    relapse_after_s: float | None = None


def action(event: Event) -> Intervention | None:
    text = event.message
    if event.level != "INFO" or FAILED_ACTION.search(text) or START.search(text):
        return None
    for rule in KB.rules.values():
        if rule.actions and rule.matchers["actions"].search(text):
            item = Intervention(
                id=event.id,
                service=event.service,
                label=rule.action_label,
                metric=rule.metric,
            )
            if (
                rule.metric == "disk_pct"
                and not re.search(r"\bexpanded\b", text, re.I)
                and (match := REMOVED.search(text))
            ):
                amount, unit = match.groups()
                unit = unit.lower()
                power = "kmgt".find(unit[0]) + 1
                item.label = "Storage cleanup"
                item.removed = (
                    f"{amount} {unit[0].upper()}{'i' if 'i' in unit else ''}B"
                    if power
                    else f"{amount} bytes"
                )
                item.bytes_removed = round(
                    float(amount) * (1024 if "i" in unit else 1000) ** power
                )
            return item
    if GENERAL.search(text):
        return Intervention(
            id=event.id, service=event.service, label="Corrective action"
        )
    return None


def measure_actions(
    events: list[Event], series: list[Series], actions: list[Intervention]
):
    """Only compare consecutive readings bracketing a single matching action."""
    by_id = {e.id: e for e in events}
    lookup = {item.id: item for item in actions if item.metric}
    points = {(s.scope, s.name, p.id): p for s in series for p in s.points}
    prior = {}
    pending = {}
    improved = {}
    for event in events:
        if item := lookup.get(event.id):
            key = (item.service, item.metric)
            # Do not credit any one of several intervening actions.
            improved.pop(key, None)
            if key in pending:
                pending[key] = None
            elif key in prior and correlate(by_id[prior[key].id], event):
                item.before = prior[key]
                pending[key] = item
        for metric in event.measurements:
            key = (event.service, metric)
            point = points.get((*key, event.id))
            if point is None:
                continue
            prior[key] = point
            if old := improved.get(key):
                if not correlate(by_id[old.after.id], event):
                    del improved[key]
                elif (
                    point.limit is not None
                    and old.after.value <= point.limit < point.value
                ) or (
                    point.value >= old.before.value and point.value > old.after.value
                ):
                    old.relapse = point.id
                    old.relapse_after_s = elapsed(by_id[old.after.id].time, event.time)
                    del improved[key]
            current = pending.pop(key, None)
            if (
                current
                and correlate(by_id[current.id], event)
                and correlate(by_id[current.before.id], event)
            ):
                current.after = point
                current.effect = (
                    "lower"
                    if point.value < current.before.value
                    else "unchanged"
                    if point.value == current.before.value
                    else "higher"
                )
                if current.effect == "lower":
                    improved[key] = current
