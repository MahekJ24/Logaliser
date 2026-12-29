"""Bounded normalization and masking before scoring, storage or inference."""

import hmac
import json
import re
from collections import Counter
from datetime import UTC, datetime

from pydantic import BaseModel, PrivateAttr

from .correlation import explain, select_evidence
from .engine import Assessment, assess
from .incident import Insights, investigate_events
from .quality import (
    INVALID_TEXT,
    BadRecord,
    InputError,
    Quality,
    check_clocks,
    check_numbers,
    checked_request,
    invalid_constant,
    unique_fields,
)
from .telemetry import JSON_METRICS, OPERATION, SERVICE, RequestLog, readings, tag
from .tracing import Aliases, Context

MAX_BYTES = 256 * 1024
MAX_LINES = 2000
LEVEL = re.compile(
    r"\b(DEBUG|TRACE|INFO|WARNING|WARN|ERROR|ERR|FATAL|CRITICAL)\b", re.I
)
STAMP = re.compile(
    r"^\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?|\d\d:\d\d:\d\d(?:[.,]\d+)?)\]?"
)
ACCESS_TIME = re.compile(
    r'^\S+ \S+ \S+ \[(\d\d/[a-z]{3}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4})\] "', re.I
)
COMPOSE = re.compile(r"^[\w.-]{1,100}\s*\|\s*")
SYSLOG = re.compile(
    r"^[A-Z][a-z]{2}\s+\d\d?\s+(\d\d:\d\d:\d\d)\s+\S+\s+[\w./-]+(?:\[\d+\])?:\s*"
)
THREAD = re.compile(
    r"^(?:\[[^\]\r\n]{1,80}\]\s*){1,3}(?=\[?(?:DEBUG|TRACE|INFO|WARN(?:ING)?|ERR(?:OR)?|FATAL|CRITICAL)\b)",
    re.I,
)
ALIASES = {
    "WARNING": "WARN",
    "ERR": "ERROR",
    "FATAL": "ERROR",
    "CRITICAL": "ERROR",
    "TRACE": "DEBUG",
}
SECRET = re.compile(
    r"""(?ix)["']?\b(?:password|passwd|pwd|secret|authorization|cookie|set-cookie|
    (?:x[-_])?api[-_]?key|(?:access[-_]|refresh[-_]|id[-_]|session[-_]?)?token|
    client[-_]?secret|session[-_]?id|(?:x-amz-|x-goog-)?signature|sig)\b["']?\s*[:=]\s*"""
)
MASKS = [
    (re.compile(r"(?i)\b(?:bearer|basic)\s+\S+"), "[credential]"),
    (re.compile(r"(?i)(://)[^/\s@]+@"), r"\1[credential]@"),
    (re.compile(r"(?i)\b(?:sk-|gh[pousr]_|github_pat_|AIza)[a-z0-9_-]{10,}"), "[key]"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+"), "[email]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[ip]"),
]


def redact(text: str) -> str:
    # Retain the key but discard the entire suffix, including spaces in credentials.
    if match := SECRET.search(text):
        text = text[: match.end()] + "[redacted]"
    for pattern, replacement in MASKS:
        text = pattern.sub(replacement, text)
    return text


class Event(BaseModel):
    id: str
    time: str
    level: str
    message: str
    pattern: str
    count: int = 1
    masked: bool
    excluded: bool = False
    invalid_time: bool = False
    context: Context = Context()
    critical: bool = False
    service: str = ""
    operation: str = ""
    http: RequestLog | None = None
    measurements: dict[str, float] = {}


class Analysis(BaseModel):
    _tokens: dict[str, str] = PrivateAttr(default_factory=dict)
    _mask_next: bool = PrivateAttr(default=False)
    events: list[Event]
    levels: dict[str, int]
    patterns: int
    masked: int
    evidence: list[str]
    # Existing SQLite snapshots predate engine v3.
    quality: Quality | None = None
    assessment: Assessment | None = None
    insights: Insights | None = None


def normalize(stamp: str) -> str:
    try:
        if len(stamp) < 19:
            datetime.strptime(stamp[:8], "%H:%M:%S")
            return stamp
        parsed = datetime.fromisoformat(stamp.replace(",", "."))
        if parsed.tzinfo:
            return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return parsed.isoformat()
    except (ValueError, OverflowError):
        return ""


def fields(line: str, quality: Quality, line_id: str):
    item = {}
    prefix = COMPOSE.match(line)
    source = prefix[0].split("|")[0].strip() if prefix else ""
    msg, level, stamp = COMPOSE.sub("", line), "", ""
    bad_stamp = False
    if re.match(r'^\[\s*(?:\{|\[|\]|")', msg) or re.match(
        r"^<(?:!doctype|html)\b", msg, re.I
    ):
        raise BadRecord(
            "unsupported_format", "Use text logs or one JSON object per line."
        )
    if msg.startswith("{"):
        try:
            item = json.loads(
                msg, object_pairs_hook=unique_fields, parse_constant=invalid_constant
            )
        except BadRecord:
            raise
        except (ValueError, RecursionError):
            raise BadRecord(
                "malformed_json", "Incomplete, invalid or excessively nested JSON."
            ) from None
        # Never feed arbitrary field contents back into the free-text matchers.
        body = item.get("message", item.get("msg", ""))
        if not isinstance(body, str) or INVALID_TEXT.search(body):
            raise BadRecord("invalid_message", "Expected a plain text JSON message.")
        if "message" in item and "msg" in item and item["msg"] != body:
            raise BadRecord("conflicting_message", "JSON message fields disagree.")
        if not body.strip() and not any(
            k in item for k in ("method", "http.request.method", *JSON_METRICS)
        ):
            raise BadRecord(
                "missing_message",
                "Expected a message, HTTP request or named measurement.",
            )
        msg = body.strip()
        levels = [
            str(item[k]).upper() for k in ("level", "severity", "loglevel") if k in item
        ]
        if any(not LEVEL.fullmatch(value) for value in levels):
            raise BadRecord(
                "invalid_level",
                "Unsupported JSON level. Check the level or severity field.",
            )
        if levels:
            level = levels[0]
            if match := LEVEL.match(msg.lstrip("[")):
                if msg.startswith("[") or match[1].isupper():
                    levels.append(match[1].upper())
            if len({ALIASES.get(value, value) for value in levels}) > 1:
                raise BadRecord(
                    "conflicting_level",
                    "Message and structured severity levels disagree.",
                )
        stamp = str(item.get("timestamp", item.get("time", "")))
        if "timestamp" in item or "time" in item:
            match = STAMP.fullmatch(stamp)
            bad_stamp = not match
            stamp = match[1] if match else ""
            if (
                "timestamp" in item
                and "time" in item
                and item["time"] != item["timestamp"]
            ):
                bad_stamp = True
    if not stamp and (match := SYSLOG.match(msg) or STAMP.match(msg)):
        stamp = match[1]
        msg = msg[match.end() :].lstrip()
    if not stamp and (access := ACCESS_TIME.match(msg)):
        try:
            stamp = datetime.strptime(access[1], "%d/%b/%Y:%H:%M:%S %z").isoformat()
        except ValueError:
            bad_stamp = True
    normalized = normalize(stamp) if stamp else ""
    if bad_stamp or (stamp and not normalized):
        bad_stamp = True
        quality.flag(
            line_id,
            "invalid_time",
            "Invalid timestamp. Time correlation is disabled for this event.",
        )
        normalized = ""
    if not level:
        level = "OTHER"
        if not LEVEL.match(msg.lstrip("[")):
            msg = THREAD.sub("", msg)
        if match := LEVEL.match(msg.lstrip("[")):
            level = match[1].upper()
            msg = msg.lstrip("[")[match.end() :].lstrip("]: -")
    if not msg and not item:
        raise BadRecord("empty_message", "Missing message after the log prefix.")
    return normalized, level, msg or "(structured event)", item, source, bad_stamp


ACTIVITY = re.compile(
    r"\b(payment processing|transaction rollback|customer notification|order creation|"
    r"email delivery|file upload|cache refresh|message delivery|data import|data export)"
    r"\s+(?:failed|delayed|timed out|stalled|rejected)\b",
    re.I,
)


def parse_event(line, line_id, quality, events, pools, aliases):
    stamp, level, msg, item, source, bad_stamp = fields(line.strip(), quality, line_id)
    cleaned, context = aliases.extract(redact(msg), item, quality, line_id)
    if redact(context.dependency) != context.dependency:
        context.dependency = ""
    trace = (
        level == "OTHER"
        and msg.startswith("Traceback (most recent call last)")
        and events
        and events[-1].level == "ERROR"
    )
    if trace:
        level = "ERROR"
        source = events[-1].service
    service = tag(item.get("service", item.get("service.name", source)))
    named_services = [tag(item[k]) for k in ("service", "service.name") if k in item]
    named_services.extend(tag(m[1]) for m in SERVICE.finditer(cleaned))
    if len(set(named_services)) > 1:
        raise BadRecord(
            "conflicting_service", "Service names disagree within this event."
        )
    if named_services and not named_services[0]:
        quality.flag(
            line_id,
            "invalid_service",
            "Unsupported service identifier. Check the service field.",
        )
    if not service and (svc := SERVICE.search(cleaned)):
        service = tag(svc[1])
    operation = tag(item.get("operation"))
    if not operation and (op := OPERATION.search(cleaned)):
        operation = tag(op[1])
    if not operation and (activity := ACTIVITY.search(cleaned)):
        operation = activity[1].lower()
    # Keep only selected tags and query-free paths in structured data.
    if redact(service) != service:
        service = ""
    if redact(operation) != operation:
        operation = ""
    http = checked_request(cleaned, item, quality, line_id)
    if http and redact(http.path) != http.path:
        http = None
    metrics = readings(cleaned, http is not None, item)
    if (
        item
        and not item.get("message", item.get("msg", "")).strip()
        and not (metrics or http)
    ):
        raise BadRecord(
            "empty_record", "No usable message, measurement or HTTP request."
        )
    lifecycle = re.match(
        r"^(?:build|deploy(?:ment)?|job|application|service|server|worker|migration) (?:completed|started|failed|stopped|succeeded|finished|restarted)\b",
        msg,
        re.I,
    )
    stack_frame = (
        events
        and not events[-1].excluded
        and re.match(r"(?:File |at |Caused by:|[\w.]+(?:Error|Exception):)", msg)
    )
    if not (
        level != "OTHER"
        or item
        or stamp
        or service
        or http
        or metrics
        or stack_frame
        or lifecycle
    ):
        raise BadRecord(
            "unrecognized", "No recognizable log prefix, measurement or HTTP request."
        )
    check_numbers(cleaned, item, metrics, quality, line_id, pools, service)
    critical = level in {"FATAL", "CRITICAL"}
    level = ALIASES.get(level, level)
    pattern = re.sub(
        r"\b(?:[0-9a-f]{8,}[-\w]*|\d+(?:\.\d+)?(?:ms|s)|\d{4,})\b",
        "*",
        cleaned,
        flags=re.I,
    )
    event = Event(
        id=line_id,
        time=stamp,
        invalid_time=bad_stamp,
        context=context,
        level=level,
        message=cleaned,
        masked=msg != cleaned,
        critical=critical,
        service=service,
        operation=operation,
        http=http,
        measurements=metrics,
        pattern=f"{level} {pattern}",
    )
    return event, any(not msg[m.end() :].strip(" \t\"'") for m in SECRET.finditer(msg))


def parse_events(lines, quality, aliases, continuation=False):
    events = []
    pools = {}
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        line_id = f"L{i}"
        try:
            if continuation:
                continuation = False
                event = Event(
                    id=line_id,
                    time="",
                    level="OTHER",
                    message="[redacted]",
                    masked=True,
                    pattern="OTHER [redacted]",
                )
            else:
                event, continuation = parse_event(
                    line, line_id, quality, events, pools, aliases
                )
        except BadRecord as exc:
            quality.flag(line_id, exc.code, str(exc))
            quality.excluded += 1
            event = Event(
                id=line_id,
                time="",
                level="OTHER",
                message="[Excluded from analysis]",
                masked=False,
                pattern="",
                excluded=True,
            )
        events.append(event)
    return events, continuation


def analyze(
    logs: str,
    *,
    extended_evidence: bool = False,
    strict_input: bool = False,
    mask_first: bool = False,
    source_key: bytes | None = None,
) -> Analysis:
    if INVALID_TEXT.search(logs):
        raise InputError(
            "invalid_encoding",
            "Use UTF-8 text without binary controls or replacement characters.",
        )
    if len(logs.encode()) > MAX_BYTES:
        raise InputError("too_large", "Log size exceeds 256 KiB.")
    lines = logs.removeprefix("\ufeff").splitlines()
    if len(lines) > MAX_LINES:
        raise InputError("too_many_lines", "Use at most 2,000 lines.")
    for i, line in enumerate(lines, 1):
        if len(line) > 4096:
            raise InputError("line_too_long", f"L{i} exceeds 4,096 characters.")
    if "PRIVATE KEY-----" in logs:
        raise InputError("private_key", "Remove private key blocks before analysis.")
    quality = Quality(lines=len(lines))
    aliases = Aliases()
    events, continuation = parse_events(lines, quality, aliases, mask_first)
    eligible = [e for e in events if not e.excluded]
    if not eligible:
        raise InputError(
            "no_events",
            "No usable events. Add a level, timestamp, HTTP request or JSON log message.",
            quality,
        )
    check_clocks(events, quality)
    if strict_input and quality.issue_count:
        raise InputError(
            "strict_input",
            "Strict mode stopped the investigation. Correct the flagged lines and retry.",
            quality,
        )
    counts = Counter(e.pattern for e in eligible)
    for e in events:
        e.count = counts[e.pattern]
    assessment = assess(eligible)
    insights = investigate_events(eligible, assessment)
    explain(eligible, assessment, insights)
    evidence = select_evidence(eligible, assessment, insights, extended_evidence)
    analysis = Analysis(
        quality=quality,
        events=events,
        levels=dict(Counter(e.level for e in events)),
        patterns=len(counts),
        masked=sum(e.masked for e in events),
        evidence=evidence,
        assessment=assessment,
        insights=insights,
    )
    if source_key:
        # Opaque join keys stay private to the collector and out of JSON snapshots.
        analysis._tokens = {
            alias: hmac.digest(
                source_key, (prefix + ":" + raw).encode(), "sha256"
            ).hex()
            for prefix, pool in aliases.values.items()
            for raw, alias in pool.items()
        }
    analysis._mask_next = continuation
    return analysis
