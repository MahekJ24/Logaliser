"""Exercise actual offline HTTP calls against a disposable, isolated report store."""

import argparse
import json
import os
import random
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.analysis import assess
from app.main import create_app
from app.providers import Adapter


def cases():
    # Labels are expected handling, independent of the returned diagnosis.
    for group, expected, samples in [
        (
            "Controls",
            "clean",
            [
                ("normal request", "12:30:00 INFO GET /check 200"),
                ("unknown incident", "ERROR task cancelled by worker"),
                (
                    "access log",
                    'host - - [12/Oct/2026:10:02:00 +0000] "GET /test HTTP/1.1" 500 42',
                ),
                (
                    "JSON Lines",
                    '{"level":"ERROR","message":"disk full"}\n{"level":"INFO","msg":"disk space restored"}',
                ),
                (
                    "mixed supported formats",
                    '12:30:00 WARN DNS lookup failed\n{"level":"INFO","time":"12:30:01","msg":"DNS lookup succeeded"}',
                ),
                ("physical blank lines", "\nINFO first\n\nERROR connection refused\n"),
                ("repeated legitimate failures", "ERROR disk full\n" * 35),
                (
                    "cross-service clocks",
                    "12:10:00 INFO service=web ready\n12:00:00 ERROR service=db disk full",
                ),
                ("Unicode text", "INFO job started ✓\nWARN सेवा विलंब"),
                ("UTF-8 BOM", "\ufeffERROR disk full"),
                (
                    "missing clocks by design",
                    "ERROR GET /checkout 503\nINFO GET /checkout 200",
                ),
                (
                    "UTC offset rollover",
                    "2026-01-31T23:59:58Z ERROR GET /a 500\n2026-02-01T05:30:02+05:30 INFO GET /a 200",
                ),
                (
                    "JSON metadata without message",
                    '{"service":"proxy","method":"GET","path":"/jobs","status":503}',
                ),
                ("credential masking", "ERROR disk full token=test-marker-995"),
                (
                    "regular traceback",
                    "ERROR job crashed\nTraceback (most recent call last):\n  File app.py, line 2\nKeyError: 'item'",
                ),
            ],
        ),
        (
            "Unusable",
            "reject",
            [
                ("zero bytes", ""),
                ("whitespace", " \t\n\n   "),
                ("not a log", "grocery list\nmilk, cheese, bananas"),
                ("numbers only", "100\n200\n500"),
                ("punctuation only", "---\n###\n==="),
                ("HTML document", "<!doctype html><html><h1>Maintenance</h1></html>"),
                ("binary with NUL", "INFO started\x00\x00\x03ERROR disk full"),
                ("damaged UTF-8", "INFO service started\nERROR file \ufffd decode"),
                (
                    "private key marker",
                    "-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----",
                ),
                ("truncated JSON", '{"level":"ERROR","message":"disk full"'),
                (
                    "array in place of JSONL",
                    '[{"level":"ERROR","message":"disk full"}]',
                ),
                ("empty JSON objects", "{}\n{}"),
                ("unrelated JSON records", '{"price":34,"currency":"INR"}'),
                (
                    "nested message",
                    '{"level":"ERROR","message":{"detail":"disk full"}}',
                ),
                (
                    "repeated JSON keys",
                    '{"level":"INFO","level":"ERROR","message":"disk full"}',
                ),
                (
                    "nonstandard JSON number",
                    '{"level":"INFO","message":"poll","cpu_pct":NaN}',
                ),
                (
                    "invalid JSON fragment with HTTP",
                    '{"msg":"GET /jobs 500","level":"ERROR",',
                ),
                (
                    "deeply nested value",
                    '{"message":' + "[" * 1300 + "0" + "]" * 1300 + "}",
                ),
            ],
        ),
        (
            "Recoverable",
            "warn",
            [
                (
                    "damaged line between events",
                    'INFO worker online\n{"message":"GET /ghost 500"\nERROR connection refused',
                ),
                (
                    "conflicting HTTP status",
                    '{"level":"ERROR","message":"GET /a 500","method":"GET","path":"/a","status":200}\nINFO checking',
                ),
                (
                    "contradictory level",
                    'INFO service ready\n{"level":"ERROR","msg":"INFO disk full"}',
                ),
                ("invalid level", 'INFO ok\n{"level":"ERR0R","msg":"disk full"}'),
                (
                    "prose mixed with events",
                    "ERROR disk full\nthis is an incomplete fragment",
                ),
                ("blank message", "INFO\nERROR disk full"),
                (
                    "invalid time may fake recovery",
                    "11:00:00 ERROR GET /buy 500\n25:61:00 INFO GET /buy 200",
                ),
                ("impossible calendar date", "2026-02-30T10:00:00Z ERROR disk full"),
                (
                    "JSON invalid timestamp",
                    '{"level":"ERROR","time":"yesterday","message":"disk full"}',
                ),
                (
                    "reversed timestamps",
                    "10:00:15 ERROR GET /a 500\n10:00:02 INFO GET /a 200",
                ),
                (
                    "mixed dated and undated clocks",
                    "2026-02-10T12:00:00Z ERROR GET /a 500\n12:00:02 INFO GET /a 200",
                ),
                (
                    "mixed timezone awareness",
                    "2026-02-10T12:00:00Z ERROR GET /a 500\n2026-02-10T12:00:02 INFO GET /a 200",
                ),
                (
                    "clock absent from recovery",
                    "10:00:00 ERROR GET /a 500\nINFO GET /a 200",
                ),
                ("unknown HTTP code", "INFO GET /health 999"),
                (
                    "nonnumeric status",
                    '{"message":"request","level":"INFO","method":"GET","path":"/a","status":"bad"}',
                ),
                ("percent above supported range", "WARN CPU utilization=130%"),
                ("negative percentage", "INFO memory=-5%"),
                ("negative duration", "INFO latency=-70ms"),
                ("invalid pool ratio", "WARN pool usage=42/12"),
                ("zero pool denominator", "WARN pool usage=0/0"),
                (
                    "impossible connection count",
                    "INFO pool size=4\nWARN unreleased connections=8",
                ),
                (
                    "boolean as number",
                    '{"level":"INFO","message":"poll","cpu_pct":true}',
                ),
                (
                    "fractional connections",
                    '{"level":"INFO","message":"poll","active_connections":1.2}',
                ),
                (
                    "infinite JSON metric",
                    '{"level":"INFO","message":"poll","memory_pct":1e310}',
                ),
                ("impossible threshold", "INFO disk=50% threshold=140%"),
                ("two values for one metric", "INFO cpu=80% cpu=12%"),
            ],
        ),
        (
            "Boundary",
            "clean",
            [
                ("2000 events", "INFO ok\n" * 2000),
                ("1000 failure episodes", "ERROR GET /a 503\nINFO GET /a 200\n" * 1000),
                ("4096 characters", "INFO " + "a" * 4091),
                ("256 KiB exactly", ("INFO " + "b" * 4090 + "\n") * 64),
                ("multibyte 256 KiB", ("INFO " + "é" * 2045 + "\n") * 64),
            ],
        ),
        (
            "Boundary",
            "reject",
            [
                ("2001 events", "INFO ok\n" * 2001),
                ("4097 characters", "INFO " + "x" * 4092),
                ("256 KiB plus one byte", ("INFO " + "b" * 4090 + "\n") * 64 + "x"),
                (
                    "multibyte 256 KiB plus two",
                    ("INFO " + "é" * 2045 + "\n") * 64 + "é",
                ),
            ],
        ),
    ]:
        for title, logs in samples:
            yield group, title, expected, {"json": {"logs": logs}}
    for title, request in [
        (
            "bad JSON request",
            dict(content=b'{"logs":', headers={"Content-Type": "application/json"}),
        ),
        (
            "wrong content type",
            dict(content=b"INFO ok", headers={"Content-Type": "text/plain"}),
        ),
        (
            "non UTF-8 request",
            dict(
                content=b'{"logs":"\xff"}', headers={"Content-Type": "application/json"}
            ),
        ),
        ("null logs", dict(json={"logs": None})),
        ("numeric logs", dict(json={"logs": 23})),
        ("missing logs", dict(json={})),
        ("oversize envelope", dict(json={"logs": "X" * 530000})),
    ]:
        yield "HTTP", title, "reject", request


