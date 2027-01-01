"""Report-local correlation. Identity groups evidence, never proves a cause."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain as concatenate
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from .incident import BENIGN
from .telemetry import elapsed, tag

if TYPE_CHECKING:
    from .analysis import Event
    from .quality import Quality

KEYS = {
    "traceid": "trace",
    "requestid": "request",
    "reqid": "request",
    "xrequestid": "request",
    "correlationid": "request",
    "xcorrelationid": "request",
    "spanid": "span",
    "parentspanid": "parent",
    "traceparent": "traceparent",
    "upstream": "dependency",
    "dependency": "dependency",
    "peerservice": "dependency",
}
CONTEXT = re.compile(
    r"""(?<![\w.-])(?P<key>(?:x[-_.]?)?(?:request|correlation)[-_.]?id|req[-_.]?id|trace[-_.]?id|traceparent|(?:parent[-_.]?)?span[-_.]?id|upstream|dependency|peer\.service)[:=][ \t]*(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s,;&\]]*)""",
    re.I,
)
TRACEPARENT = re.compile(r"00-([a-f0-9]{32})-([a-f0-9]{16})-[a-f0-9]{2}")
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{2,95}")


def flow_message(text: str) -> str:
    """Keep the failure itself visible in the compact path preview."""
    words = []
    for word in text.split():
        pair = re.split("[:=]", word, maxsplit=1)
        if len(pair) == 2 and (
            field(pair[0]) or pair[0] in ("service", "svc", "service.name")
        ):
            continue
        words.append(word)
    return " ".join(words) or "Failure recorded"


class Context(BaseModel):
    trace: str = ""
    request: str = ""
    span: str = ""
    parent: str = ""
    dependency: str = ""
    invalid: bool = False

    @property
    def key(self):
        return self.trace or self.request


def field(name):
    return KEYS.get(re.sub(r"[-_.]", "", name).lower())


class Aliases:
    """Discard raw identifiers before reports, prompts and history are built."""

    def __init__(self):
        self.values = defaultdict(dict)

    def label(self, kind, value):
        prefix = {"trace": "T", "request": "R", "span": "S", "parent": "S"}[kind]
        pool = self.values[prefix]
        return pool.setdefault(value, f"{prefix}{len(pool) + 1}")

    def extract(self, text: str, item: dict, quality: Quality, line: str):
        values = [(field(name), value) for name, value in item.items() if field(name)]

        def replace(match):
            key = field(match["key"])
            # Query parameters are user input, never trustworthy tracing metadata.
            if match.start() == 0 or text[match.start() - 1] in " \t[,":
                values.append((key, match["value"].strip("\"'")))
            if key == "dependency":
                return match[0]
            return match["key"] + "=[id]"

        cleaned = CONTEXT.sub(replace, text)
        ctx = Context()
        for kind, value in values:
            if kind == "dependency":
                if tag(value):
                    if ctx.dependency and ctx.dependency != value:
                        ctx.invalid = True
                    ctx.dependency = value
                else:
                    ctx.invalid = True
                continue
            if kind == "traceparent":
                m = TRACEPARENT.fullmatch(value) if isinstance(value, str) else None
                if not m:
                    ctx.invalid = True
                else:
                    values.extend([("trace", m[1]), ("parent", m[2])])
                continue
            if (
                not isinstance(value, str)
                or not IDENTIFIER.fullmatch(value)
                or value.lower()
                in {"none", "null", "unknown", "undefined", "missing", "nil", "n.a"}
                or not value.strip("0-")
            ):
                ctx.invalid = True
                continue
            if kind != "request" and re.fullmatch(
                r"(?:[a-fA-F0-9]{16}|[a-fA-F0-9]{32})", value
            ):
                value = value.lower()
            label = self.label(kind, value)
            if getattr(ctx, kind) and getattr(ctx, kind) != label:
                ctx.invalid = True
            setattr(ctx, kind, label)
        if ctx.span and ctx.span == ctx.parent:
            ctx.invalid = True
        if ctx.invalid:
            quality.flag(
                line,
                "invalid_context",
                "Invalid or conflicting correlation fields. This event cannot link services.",
            )
            ctx = Context(invalid=True)
        return cleaned, ctx


Basis = Literal["dependency", "parent_span", "both"]
BASIS_TEXT = {
    "dependency": "The caller names the failing dependency",
    "parent_span": "The failed child span identifies its parent",
    "both": "The named dependency and parent span agree",
}


class Observation(BaseModel):
    """One failure. Use report aliases locally and private tokens across polls."""

    token: str
    request: str
    span: str = ""  # Older collector checkpoints did not retain this field.
    parent: str
    service: str
    time: str
    start: str
    line: str

    @classmethod
    def read(cls, event: Event, tokens: dict[str, str] | None = None):
        def key(value):
            return value if tokens is None else tokens.get(value, "")

        ctx = event.context
        return cls(
            token=key(ctx.key),
            request=key(ctx.request),
            span=key(ctx.span),
            parent=key(ctx.parent),
            service=event.service,
            time=event.time,
            start=event.time,
            line=event.id,
        )


@dataclass(frozen=True)
class Match:
    candidate: Observation
    basis: Basis
    seconds: float


def clears_failure(event: Event) -> bool:
    if event.http:
        return 200 <= event.http.status < 300
    return bool(
        event.level == "INFO"
        and re.search(
            r"\b(?:retry succeeded|recovered|restored)\b", event.message, re.I
        )
        and not re.search(r"\b(?:not|never|failed|no|without)\b", event.message, re.I)
    )


def cleared_by(old: Observation, success: Observation) -> bool:
    """A successful retry cannot erase a different explicit request."""
    return (
        old.token == success.token
        and old.service == success.service
        and not (old.request and success.request and old.request != success.request)
        and elapsed(old.time, success.time) is not None
    )


def relate(
    recent: Iterable[Observation],
    current: Observation,
    context: Context,
    *,
    continuous=False,
) -> Match | str:
    """Consider newest candidates first. A rejected link stays explainable."""
    named = context.dependency
    caller = current.span if context.trace else ""
    if not current.time:
        return "A timestamp is missing."
    if not (named or caller):
        return "No dependency or caller span identifies a failed service."
    if named == current.service:
        return "The named dependency is the same service."

    # Multiple services may fail under a single parent span. A named service
    # can disambiguate them. File position alone cannot choose a sibling.
    children = {}
    candidates = {}
    rejected = "No matching earlier failure is active in this window."
    for old in recent:
        if old.token != current.token or old.service == current.service:
            continue
        child = bool(caller and old.parent == caller)
        if not child and old.service != named:
            continue
        # A report has already been partitioned by same_window.
        if continuous:
            age = elapsed(old.start, current.time)
            if age is None or age > 300:
                continue
        if old.request and current.request and old.request != current.request:
            rejected = "The request IDs conflict."
            continue
        if caller and old.parent and not child:
            rejected = "The dependency and parent span disagree."
            continue
        if child:
            children.setdefault((old.service, old.request), old)
        elif named:
            candidates.setdefault((old.service, old.request), old)

    if children:
        if named:
            children = {k: v for k, v in children.items() if v.service == named}
            if not children:
                return "The dependency and parent span disagree."
        candidates = children
    if not candidates:
        return rejected
    if len(candidates) != 1:
        return "Multiple failed services or requests fit this caller."
    source = next(iter(candidates.values()))
    if source.span and (
        source.span == current.span or (children and source.span == current.parent)
    ):
        return "The span IDs are reused or point to each other."
    if continuous and not named and not source.span:
        return "Linking incidents by span alone requires a complete child span."
    delay = elapsed(source.time, current.time)
    if not delay:
        return "The timestamps do not establish a strict failure order."
    basis: Basis = (
        "both" if children and named else "parent_span" if children else "dependency"
    )
    return Match(source, basis, delay)


class Propagation(BaseModel):
    """One failure tree stored without duplicating every common path prefix."""

    origin: str
    affected_services: list[str] = []
    tips: list[str] = []
    http_errors: list[str] = []


class ServiceRelation(BaseModel):
    dependency: str
    caller: str
    occurrences: int
    distinct_ids: int
    http_errors: int
    first: tuple[str, str]


class Hop(BaseModel):
    source: str
    target: str
    basis: Basis
    seconds: float


class Flow(BaseModel):
    label: str
    services: list[str]
    events: list[str]
    failures: list[str]
    hops: list[Hop]
    path: list[str]
    duration_s: float | None
    groups: list[Propagation] = []
    unlinked: dict[str, str] = {}


def service_relations(events: list[Event], flows: list[Flow]) -> list[ServiceRelation]:
    """Count supported direct hops only. Repeated windows can reuse one ID."""
    by_id = {e.id: e for e in events}
    pairs = defaultdict(list)
    for flow in flows:
        for hop in flow.hops:
            a, b = by_id[hop.source], by_id[hop.target]
            pairs[a.service, b.service].append(hop)
    relations = []
    for (dependency, caller), hops in pairs.items():
        first = min(hops, key=lambda h: int(h.target[1:]))
        relations.append(
            ServiceRelation(
                dependency=dependency,
                caller=caller,
                occurrences=len(hops),
                distinct_ids=len({by_id[h.target].context.key for h in hops}),
                http_errors=sum(by_id[h.target].http is not None for h in hops),
                first=(first.source, first.target),
            )
        )
    return sorted(
        relations,
        key=lambda r: (-r.distinct_ids, -r.occurrences, r.dependency, r.caller),
    )


def failure(event):
    if event.http:
        return event.http.status >= 500
    return event.level == "ERROR" and not BENIGN.search(event.message)


def same_window(first, previous, current):
    if not (first.time or current.time):
        return int(current.id[1:]) - int(first.id[1:]) <= 30
    seconds = elapsed(first.time, current.time)
    return (
        seconds is not None
        and seconds <= 300
        and elapsed(previous.time, current.time) is not None
    )


def propagation_groups(group: list[Event], hops: list[Hop]) -> list[Propagation]:
    """Assign each edge to its earliest supported event, including parallel branches."""
    origins = {}
    impacts = {}
    affected = defaultdict(dict)
    sources = {h.source for h in hops}
    by_id = {e.id: e for e in group}
    for hop in hops:
        root = origins.get(hop.source, hop.source)
        origins[hop.target] = root
        if root not in impacts:
            impacts[root] = Propagation(origin=root)
        impact = impacts[root]
        event = by_id[hop.target]
        if event.service != by_id[root].service:
            affected[root][event.service] = None
        if event.http:
            impact.http_errors.append(event.id)
        if event.id not in sources:
            impact.tips.append(event.id)
    for root, impact in impacts.items():
        impact.affected_services = list(affected[root])
    return list(impacts.values())


def chain(group: list[Event], label: str, failures: list[Event]) -> Flow:
    # Retain the latest observation per service, request and parent span.
    # Both indexes reference the same failures. Long traces stay iterative.
    services = defaultdict(dict)
    children = defaultdict(dict)
    hops = []
    paths = {}
    lengths = {}
    reasons = {}
    failed = {e.id for e in failures}
    for event in group:
        if event.id not in failed:
            if clears_failure(event):
                recent = services[event.service]
                success = Observation.read(event)
                for key, old in list(recent.items()):
                    if cleared_by(old, success):
                        del recent[key]
                        if old.parent:
                            children[old.parent].pop(key)
            continue
        current = Observation.read(event)
        ctx = event.context
        recent = concatenate(
            reversed(children.get(current.span, {}).values()),
            reversed(services.get(ctx.dependency, {}).values()),
        )
        match = relate(recent, current, ctx)
        if isinstance(match, Match):
            src = match.candidate
            current.start = src.start
            current.request = current.request or src.request
            hops.append(
                Hop(
                    source=src.line,
                    target=event.id,
                    basis=match.basis,
                    seconds=match.seconds,
                )
            )
            paths[event.id] = src.line
            lengths[event.id] = lengths.get(src.line, 1) + 1
        else:
            reasons[event.id] = match
        key = current.service, current.request, current.parent
        index = services[current.service]
        index.pop(key, None)
        index[key] = current
        if current.parent:
            children[current.parent][key] = current

    # Keep the longest path for older readers. Every other terminal is
    # reachable through groups and one predecessor per target in hops.
    path = []
    if lengths:
        node = max(lengths, key=lengths.get)
        while node:
            path.append(node)
            node = paths.get(node)
    groups = propagation_groups(group, hops)
    for branch in groups:
        reasons.pop(branch.origin, None)
    return Flow(
        label=label,
        services=list(dict.fromkeys(e.service for e in group)),
        events=[e.id for e in group],
        failures=[e.id for e in failures],
        hops=hops,
        path=path[::-1],
        duration_s=elapsed(group[0].time, group[-1].time),
        groups=groups,
        unlinked=reasons,
    )


def journeys(events: list[Event]) -> list[Flow]:
    windows = defaultdict(list)
    for e in events:
        ctx = e.context
        if not e.service or not ctx.key or ctx.invalid or e.invalid_time:
            continue
        groups = windows[ctx.key]
        if not groups or not same_window(groups[-1][0], groups[-1][-1], e):
            groups.append([])
        groups[-1].append(e)
    flows = []
    for key, groups in windows.items():
        for number, group in enumerate(groups, 1):
            if len({e.service for e in group}) < 2:
                continue
            failures = [e for e in group if failure(e)]
            label = key if len(groups) == 1 else f"{key}.{number}"
            flows.append(chain(group, label, failures))
    return sorted(
        flows, key=lambda f: (-len(f.path), -len(f.failures), int(f.events[0][1:]))
    )


def compatible(a, b):
    """Never connect two explicitly different requests via a proximity heuristic."""
    if a.context.invalid or b.context.invalid:
        return False
    for key in ("trace", "request"):
        left, right = getattr(a.context, key), getattr(b.context, key)
        if left and right and left != right:
            return False
    return True
