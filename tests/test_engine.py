"""Offline v3 regression cases. No provider or database needed."""

import pytest
from pydantic import ValidationError

from app.analysis import Analysis, analyze
from app.findings import baseline, sample
from app.knowledge import KB, Dictionary, Rule


def lead(logs):
    return analyze(logs).assessment.ranked[0]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("Database write aborted, no space left on device", "storage"),
        ("Postgres: disk quota exceeded", "storage"),
        ("Database login rejected: authentication failed", "authentication"),
        ("MySQL 1040 too many connections", "pool"),
        ("SQL query failed, relation does not exist", "database"),
        ("Too many open files", "descriptors"),
        ("GET /api 429 Too many requests", "quota"),
        ("x509: certificate signed by unknown authority", "tls"),
        ("Container OOMKilled", "memory"),
        ("Connection reset by peer", "connection"),
        ("lookup api.example.test ENOTFOUND", "dns"),
        ("Warning: JWT has expired", "authentication"),
        ("Invalid JWT signature", "authentication"),
        ("Credentials expired", "authentication"),
        ("KeyError: field", "exception"),
        ("java.lang.NullPointerException", "exception"),
        ("upstream timed out", "timeout"),
    ],
)
def test_rule_coverage(text, rule):
    signal = lead("ERROR " + text)
    assert signal.rule == rule
    assert sum(signal.points.values()) == signal.score


@pytest.mark.parametrize(
    "line",
    [
        "WARN no database errors detected",
        "WARN DNS config is deprecated",
        "WARN Configuration key timeout is deprecated",
        "ERROR failure writing exception-report.txt",
        "INFO No space left on device",
        "INFO KeyError",
        "ERROR invalid tokenset",
        "WARN memory limit increased",
        "ERROR 502 bad gateway",
    ],
)
def test_abstain(line):
    a = analyze(line)
    assert not a.assessment.ranked
    assert baseline(a).category == "unknown"


def test_specificity_beats_incidental_keyword():
    assert lead("WARN Database check passed\nERROR DNS resolution failed").rule == "dns"
    assert (
        lead("WARN DNS config deprecated\nERROR Login failed").category
        == "authentication"
    )
    assert lead("ERROR postgres cannot start: no space left").rule == "storage"
    assert (
        lead("WARN no database errors, but credentials expired").rule
        == "authentication"
    )


def test_severity_and_recovery_are_separate():
    warn = "WARN DNS lookup failed"
    assert (
        lead(warn).severity
        == lead(warn + "\nERROR unrelated failure").severity
        == "low"
    )
    assert (
        lead("ERROR authentication failed\nINFO login succeeded").severity == "medium"
    )
    assert lead("FATAL JWT expired").severity == "critical"
    logs = (
        "WARN TCP connection timed out\nINFO retry succeeded\nERROR ValueError: amount"
    )
    app, net = analyze(logs).assessment.ranked
    assert app.category == "application" and net.recovery == "L2"
    assert net.points["recovery"] < 0
    assert lead("WARN TCP connection timed out\nINFO retry failed").recovery is None
    assert (
        lead(
            "ERROR DNS lookup failed\nINFO DNS lookup succeeded\nERROR DNS lookup failed"
        ).recovery
        is None
    )


def test_pool_evidence_and_recovery_window():
    a = analyze("""10:01:00 INFO Deployment started
10:01:10 ERROR connection pool exhausted
10:01:11 ERROR POST /pay 503 in 1200ms
10:01:12 ERROR connection pool exhausted
10:01:20 WARN Unreleased connections detected count=6
10:01:21 ERROR connection acquisition timeout
10:01:24 INFO GET /health 200
10:01:30 INFO pool reset
10:01:33 INFO POST /pay 201""")
    finding = baseline(a)
    assert finding.evidence_id == "L4" and finding.related_id == "L5"
    assert "2 reports" in finding.hypothesis and "possible leak" in finding.hypothesis
    assert finding.severity == "high"
    assert a.assessment.ranked[0].matches == 3
    assert set(a.evidence) >= {"L4", "L5", "L8", "L9"}
    markers = {t.id for t in a.assessment.timeline}
    assert {"L1", "L3", "L8", "L9"} <= markers and "L7" not in markers
    assert a.assessment.ranked[0].recovery is None


