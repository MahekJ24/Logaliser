import json

import pytest

from app.analysis import Analysis, analyze
from app.findings import sample
from app.main import DEMO
from app.telemetry import elapsed
from evaluations.compare import CASES, compare


def series(logs):
    return {(s.scope, s.name): s for s in analyze(logs).insights.series}


def test_sample_links_lifecycle_and_impact_without_extra_inference_data():
    a = analyze(DEMO)
    assert a.insights.state == "observed"
    assert [(p.stage, p.id) for p in a.insights.phases] == [
        ("onset", "L6"),
        ("escalation", "L7"),
        ("failure", "L8"),
        ("mitigation", "L16"),
        ("recovery", "L18"),
    ]
    row = a.insights.impact.endpoints[0]
    assert row.route == "POST /orders" and row.failures == 3
    episode = row.episodes[0]
    assert (episode.first, episode.last, episode.recovery) == ("L9", "L14", "L18")
    assert episode.deploy_gap_s == 35 and episode.seconds == 61
    assert len(sample(a)) == 10
    assert all(
        set(event) == {"id", "time", "level", "message", "count"} for event in sample(a)
    )


def test_old_snapshot_without_insights_or_telemetry_still_loads():
    old = analyze(DEMO).model_dump()
    old.pop("insights")
    for event in old["events"]:
        for key in ("service", "operation", "http", "measurements"):
            event.pop(key)
    for signal in old["assessment"]["ranked"]:
        signal.pop("service")
        signal.pop("last_match")
    assert Analysis.model_validate(old).insights is None


def test_limits_need_compatible_units_and_unambiguous_metric():
    data = series(
        "INFO latency=800ms threshold=0.5s\nINFO latency=210ms threshold=210ms\n"
        "INFO p95=9s p99=10s limit=2s\nINFO cpu=75% threshold=5ms\n"
        "INFO cpu=84% disk=80% threshold=70%\nINFO disk=94% limit=80% threshold=90%"
    )
    assert data["", "latency_ms"].breaches == ["L1"]
    assert data["", "latency_ms"].points[0].limit == 500
    assert all(s.peak.limit is None for k, s in data.items() if k[1] != "latency_ms")


@pytest.mark.parametrize(
    "logs",
    [
        "INFO pool size=0\nWARN unreleased connections=2",
        "INFO pool size=1\nWARN unreleased connections=2",
        "INFO svc=b pool size=20\nWARN svc=a unreleased connections=2",
        'INFO pool size=6\n{"level":"WARN","message":"test","unreleased_connections":1.5}',
    ],
)
def test_invalid_or_unrelated_denominators_do_not_generate_percentages(logs):
    assert all(s.name != "unreleased_pct" for s in series(logs).values())


def test_memory_units_pool_snapshots_and_ratios():
    data = series(
        "INFO memory used=512MiB limit=1GiB\nINFO disk usage=2GiB limit=0GiB\n"
        "INFO HikariPool-3 - Pool stats (total=15, active=6, idle=9, waiting=0)\n"
        "WARN unreleased database connections detected count=8"
    )
    assert data["", "memory_pct"].peak.value == 50 and ("", "disk_pct") not in data
    assert data["", "pool_pct"].peak.value == 40
    point = data["", "unreleased_pct"].peak
    assert (
        point.id,
        point.value,
        point.numerator,
        point.denominator,
        point.denominator_id,
    ) == ("L4", 53.33, 8, 15, "L3")


def test_rise_preserved_when_latency_falls_and_retries_are_not_timings():
    data = series(
        "INFO GET /a 200 in 200us\nINFO GET /b 200 in 23ms\nINFO GET /a 200 in 20ms\n"
        "ERROR GET /a 503 in 1s retry in 2s\nINFO GET /a 200 in 320ms"
    )
    s = data["GET /a", "latency_ms"]
    assert s.trend == "spike" and s.peak.value == 1000
    assert (s.rise.first.id, s.rise.last.id, s.rise.count) == ("L1", "L4", 3)
    assert data["GET /b", "latency_ms"].trend == "insufficient"


def test_critical_failure_and_recovery_are_scoped_to_service():
    a = analyze(
        "svc-a | ERROR DNS lookup failed\nsvc-b | CRITICAL DNS lookup failed\nsvc-a | INFO DNS lookup succeeded"
    )
    assert a.insights.service_states == {"svc-a": "observed", "svc-b": "open"}
    assert a.insights.state == "partial"
    lead = a.assessment.ranked[0]
    assert (lead.service, lead.matches, lead.severity, lead.recovery) == (
        "svc-b",
        1,
        "critical",
        None,
    )


