"""Check the claims of an investigation, including what it must leave unknown."""

import json

import pytest
from fastapi.testclient import TestClient

from app.analysis import analyze
from app.findings import baseline, sample
from app.main import RECURRING, create_app
from app.providers import Adapter, Investigation, payload


def test_recurring_storage_reconstruction():
    a = analyze(RECURRING)
    lead = a.assessment.ranked[0]
    assert (lead.rule, lead.confidence, lead.recovery) == ("storage", "high", None)
    storage = [ep for ep in a.assessment.episodes if ep.rule == "storage"]
    assert [(ep.first, ep.recovery, ep.relapse_after_s) for ep in storage] == [
        ("L12", "L23", None),
        ("L28", None, 31),
    ]
    info = a.insights
    assert info.state == "partial"
    assert info.service_states == dict(
        reports="open",
        auth="observed",
        mailer="observed",
        assets="observed",
        mirror="quiet",
        monitor="quiet",
    )
    assert {
        ("L20", "response"),
        ("L21", "mitigation"),
        ("L23", "restoration"),
        ("L25", "recovery"),
        ("L29", "relapse"),
    } <= {(p.id, p.stage) for p in info.phases}
    cleanup, reset = info.interventions
    assert cleanup.bytes_removed == 8 * 1024**3 and cleanup.removed == "8 GiB"
    assert (
        cleanup.before.value,
        cleanup.after.value,
        cleanup.relapse,
        cleanup.relapse_after_s,
    ) == (100, 64, "L27", 30)
    assert reset.effect == "unverified"
    row = next(
        r
        for r in info.impact.endpoints
        if r.service == "reports" and r.route == "POST /exports"
    )
    first, second = row.episodes
    assert (first.first, first.seconds, first.deploy_gap_s) == ("L14", 45, 50)
    assert (
        second.first,
        second.previous_recovery,
        second.relapse_after_s,
        second.recovery,
    ) == ("L29", "L25", 28, None)
    assert {
        ("L12", "L13", "possible_cause"),
        ("L13", "L14", "possible_impact"),
        ("L25", "L29", "http_relapse"),
        ("L23", "L28", "recurrence"),
    } <= {(e.source, e.target, e.kind) for e in a.assessment.links}
    by_id = {e.id: e for e in a.events}
    assert all(
        by_id[e.source].service == by_id[e.target].service for e in a.assessment.links
    )
    f = baseline(a)
    assert "8 GiB" in f.hypothesis and "96% in 30 s" in f.hypothesis
    assert "28 s later" in f.hypothesis and "42.61×" in f.hypothesis
    assert "growth" in f.next_check and len(f.hypothesis) <= 600
    assert set(a.evidence) == {
        f"L{n}" for n in [11, 12, 14, 18, 21, 22, 25, 26, 28, 29]
    }


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("DNS lookup failed", "Could not connect"),
        ("disk full", "Database write failed"),
        ("Connection pool exhausted", "Transaction failed"),
        ("Out of memory", "Worker terminated"),
        ("connection refused", "upstream request timeout"),
    ],
)
def test_possible_causes_require_direction_proximity_and_same_service(first, second):
    def links(logs):
        return [e for e in analyze(logs).assessment.links if e.kind == "possible_cause"]

    header = "10:00:00 ERROR service=api " + first
    (edge,) = links(header + "\n10:00:03 ERROR service=api " + second)
    assert edge.confidence == "moderate"
    assert not links(header + "\n10:00:03 ERROR service=other " + second)
    assert not links(header + "\n09:59:59 ERROR service=api " + second)
    assert not links(header + "\n10:10:00 ERROR service=api " + second)
    assert not links(header + "\n10:00:03 ERROR service=api No " + second)


def test_closed_signal_cannot_explain_a_later_error():
    a = analyze(
        "ERROR disk full\nINFO disk space restored\nERROR Database write failed"
    )
    assert not [e for e in a.assessment.links if e.kind == "possible_cause"]
    assert a.insights.state == "open"


def test_unrelated_success_in_same_service():
    a = analyze(
        "ERROR no space left on device\nERROR authentication failed\nINFO login succeeded"
    )
    assert a.insights.state == "partial"
    assert a.assessment.ranked[0].recovery is None
    assert analyze("ERROR disk full\nINFO GET /health 200").insights.state == "open"


@pytest.mark.parametrize(
    "suffix", ["failed", "cancelled", "skipped", "pending", "scheduled", "dry-run"]
)
def test_failed_or_proposed_cleanup_is_not_a_completed_action(suffix):
    a = analyze(
        f"WARN disk=100%\nERROR disk full\nINFO archive cleanup completed {suffix}\nINFO disk=40%"
    )
    assert not a.insights.interventions and a.insights.state == "open"


