"""Bounded normalization and masking before scoring, storage or inference."""

import json
import re
from collections import Counter
from datetime import UTC, datetime

from pydantic import BaseModel

from .correlation import explain, select_evidence
from .engine import Assessment, assess
from .incident import Insights, investigate_events
from .telemetry import OPERATION, SERVICE, RequestLog, readings, request_log, tag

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
    critical: bool = False
    service: str = ""
    operation: str = ""
    http: RequestLog | None = None
    measurements: dict[str, float] = {}


class Analysis(BaseModel):
    events: list[Event]
    levels: dict[str, int]
    patterns: int
    masked: int
    evidence: list[str]
    # Existing SQLite snapshots predate engine v3.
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


def fields(line: str) -> tuple[str, str, str, dict, str]:
    item = {}
    prefix = COMPOSE.match(line)
    source = prefix[0].split("|")[0].strip() if prefix else ""
    msg, level, stamp = COMPOSE.sub("", line), "", ""
    if msg.startswith("{"):
        try:
            item = json.loads(msg)
        except (ValueError, RecursionError):
            item = {}
        if isinstance(item, dict):
            body = item.get("message", item.get("msg", msg))
            if isinstance(body, str):
                msg = body
            level = str(
                item.get("level", item.get("severity", item.get("loglevel", "")))
            ).upper()
            stamp = str(item.get("timestamp", item.get("time", "")))
    if not STAMP.fullmatch(stamp):
        stamp = ""
    if not stamp and (match := SYSLOG.match(msg) or STAMP.match(msg)):
        stamp = match[1]
        msg = msg[match.end() :].lstrip()
    if not stamp and (access := ACCESS_TIME.match(msg)):
        try:
            stamp = datetime.strptime(access[1], "%d/%b/%Y:%H:%M:%S %z").isoformat()
        except ValueError:
            pass
    if not LEVEL.fullmatch(level):
        level = "OTHER"
        if not LEVEL.match(msg.lstrip("[")):
            msg = THREAD.sub("", msg)
        if match := LEVEL.match(msg.lstrip("[")):
            level = match[1].upper()
            msg = msg.lstrip("[")[match.end() :].lstrip("]: -")
    msg = msg.encode("utf-8", "replace").decode().strip() or "(empty message)"
    return (
        normalize(stamp) if stamp else "",
        level,
        msg,
        item if isinstance(item, dict) else {},
        source,
    )


ACTIVITY = re.compile(
    r"\b(payment processing|transaction rollback|customer notification|order creation|"
    r"email delivery|file upload|cache refresh|message delivery|data import|data export)"
    r"\s+(?:failed|delayed|timed out|stalled|rejected)\b",
    re.I,
)


def parse_events(lines: list[str]) -> list[Event]:
    events = []
    continuation = False
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        item, source = {}, ""
        if continuation:
            # Do not parse the continuation as a timestamp or structured data.
            stamp, level, msg, cleaned = "", "OTHER", "", "[redacted]"
            continuation = False
        else:
            stamp, level, msg, item, source = fields(line.strip())
            continuation = any(
                not msg[m.end() :].strip(" \t\"'") for m in SECRET.finditer(msg)
            )
            cleaned = redact(msg)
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
        http = request_log(cleaned, item)
        if http and redact(http.path) != http.path:
            http = None
        metrics = readings(cleaned, http is not None, item)
        critical = level in {"FATAL", "CRITICAL"}
        level = ALIASES.get(level, level)
        pattern = re.sub(
            r"\b(?:[0-9a-f]{8,}[-\w]*|\d+(?:\.\d+)?(?:ms|s)|\d{4,})\b",
            "*",
            cleaned,
            flags=re.I,
        )
        events.append(
            Event(
                id=f"L{i}",
                time=stamp,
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
        )
    return events


def analyze(logs: str, *, extended_evidence: bool = False) -> Analysis:
    if len(logs.encode()) > MAX_BYTES:
        raise ValueError("Log size exceeds 256 KiB")
    lines = logs.splitlines()
    if len(lines) > MAX_LINES or any(len(line) > 4096 for line in lines):
        raise ValueError("Use up to 2,000 lines of at most 4,096 characters each")
    if "PRIVATE KEY-----" in logs:
        raise ValueError("Remove private key blocks before analysis")
    events = parse_events(lines)
    if not events:
        raise ValueError("Add at least one log event")
    counts = Counter(e.pattern for e in events)
    for e in events:
        e.count = counts[e.pattern]
    assessment = assess(events)
    insights = investigate_events(events, assessment)
    explain(events, assessment, insights)
    evidence = select_evidence(events, assessment, insights, extended_evidence)
    return Analysis(
        events=events,
        levels=dict(Counter(e.level for e in events)),
        patterns=len(counts),
        masked=sum(e.masked for e in events),
        evidence=evidence,
        assessment=assessment,
        insights=insights,
    )