def test_route_success_does_not_override_a_later_storage_error():
    a = analyze("ERROR GET /a 500\nERROR disk full\nINFO GET /a 200")
    assert a.insights.impact.endpoints[0].episodes[0].recovery == "L3"
    assert a.insights.state == "partial"


def test_episodes_preserve_retry_history_and_ignore_wrong_method():
    a = analyze(
        "10:03:01 ERROR POST /a 500\n10:03:04 INFO GET /a 200\n10:03:06 INFO POST /a 201\n"
        "10:03:14 ERROR POST /a 502\n10:03:15 WARN POST /a 429"
    )
    ep = a.insights.impact.endpoints[0].episodes
    assert len(ep) == 2 and ep[0].seconds == 5 and ep[1].recovery is None
    assert a.insights.impact.client_errors == 1 and a.insights.state == "open"


def test_correlation_window_boundaries():
    assert elapsed("23:59:59", "00:00:03") is None
    assert elapsed("10:00:00", "2026-05-10T10:00:03") is None
    assert elapsed("2026-05-10T10:00:00Z", "2026-05-10T10:00:03") is None
    assert (
        analyze(
            "ERROR GET /a 500\n" + "INFO progress\n" * 29 + "INFO GET /a 200"
        ).insights.state
        == "observed"
    )
    assert (
        analyze(
            "ERROR GET /a 500\n" + "INFO progress\n" * 30 + "INFO GET /a 200"
        ).insights.state
        == "open"
    )
    assert (
        analyze("09:00:00 ERROR GET /a 500\n09:05:00 INFO GET /a 200").insights.state
        == "observed"
    )
    assert (
        analyze("09:00:00 ERROR GET /a 500\n09:05:01 INFO GET /a 200").insights.state
        == "open"
    )


def test_access_times_and_unparseable_date():
    a = analyze(
        'host - - [21/Jun/2026:08:24:10 +0530] "GET /url HTTP/1.1" 500 99\n'
        'host - - [21/Jun/2026:02:54:11 +0000] "GET /url HTTP/1.1" 200 99\n'
        'host - - [21/Bad/2026:02:54:11 +0000] "GET /now HTTP/1.1" 200 99'
    )
    assert (
        a.insights.impact.endpoints[0].episodes[0].seconds == 1
        and a.events[2].time == ""
    )


def test_json_telemetry_excludes_secret_fields_and_private_query():
    rows = [
        dict(
            level="ERROR",
            message="job failed",
            method="GET",
            path="/a?token=shouldNeverPersist",
            status=502,
            secret="hidden",
        ),
        dict(
            level="ERROR",
            message="job failed",
            method="GET",
            path="/b",
            status=502,
            operation="sk-fake1234567890",
            service="ghp_fake1234567890",
        ),
        dict(level="INFO", message="test", method="GET", path="/\ud800", status=200),
    ]
    a = analyze("\n".join(json.dumps(r) for r in rows))
    assert a.events[0].http.route == "GET /a" and a.events[2].http is None
    assert not a.insights.repeats
    assert all(
        k not in a.model_dump_json()
        for k in ("shouldNeverPersist", "hidden", "fake1234567890")
    )


def test_lifecycle_operations_and_failed_action():
    a = analyze(
        "WARN Payment processing delayed\nERROR Transaction rollback failed\n"
        "ERROR Customer notification failed\nINFO pool reset failed"
    )
    assert a.insights.impact.operations == [
        "customer notification",
        "transaction rollback",
    ]
    assert a.insights.impact.degraded_operations == ["payment processing"]
    assert a.insights.state == "open"


def test_comparator_counts_mismatches_and_preserves_the_api_response():
    case = {
        **CASES[0],
        "expected": {
            **CASES[0]["expected"],
            "category": "capacity",
            "deploy_gap_s": 999,
        },
    }
    result = compare([case])
    assert result["matches"] == 0
    assert result["scores"]["Diagnosis"] == result["scores"]["Lifecycle"] == [0, 1]
    assert result["scores"]["Trends"] == [1, 1]
    assert (
        result["rows"][0]["report"]["results"][0]["finding"]["category"] == "database"
    )
