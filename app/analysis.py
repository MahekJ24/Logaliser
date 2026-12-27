"""Bounded parsing and evidence selection, independent of the inference provider."""

import json
import re
from collections import Counter
from datetime import UTC, datetime

from pydantic import BaseModel

MAX_BYTES = 256 * 1024
MAX_LINES = 2000
LEVEL = re.compile(r"\b(DEBUG|TRACE|INFO|WARNING|WARN|ERROR|FATAL|CRITICAL)\b", re.I)
STAMP = re.compile(
    r"^\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?|\d\d:\d\d:\d\d(?:[.,]\d+)?)\]?"
)
ALIASES = {"WARNING": "WARN", "FATAL": "ERROR", "CRITICAL": "ERROR", "TRACE": "DEBUG"}
SECRET = re.compile(
    r"""(?isx)(["']?\b(?:password|passwd|pwd|secret|authorization|cookie|set-cookie|(?:x[-_])?api[-_]?key|(?:access[-_]|refresh[-_]|id[-_])?token|client[-_]secret)\b["']?\s*[:=]\s*).*"""
)
MASKS = [
    (re.compile(r"(?i)\b(?:bearer|basic)\s+\S+"), "[credential]"),
    (re.compile(r"(?i)(://)[^/\s@]+@"), r"\1[credential]@"),
    (re.compile(r"(?i)\b(?:sk-|gh[pousr]_|github_pat_|AIza)[a-z0-9_-]{10,}"), "[key]"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+"), "[email]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[ip]"),
]


def redact(text: str) -> str:
    text = SECRET.sub(r"\1[redacted]", text)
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


class Analysis(BaseModel):
    events: list[Event]
    levels: dict[str, int]
    patterns: int
    masked: int
    evidence: list[str]


def normalize(stamp: str) -> str:
    if len(stamp) < 19:
        return stamp
    try:
        parsed = datetime.fromisoformat(stamp.replace(",", "."))
        if parsed.tzinfo:
            return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return parsed.isoformat()
    except (ValueError, OverflowError):
        return ""


def parse(line: str, number: int) -> Event:
    msg, level, stamp = line, "", ""
    if line.startswith("{"):
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            item = {}
        if isinstance(item, dict):
            msg = item.get("message", item.get("msg", line))
            if not isinstance(msg, str):
                msg = line
            level = str(item.get("level", item.get("severity", ""))).upper()
            stamp = str(item.get("timestamp", item.get("time", "")))
    if not STAMP.fullmatch(stamp):
        stamp = ""
    if not stamp and (match := STAMP.match(msg)):
        stamp = match[1]
        msg = msg[match.end() :].lstrip()
    if not LEVEL.fullmatch(level):
        level = "OTHER"
        if match := LEVEL.match(msg.lstrip("[")):
            level = match[1].upper()
            msg = msg.lstrip("[")[match.end() :].lstrip("]: -")
    level = ALIASES.get(level, level)
    msg = msg.encode("utf-8", "replace").decode().strip() or "(empty message)"
    cleaned = redact(msg)
    # Keep response status codes but collapse request IDs and durations.
    pattern = re.sub(
        r"\b(?:[0-9a-f]{8,}[-\w]*|\d+(?:\.\d+)?(?:ms|s)|\d{4,})\b",
        "*",
        cleaned,
        flags=re.I,
    )
    return Event(
        id=f"L{number}",
        time=normalize(stamp),
        level=level,
        message=cleaned,
        masked=msg != cleaned,
        pattern=f"{level} {pattern}",
    )


def analyze(logs: str) -> Analysis:
    if len(logs.encode()) > MAX_BYTES:
        raise ValueError("Log size exceeds 256 KiB")
    lines = logs.splitlines()
    if len(lines) > MAX_LINES or any(len(line) > 4096 for line in lines):
        raise ValueError("Use up to 2,000 lines of at most 4,096 characters each")
    if "PRIVATE KEY-----" in logs:
        raise ValueError("Remove private key blocks before analysis")
    events = [parse(line.strip(), i) for i, line in enumerate(lines, 1) if line.strip()]
    if not events:
        raise ValueError("Add at least one log event")
    counts = Counter(e.pattern for e in events)
    for e in events:
        e.count = counts[e.pattern]
    # Select distinct high-priority patterns before restoring file order.
    weights = {"ERROR": 0, "WARN": 1, "INFO": 2}
    unique = {
        e.pattern: e.id for e in sorted(events, key=lambda e: weights.get(e.level, 3))
    }
    selected = list(unique.values())[:10]
    return Analysis(
        events=events,
        levels=dict(Counter(e.level for e in events)),
        patterns=len(counts),
        masked=sum(e.masked for e in events),
        evidence=[e.id for e in events if e.id in selected],
    )
