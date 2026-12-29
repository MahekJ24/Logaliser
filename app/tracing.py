"""Report-local correlation. Identity groups evidence, never proves a cause."""

from __future__ import annotations

import re
from collections import defaultdict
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


class Hop(BaseModel):
    source: str
    target: str
    basis: Literal["dependency", "parent_span", "both"]
    seconds: float


class Flow(BaseModel):
    label: str
    services: list[str]
    events: list[str]
    failures: list[str]
    hops: list[Hop]
    path: list[str]
    duration_s: float | None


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


def chain(group: list[Event], label: str, failures: list[Event]) -> Flow:
    """Link a failed dependency to its caller or a failed child span to its parent."""
    latest = {}
    child = defaultdict(dict)
    hops = []
    paths = {}
    parent_keys = defaultdict(set)
    failed = {e.id for e in failures}
    for event in group:
        ctx = event.context
        if event.id not in failed:
            # A retry on this trace may already have worked. Never carry that
            # service's old error forward as an explanation for a later caller.
            if (event.http and 200 <= event.http.status < 300) or (
                event.level == "INFO"
                and re.search(
                    r"\b(?:retry succeeded|recovered|restored)\b", event.message, re.I
                )
            ):
                latest.pop(event.service, None)
                for parent_key in parent_keys.pop(event.service, ()):
                    child[parent_key].pop(event.service, None)
            continue
        named = latest.get(ctx.dependency)
        children = child.get(ctx.span, {}) if ctx.trace and ctx.span else {}
        if ctx.dependency:
            src = named
            if children and ctx.dependency not in children:
                src = None
            elif ctx.dependency in children:
                src = children[ctx.dependency]
        else:
            src = next(iter(children.values())) if len(children) == 1 else None
        if (
            src
            and src.service != event.service
            and not (ctx.span and src.context.span == ctx.span)
        ):
            delay = elapsed(src.time, event.time)
            parent = bool(ctx.trace and ctx.span and src.context.parent == ctx.span)
            mismatch = ctx.trace and ctx.span and src.context.parent and not parent
            if delay and not mismatch and (parent or compatible(src, event)):
                basis = (
                    "both"
                    if parent and ctx.dependency
                    else "parent_span"
                    if parent
                    else "dependency"
                )
                hops.append(
                    Hop(source=src.id, target=event.id, basis=basis, seconds=delay)
                )
                paths[event.id] = src.id
        latest[event.service] = event
        if ctx.trace and ctx.parent:
            child[ctx.parent][event.service] = event
            parent_keys[event.service].add(ctx.parent)
    # Follow one predecessor per event. File order makes the graph acyclic.
    lengths = {}
    for h in hops:
        lengths[h.target] = lengths.get(h.source, 1) + 1
    path = []
    if lengths:
        node = max(lengths, key=lengths.get)
        while node:
            path.append(node)
            node = paths.get(node)
    return Flow(
        label=label,
        services=list(dict.fromkeys(e.service for e in group)),
        events=[e.id for e in group],
        failures=[e.id for e in failures],
        hops=hops,
        path=path[::-1],
        duration_s=elapsed(group[0].time, group[-1].time),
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
