"""Bounded, content-free diagnostics for ingestion, independent of rule scores."""

import re
from typing import Literal

from pydantic import BaseModel

from .telemetry import (
    COUNTS,
    DURATION,
    JSON_METRICS,
    LIMIT,
    METHODS,
    MS_FIELD,
    PERCENT,
    POOL_STATS,
    RATIO,
    elapsed,
    milliseconds,
    request_log,
)


class Issue(BaseModel):
    line: str
    code: str
    message: str


class Quality(BaseModel):
    status: Literal["clean", "warning", "rejected"] = "clean"
    lines: int
    excluded: int = 0
    issue_count: int = 0
    issues: list[Issue] = []

    def flag(self, line: str, code: str, message: str):
        self.status = "warning"
        self.issue_count += 1
        if len(self.issues) < 50:
            self.issues.append(Issue(line=line, code=code, message=message))


class InputError(ValueError):
    def __init__(self, code: str, message: str, quality: Quality | None = None):
        super().__init__(message)
        self.code = code
        self.quality = quality
        if quality:
            quality.status = "rejected"


class BadRecord(ValueError):
    """A row whose content cannot safely be interpreted as an event."""

    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise BadRecord("duplicate_key", "JSON object contains duplicate keys.")
    return record


def invalid_constant(_):
    raise BadRecord("invalid_number", "Use finite JSON numbers.")


INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd\ud800-\udfff]")
STATUS = re.compile(
    rf"""\b(?:{METHODS})\s+/\S*?\s+(?:HTTP/[\d.]+["']?\s+)?(\d+)\b""", re.I
)
NEGATIVE = re.compile(
    r"\b(?:cpu|memory|mem|disk|pool|error[ _-]rate|latency|duration|p95|p99|threshold|limit|in|took|active[ _]connections|unreleased[ _]connections|queue[ _]depth)"
    r"(?:[ _-](?:utilization|usage|used|pct|ms|size))?[ :=]+-\d+",
    re.I,
)


def checked_request(text, item, quality, line):
    request = request_log(text, item)
    statuses = STATUS.findall(text)
    if (
        request
        or any(k in item for k in ("method", "http.request.method", "path", "url.path"))
        or "method=" in text
    ):
        statuses += [
            str(item[k])
            for k in ("status", "status_code", "http.response.status_code")
            if k in item
        ]
        statuses += re.findall(r"\bstatus(?:_code)?=([^\s]+)", text)
    if any(not re.fullmatch("[1-5][0-9]{2}", code) for code in statuses):
        quality.flag(
            line, "invalid_status", "Ignored an invalid HTTP status. Expected 100–599."
        )
        return None
    structured = request_log("", item)
    if len(set(statuses)) > 1 or (structured and request and structured != request):
        raise BadRecord(
            "conflicting_http", "HTTP fields disagree with the request in the message."
        )
    if (
        request
        and any(
            key in item
            and (not isinstance(item[key], str) or item[key].upper() != request.method)
            for key in ("method", "http.request.method")
        )
        or request
        and any(
            key in item
            and (
                not isinstance(item[key], str)
                or re.split(r"[?#]", item[key], maxsplit=1)[0] != request.path
            )
            for key in ("path", "url.path")
        )
    ):
        raise BadRecord("conflicting_http", "HTTP method or path fields disagree.")
    if not request and any(k in item for k in ("method", "http.request.method")):
        quality.flag(
            line, "incomplete_http", "Ignored an incomplete or invalid HTTP request."
        )
    return request


def check_numbers(text, item, metrics, quality, line, pools, service):
    invalid = bool(NEGATIVE.search(text))
    seen = {}
    conflicts = set()

    def observe(key, value):
        if key in seen and seen[key] != value:
            conflicts.add(key)
        seen[key] = value

    for key in JSON_METRICS.intersection(item):
        raw = item[key]
        if (
            type(raw) not in (int, float)
            or not 0 <= raw < 10**10
            or (key.endswith("_pct") and raw > 100)
            or (key in COUNTS and int(raw) != raw)
        ):
            invalid = True
        else:
            observe("latency_ms" if key == "duration_ms" else key, raw)
    for match in PERCENT.finditer(text):
        value = float(match["value"])
        name = match["name"].lower()
        name = (
            "error" if name.startswith("error") else "memory" if name == "mem" else name
        )
        observe(name + "_pct", value)
        invalid |= value > 100
    for name, pattern in COUNTS.items():
        for value in pattern.findall(text):
            observe(name, int(value))
    for name, value in MS_FIELD.findall(text):
        observe(
            ("latency" if name.lower() == "duration" else name.lower()) + "_ms",
            float(value),
        )
    for name, value, unit in DURATION.findall(text):
        if name.lower() in ("duration", "latency", "p95", "p99"):
            observe(
                ("latency" if name.lower() == "duration" else name.lower()) + "_ms",
                milliseconds(value, unit),
            )
    if invalid:
        quality.flag(
            line,
            "invalid_metric",
            "A reading is outside the supported range or has the wrong numeric type.",
        )
    if conflicts:
        for key in conflicts:
            metrics.pop(key, None)
        quality.flag(
            line,
            "conflicting_metric",
            "Ignored conflicting values for the same measurement.",
        )
    if any(unit == "%" and float(n) > 100 for n, unit in LIMIT.findall(text)):
        quality.flag(
            line, "invalid_threshold", "Ignored a percentage threshold above 100%."
        )
    ratios = [
        [int(n) for n in m.groups() if n is not None] for m in RATIO.finditer(text)
    ]
    ratios.extend((int(m[2]), int(m[1])) for m in POOL_STATS.finditer(text))
    if any(not size or used > size for used, size in ratios):
        quality.flag(line, "invalid_ratio", "Pool usage must fit a positive capacity.")
    if "pool_size" in metrics:
        pools[service] = metrics["pool_size"]
    if service in pools and any(
        metrics.get(key, 0) > pools[service]
        for key in ("active_connections", "unreleased_connections")
    ):
        quality.flag(
            line,
            "inconsistent_count",
            "Connection count exceeds the last reported pool size for this service. Check capacity changes.",
        )


def check_clocks(events, quality):
    clocks = {}
    timed = {e.service for e in events if e.time and not e.excluded}
    for event in events:
        if event.excluded or event.invalid_time or event.service not in timed:
            continue
        if not event.time:
            if event.level != "OTHER" or event.http or event.measurements:
                quality.flag(
                    event.id,
                    "missing_time",
                    "Missing timestamp in a timed stream. Time correlation is disabled for this event.",
                )
                event.invalid_time = True
            continue
        prior = clocks.get(event.service)
        if prior and elapsed(prior.time, event.time) is None:
            quality.flag(
                event.id,
                "clock_order",
                f"Clock runs backwards or cannot be compared with {prior.id}. Check dates and time zones.",
            )
        clocks[event.service] = event