@pytest.mark.parametrize(
    ("reading", "effect"), [("92", "lower"), ("95", "unchanged"), ("98", "higher")]
)
def test_before_and_after_do_not_imply_resolution(reading, effect):
    a = analyze(
        f"WARN disk=95%\nERROR disk full\nINFO Deleted old logs size=2.5GB\nINFO disk={reading}%"
    )
    (item,) = a.insights.interventions
    assert item.bytes_removed == 2_500_000_000
    assert item.effect == effect and a.insights.state == "mitigated"
    assert a.assessment.ranked[0].recovery is None


def test_no_false_attribution_with_multiple_actions_or_wrong_service():
    a = analyze(
        "WARN service=api disk=95%\nINFO service=api disk cleanup completed\n"
        "INFO service=api deleted old logs\nINFO service=api disk=67%"
    )
    assert len(a.insights.interventions) == 2
    assert all(item.effect == "unverified" for item in a.insights.interventions)
    a = analyze(
        "WARN service=api disk=95%\nINFO service=api volume expanded size=40GB\nINFO service=other disk=45%"
    )
    (item,) = a.insights.interventions
    assert item.bytes_removed is None and item.effect == "unverified"


def test_rates_respect_invalid_clocks_zero_baseline_and_plateaus():
    (s,) = analyze(
        "17:00:00 INFO CPU=0%\n17:00:02 INFO CPU=10%\n17:00:05 INFO CPU=10%\n17:00:05 INFO CPU=7%\n17:00:00 INFO CPU=13%"
    ).insights.series
    assert s.peak_multiple is None
    assert [(p.direction, p.rate_per_second) for p in s.segments] == [
        ("rising", 5),
        ("steady", 0),
        ("falling", None),
        ("rising", None),
    ]
    assert s.segments[-1].seconds is None
    (s,) = analyze("INFO disk=50%\nINFO disk=90%").insights.series
    assert s.segments[0].rate_per_second is None


def test_extended_preview_equals_gateway_user_message_and_survives_save(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr("app.main.load_dotenv", lambda *args: None)
    logs = RECURRING.replace(
        "Database write failed", "Database write failed password=never-share"
    )
    body = {"logs": logs, "extended_evidence": True}
    with TestClient(create_app()) as client:
        preview = client.post("/api/preview", json=body).json()
        assert len(preview) == 16 and all("context" in e for e in preview)
        ids = {e["id"] for e in preview}
        assert {
            f"L{n}" for n in (11, 12, 13, 14, 16, 18, 21, 22, 23, 25, 26, 27, 28, 29)
        } <= ids
        assert all(
            edge["source"] in ids for e in preview for edge in e["context"]["links"]
        )
        assert "never-share" not in json.dumps(preview)
        job = Investigation(**body, routes=["gateway"])
        a = analyze(logs, extended_evidence=True)
        assert sample(a) == preview
        _, request = payload("gateway", Adapter("demo"), job, a)
        assert json.loads(request["messages"][1]["content"]) == preview
        assert request["routing"]["privacy_policy"] == "local_only"
        assert not request["routing"]["allow_fallback"]
        saved = client.post("/api/reports", json=body).json()
        assert client.get("/api/reports/" + saved["id"]).json() == saved["report"]
        html = client.get(saved["url"]).text
        assert "Episode 2" in html and "Actions and outcomes" in html
        assert 'href="#L29"' in html and "never-share" not in html
        assert "Showing the first 10" not in html


def test_every_episode_keeps_its_own_recovery_with_blank_lines():
    a = analyze(
        "08:00:00 ERROR DNS lookup failed\n\n08:00:03 INFO retry succeeded\n08:00:04 ERROR DNS lookup failed\n08:00:12 INFO DNS resolution restored"
    )
    one, two = a.assessment.episodes
    assert one.recovery == "L3" and two.recovery == "L5" and two.relapse_after_s == 1
    assert a.insights.state == "observed"


def test_sample_limits_many_repeated_episodes():
    logs = "\n".join(["ERROR GET /api 500", "INFO GET /api 200"] * 60)
    a = analyze(logs)
    assert len(a.evidence) <= 10 and len(a.insights.impact.endpoints[0].episodes) == 60
    assert {"L117", "L118", "L119", "L120"} <= set(a.evidence)
    assert all(k in a.evidence for k in a.assessment.sample_reasons)


@pytest.mark.parametrize(
    ("result", "state"), [("98", "partial"), ("100", "partial"), ("41", "observed")]
)
def test_resource_pressure_needs_a_corroborating_drop(result, state):
    a = analyze(
        "WARN disk=100% threshold=90%\nERROR disk full\nERROR POST /jobs 500\n"
        f"INFO disk={result}% threshold=90%\nINFO POST /jobs 201"
    )
    assert a.insights.state == state