def mutations():
    rng = random.Random(42)
    fields = [
        "message",
        "level",
        "severity",
        "service",
        "operation",
        "method",
        "path",
        "status",
        "time",
        "cpu_pct",
        "latency_ms",
        "unreleased_connections",
        "pool_size",
        "status_code",
        "timestamp",
    ]
    variants = [
        -1,
        True,
        None,
        2.3,
        [],
        {},
        "",
        "\ud800",
        "\x00",
        "\nINFO test",
        1e280,
        10**300,
        "x" * 512,
        False,
        "  ",
        "bad-time",
        "WARN",
        "ERROR",
        503,
        200,
        "token=marker-999",
        "\u2028",
    ]
    for i in range(1000):
        data = {"message": "GET /check 200", "level": "INFO", "time": "12:15:18"}
        for _ in range(rng.randint(1, 6)):
            data[rng.choice(fields)] = rng.choice(variants)
        text = json.dumps(data)
        if i % 4 == 0:
            text = text[: rng.randrange(len(text))]
        if i % 2 == 0:
            text = "10:00:00 ERROR GET /check 500\n" + text
        yield text


def check_mutations(client):
    """Stress the preview contract. These cases have no diagnosis labels."""
    stats = Counter()
    for i, logs in enumerate(mutations()):
        r = client.post("/api/preview?details=true", json={"logs": logs})
        assert r.status_code in (200, 422), (i, r.status_code)
        assert "marker-999" not in r.text, i
        quality = r.json()["quality"]
        assert (quality["status"] == "rejected") == (r.status_code == 422), i
        stats[quality["status"]] += 1
    assert client.get("/api/history").json() == []
    print("Seeded preview mutations", dict(stats))


