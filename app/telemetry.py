"""Bounded observations. Only explicitly named measurements are interpreted."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from .analysis import Event

METHODS = "GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS"
VERB = re.compile(METHODS, re.I)
HTTP = re.compile(
    rf'\b({METHODS})\s+(/[^\s?"#]*)(?:[?#][^\s"]*)?(?:\s+HTTP/\d(?:\.\d)?)?["\x27]?\s+([1-5]\d\d)\b',
    re.I,
)
SERVICE = re.compile(
    r"(?<![\w.])(?:service|svc|service\.name)[=:]\s*([\w.-]{1,80})\b", re.I
)
OPERATION = re.compile(r"\b(?:operation|job)[=:]\s*([\w.-]{1,80})\b", re.I)
NUMBER = r"\d{1,10}(?:\.\d{1,6})?"
JOIN = r"(?:\s*(?:=|:)\s*|\s+(?:at\s+|reached\s+|is\s+)?)"
PERCENT = re.compile(
    rf"\b(?P<name>cpu|memory|mem|disk|pool|error[ _-]rate)(?:[ _-](?:utilization|usage|used|pct))?{JOIN}(?P<value>{NUMBER})\s*%",
    re.I,
)
LIMIT = re.compile(
    rf"\b(?:limit|threshold){JOIN}({NUMBER})\s*(%|(?:ms|s|us|µs)\b)", re.I
)
RATIO = re.compile(
    r"\b(?:pool (?:usage|utilization)[=:]\s*(\d{1,9})/(\d{1,9})|(\d{1,9}) of (\d{1,9}) (?:database )?connections in use)\b",
    re.I,
)
POOL_STATS = re.compile(
    r"\b(?:hikaripool(?:-\w+)?|hikaricp)\b.{0,80}\bpool stats\s*"
    r"\(total=(\d{1,9}),\s*active=(\d{1,9})\b",
    re.I,
)
BINARY_USE = re.compile(
    rf"\b(memory|disk)(?:[ _-](?:used|usage))?{JOIN}({NUMBER})\s*([kmgt])ib"
    rf"[\s,]+limit{JOIN}({NUMBER})\s*([kmgt])ib\b",
    re.I,
)
COUNTS = {
    "pool_size": re.compile(
        r"\bpool(?: initialized)?[ _-]size[=: ]+\s*(\d{1,9})\b", re.I
    ),
    "unreleased_connections": re.compile(
        r"\bunreleased (?:database )?connections(?: detected)?(?: count)?[=: ]+\s*(\d{1,9})\b",
        re.I,
    ),
    "active_connections": re.compile(
        r"\bactive[ _](?:database[ _])?connections[=: ]+\s*(\d{1,9})\b", re.I
    ),
    "queue_depth": re.compile(r"\bqueue[ _-]depth[=: ]+\s*(\d{1,9})\b", re.I),
}
DURATION = re.compile(
    rf"\b(latency|duration|p95|p99|in|took|timeout after|timed out after){JOIN}({NUMBER})\s*(ms|s|µs|us|milliseconds?|seconds?)\b",
    re.I,
)
MS_FIELD = re.compile(
    rf"\b(latency|duration|p95|p99|timeout)_ms[=:]\s*({NUMBER})(?![\w.])", re.I
)
JSON_METRICS = {
    "cpu_pct",
    "memory_pct",
    "disk_pct",
    "pool_pct",
    "error_pct",
    "pool_size",
    "active_connections",
    "unreleased_connections",
    "queue_depth",
    "latency_ms",
    "duration_ms",
    "p95_ms",
    "p99_ms",
    "timeout_ms",
}
SAFE_TAG = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,79}")


def elapsed(start: str, end: str) -> float | None:
    """No guessed timezone, date, midnight rollover or duration from missing clocks."""
    if not start or not end or (len(start) < 19) != (len(end) < 19):
        return None
    if len(start) < 19:
        start, end = "2000-01-01T" + start, "2000-01-01T" + end
    try:
        seconds = (
            datetime.fromisoformat(end) - datetime.fromisoformat(start)
        ).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    return seconds if seconds >= 0 else None


class RequestLog(BaseModel):
    method: str
    path: str
    status: int

    @property
    def route(self) -> str:
        return f"{self.method} {self.path}"


def tag(value: object) -> str:
    return value if isinstance(value, str) and SAFE_TAG.fullmatch(value) else ""


def request_log(message: str, fields: dict) -> RequestLog | None:
    direct = HTTP.search(message)
    if direct:
        method, path, status = direct.groups()
    else:
        pairs = dict(
            re.findall(r"\b(method|path|status|status_code)=([^\s]+)", message)
        )
        method = fields.get(
            "method", fields.get("http.request.method", pairs.get("method"))
        )
        path = fields.get("path", fields.get("url.path", pairs.get("path")))
        status = fields.get(
            "status",
            fields.get(
                "status_code",
                fields.get(
                    "http.response.status_code",
                    pairs.get("status", pairs.get("status_code")),
                ),
            ),
        )
    if (
        not isinstance(method, str)
        or not VERB.fullmatch(method)
        or not isinstance(path, str)
    ):
        return None
    path = re.split(r"[?#]", path, maxsplit=1)[0]
    if not re.fullmatch(
        r'/[^\s|<>"\\\x00-\x1f\x7f\ud800-\udfff]{0,255}', path
    ) or not re.fullmatch("[1-5][0-9]{2}", str(status)):
        return None
    return RequestLog(method=method.upper(), path=path, status=int(status))


def milliseconds(value: str, units: str) -> float:
    units = units.lower()
    factor = 0.001 if units in {"us", "µs"} else 1000 if units.startswith("s") else 1
    return round(float(value) * factor, 6)


def readings(text: str, http: bool, fields: dict) -> dict[str, float]:
    values = {}
    for key in sorted(JSON_METRICS):
        raw = fields.get(key)
        if type(raw) in (int, float) and 0 <= raw < 10**10:
            if not key.endswith(("_pct", "_ms")) and int(raw) != raw:
                continue
            values["latency_ms" if key == "duration_ms" else key] = raw
    for match in PERCENT.finditer(text):
        name = match["name"].lower()
        name = (
            "error" if name.startswith("error") else "memory" if name == "mem" else name
        )
        values[name + "_pct"] = float(match["value"])
    for name, pattern in COUNTS.items():
        if m := pattern.search(text):
            values[name] = int(m[1])
    if ratio := RATIO.search(text):
        used, capacity = [int(v) for v in ratio.groups() if v is not None]
        if 0 <= used <= capacity and capacity:
            values["pool_pct"] = round(used * 100 / capacity, 2)
            values["pool_size"] = capacity
    if stats := POOL_STATS.search(text):
        size, active = map(int, stats.groups())
        if size and active <= size:
            values.update(
                pool_size=size,
                active_connections=active,
                pool_pct=round(100 * active / size, 2),
            )
    if usage := BINARY_USE.search(text):
        metric, used, unit, limit, limit_unit = usage.groups()
        scale = "kmgt".index(unit.lower()) - "kmgt".index(limit_unit.lower())
        if float(limit) > 0:
            values[metric.lower() + "_pct"] = round(
                100 * float(used) * (1024**scale) / float(limit), 2
            )
    for m in DURATION.finditer(text):
        field = m[1].lower()
        if field == "in" and (
            not http
            or re.search(r"\b(?:retry|retrying|backoff)\s+$", text[: m.start()], re.I)
        ):
            continue
        key = "latency"
        if field in ("p95", "p99"):
            key = field
        elif "after" in field:
            key = "timeout"
        elif "query" in text.lower():
            key = "query"
        elif "acquisition" in text.lower():
            key = "acquisition"
        values[key + "_ms"] = milliseconds(m[2], m[3])
    for name, value in MS_FIELD.findall(text):
        values[("latency" if name.lower() == "duration" else name.lower()) + "_ms"] = (
            float(value)
        )
    return {k: v for k, v in values.items() if not k.endswith("_pct") or v <= 100}


class Reading(BaseModel):
    id: str
    value: float
    limit: float | None = None
    denominator_id: str | None = None
    numerator: int | None = None
    denominator: int | None = None


class Increase(BaseModel):
    first: Reading
    last: Reading
    count: int


def longest_rise(points: list[Reading]) -> Increase | None:
    """Preserve a progressive rise even if the final reading returns to normal."""
    start = 0
    best = None
    for i in range(1, len(points)):
        if points[i].value <= points[i - 1].value:
            start = i
        count = i - start + 1
        if count >= 3 and (best is None or count > best.count):
            best = Increase(first=points[start], last=points[i], count=count)
    return best


class Segment(BaseModel):
    first: str
    last: str
    direction: str
    start: float
    end: float
    delta: float
    seconds: float | None
    rate_per_second: float | None


def segments(points: list[Reading], times: dict[str, str]) -> list[Segment]:
    """Consecutive runs share the turning point. Invalid clocks never give rates."""
    runs = []
    first = 0
    valid = True

    def direction_of(a, b):
        if a.value == b.value:
            return "steady"
        return "rising" if b.value > a.value else "falling"

    for index in range(1, len(points)):
        a, b = points[index - 1], points[index]
        shape = direction_of(a, b)
        valid = valid and elapsed(times[a.id], times[b.id]) is not None
        if index + 1 < len(points) and shape == direction_of(b, points[index + 1]):
            continue
        start = points[first]
        delta = round(b.value - start.value, 6)
        seconds = elapsed(times[start.id], times[b.id]) if valid else None
        runs.append(
            Segment(
                first=start.id,
                last=b.id,
                start=start.value,
                end=b.value,
                direction=shape,
                delta=delta,
                seconds=seconds,
                rate_per_second=round(delta / seconds, 6) if seconds else None,
            )
        )
        valid = True
        first = index
    return runs


class Series(BaseModel):
    name: str
    scope: str
    points: list[Reading]
    trend: str
    segments: list[Segment] = []
    peak_multiple: float | None = None
    rise: Increase | None = None
    peak: Reading
    breaches: list[str]


def direction(points: list[Reading]) -> str:
    nums = [p.value for p in points]
    if len(nums) < 2:
        return "insufficient"
    if min(nums) == max(nums):
        return "steady"
    # A spike needs a drop back down. A jump at the end is still rising.
    for a, b, c in zip(nums, nums[1:], nums[2:], strict=False):
        if b > 0 and b >= 3 * max(a, c):
            return "spike"
    pairs = list(zip(nums, nums[1:], strict=False))
    if all(a <= b for a, b in pairs):
        return "rising"
    if all(a >= b for a, b in pairs):
        return "falling"
    return "variable"


def summarize(events: list[Event]) -> list[Series]:
    times = {e.id: e.time for e in events}
    groups = defaultdict(list)
    capacity = {}
    for event in events:
        scope = event.service
        values = event.measurements.copy()
        if "pool_size" in values:
            capacity[scope] = (values["pool_size"], event.id)
        size, size_id = capacity.get(scope, (None, None))
        held = values.get("unreleased_connections")
        if size and held is not None and held <= size:
            values["unreleased_pct"] = round(100 * held / size, 2)
        # Only bind an explicit limit when both metric and unit are unambiguous.
        bounds = LIMIT.findall(event.message)
        bound = bounds[0] if len(bounds) == 1 else None
        durations = [name for name in values if name.endswith("_ms")]
        pct = [
            name
            for name in values
            if name.endswith("_pct") and name != "unreleased_pct"
        ]
        for name, value in values.items():
            target = scope
            if event.http and name in {"latency_ms", "p95_ms", "p99_ms"}:
                target = "|".join(filter(None, (scope, event.http.route)))
            limit = None
            if bound:
                number, unit = bound
                if unit == "%" and pct == [name] and float(number) <= 100:
                    limit = float(number)
                elif unit != "%" and durations == [name]:
                    limit = milliseconds(number, unit)
            groups[target, name].append(
                Reading(
                    id=event.id,
                    value=value,
                    limit=limit,
                    denominator_id=size_id if name == "unreleased_pct" else None,
                    numerator=held if name == "unreleased_pct" else None,
                    denominator=size if name == "unreleased_pct" else None,
                )
            )
    return [
        Series(
            name=name,
            scope=scope,
            points=points,
            trend=direction(points),
            segments=segments(points, times),
            peak_multiple=round(max(p.value for p in points) / points[0].value, 2)
            if points[0].value and len(points) > 1
            else None,
            rise=longest_rise(points),
            peak=max(points, key=lambda p: p.value),
            breaches=[
                p.id for p in points if p.limit is not None and p.value > p.limit
            ],
        )
        for (scope, name), points in groups.items()
    ]