@pytest.mark.parametrize(
    "extra",
    [
        "10:01:01 INFO GET /health 200",
        "10:01:01 INFO GET /pay 200",
        "10:20:00 INFO POST /pay 201",
        "10:00:00 INFO POST /pay 200",
        "10:01:01 INFO POST /pay 200\n10:01:03 ERROR POST /pay 500",
    ],
)
def test_unrelated_stale_or_reversed_success_is_not_recovery(extra):
    a = analyze(
        "10:01:00 ERROR Database unavailable\n10:01:00 ERROR POST /pay 500\n" + extra
    )
    assert all("2xx" not in t.label for t in a.assessment.timeline)


def test_ignore_distant_support():
    a = lead(
        "10:01:02 ERROR connection pool exhausted\n10:20:52 WARN unreleased connections"
    )
    assert a.evidence == ["L1"]
    assert "leak" not in a.observation
    assert (
        lead("10:01:00 ERROR timeout\n10:10:00 INFO retry succeeded").recovery is None
    )
    assert (
        lead("ERROR timeout\n" + "INFO ok\n" * 31 + "INFO retry succeeded").recovery
        is None
    )


def test_full_input_before_excerpt():
    logs = "\n".join(f"ERROR job failed for worker {n}" for n in range(15))
    failure = "ERROR " + "x" * 310 + " database unavailable"
    for value in [logs + "\n" + failure, failure + "\n" + logs]:
        a = analyze(value)
        assert baseline(a).category == "database"
        assert a.assessment.scanned == 16
        assert len(a.evidence) == 10
        assert any("database unavailable" in e["message"] for e in sample(a))
        assert all(len(e["message"]) <= 180 for e in sample(a))


def test_ranking_is_stable_and_bounded():
    logs = "ERROR ENOSPC\nERROR credentials expired\nWARN DNS lookup failed\nERROR TypeError\nERROR disk full"
    a = analyze(logs)
    assert a == analyze(logs)
    assert len(a.assessment.ranked) == 3
    assert a.assessment.ranked[0].rule == "storage"
    assert all(set(s.evidence) <= set(a.evidence) for s in a.assessment.ranked)
    assert lead("WARN DNS lookup failed; DNS lookup failed").matches == 1
    assert lead("ERROR database offline\n" * 100).points["repeat"] == 3


@pytest.mark.parametrize(
    "line",
    [
        "checkout | 2026-12-28T10:59:00Z ERROR TypeError",
        "Dec 28 10:59:00 node checkout[23]: ERROR TypeError",
        '{"loglevel":"error","message":"TypeError"}',
        "ERR TypeError",
        "2026-12-28T10:59:00Z [worker-3] ERROR TypeError",
    ],
)
def test_extra_level_formats(line):
    a = analyze(line)
    assert a.levels == {"ERROR": 1}
    assert baseline(a).category == "application"


def test_rules_are_data_and_literal():
    rule = Rule.model_validate({**KB.rules["quota"].model_dump(), "terms": ["a.b"]})
    assert rule.match("a.b") == "a.b"
    assert rule.match("acb") is None
    for change in [
        {"terms": ["x", "X"]},
        {"weight": 30},
        {"primary": ["unlisted"]},
        {"typo": []},
        {"category": "unknown"},
        {"diagnostic": ["no note"]},
    ]:
        with pytest.raises(ValidationError):
            Rule.model_validate({**rule.model_dump(), **change})
    with pytest.raises(ValidationError):
        Dictionary.model_validate({"version": KB.version, "rules": {"bad key": rule}})


def test_legacy_snapshot():
    data = analyze("WARN timeout").model_dump()
    data.pop("assessment")
    data["events"][0].pop("critical")
    assert Analysis.model_validate(data).assessment is None