def run(stress=False):
    rows = []
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, {"LOGALISER_DB": str(Path(tmp) / "audit.db")}),
        patch("app.main.load_dotenv", return_value=False),
        patch("app.main.configured", return_value={"mock": Adapter("Offline rules")}),
        patch("app.analysis.assess", wraps=assess) as rules,
        patch(
            "httpx.AsyncClient.send",
            side_effect=AssertionError("unexpected outbound request"),
        ) as outbound,
        TestClient(create_app(), raise_server_exceptions=False) as client,
    ):
        if stress:
            check_mutations(client)
        for group, title, expected, request in cases():
            rules.reset_mock()
            logs = request.get("json", {}).get("logs", "")
            r = client.post("/api/reports", **request)
            called = rules.call_count
            body = (
                r.json()
                if r.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            report = body.get("report", {})
            analysis = report.get("analysis", {})
            quality = analysis.get("quality") or body.get("quality") or {}
            finding = (report.get("results") or [{}])[0].get("finding") or {}
            summary = analysis.get("insights", {})
            saved = bool(body.get("id"))
            actual = (
                ("warn" if quality.get("issues") else "clean")
                if r.status_code == 201
                else "reject"
                if 400 <= r.status_code < 500
                else "error"
            )
            text = logs if isinstance(logs, str) else ""
            rendered = None
            if saved:
                assert client.get("/api/reports/" + body["id"]).json() == report
                rendered = client.get(body["url"]).status_code
            rows.append(
                dict(
                    group=group,
                    title=title,
                    expected=expected,
                    actual=actual,
                    status=r.status_code,
                    engine_calls=called,
                    saved=saved,
                    rendered=rendered,
                    category=finding.get("category"),
                    state=summary.get("state"),
                    failures=summary.get("impact", {}).get("server_errors"),
                    detail=body.get("detail"),
                    code=body.get("code"),
                    issues=quality.get("issues", []),
                    size=len(text.encode()),
                    lines=len(text.splitlines()),
                    example=text if len(text) < 320 else text[:80] + "…",
                    passed=actual == expected
                    and called == int(expected != "reject")
                    and saved == (expected != "reject")
                    and (not saved or rendered == 200)
                    and "test-marker-995" not in r.text,
                )
            )
        assert not outbound.call_count
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument(
        "--stress",
        action="store_true",
        help="Also exercise 1,000 deterministic JSON mutations on the preview API.",
    )
    args = parser.parse_args()
    rows = run(stress=args.stress)
    if args.output:
        args.output.write_text(
            json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
        )
    print(
        len(rows),
        Counter(r["actual"] for r in rows),
        Counter(r["status"] for r in rows),
        sum(r["engine_calls"] for r in rows),
        "rule calls",
    )
    for r in rows:
        if not r["passed"]:
            print(
                r["title"],
                r["expected"],
                "got",
                r["status"],
                r["actual"],
                r["category"],
                r["state"],
                r["failures"],
            )
    if args.strict and not all(r["passed"] for r in rows):
        raise SystemExit(1)
