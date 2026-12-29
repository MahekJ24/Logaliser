"""Input handling, report persistence and history actions, isolated from real data."""

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.analysis import analyze
from app.findings import prompt
from app.main import create_app
from app.providers import Adapter
from app.storage import reports
from evaluations.robustness import cases


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "audit.db"))
    monkeypatch.setattr("app.main.load_dotenv", lambda *_: None)
    monkeypatch.setattr(
        "app.main.configured",
        lambda: {"mock": Adapter("Offline rules"), "gateway": Adapter("test")},
    )
    with TestClient(create_app()) as session:
        yield session


def test_strict_mode_stops_all_recoverable_cases_before_inference(client):
    with patch("app.analysis.assess") as score, patch("app.providers.infer") as infer:
        for _, title, expected, request in cases():
            if expected != "warn":
                continue
            body = {**request["json"], "strict_input": True, "routes": ["gateway"]}
            for path in ("/api/preview?details=true", "/api/reports"):
                r = client.post(path, json=body)
                assert r.status_code == 422 and r.json()["code"] == "strict_input", (
                    title
                )
                assert r.json()["quality"]["status"] == "rejected"
        score.assert_not_called()
        infer.assert_not_called()
    assert not client.get("/api/history").json()


def test_quarantine_and_masking_in_every_view(client, tmp_path):
    logs = 'INFO started\n\n{"msg":"GET /ghost 500 marker771"\nERROR connection refused token=marker772'
    body = {"logs": logs, "extended_evidence": True}
    preview = client.post("/api/preview?details=true", json=body).json()
    assert preview["sample"] == client.post("/api/preview", json=body).json()
    assert [r["id"] for r in preview["sample"]] == ["L1", "L4"]
    saved = client.post("/api/reports", json=body).json()
    analysis = saved["report"]["analysis"]
    assert analysis["quality"] == preview["quality"]
    assert analysis["quality"]["issues"][0]["line"] == "L3"
    assert analysis["assessment"]["scanned"] == 2
    assert analysis["events"][1]["excluded"] and "L3" not in analysis["evidence"]
    assert analysis["insights"]["impact"]["server_errors"] == 0
    html = client.get(saved["url"]).text
    assert "1 excluded" in html and 'href="#L3"' in html
    for surface in [
        json.dumps(saved),
        json.dumps(preview),
        html,
        prompt(analyze(logs)),
    ]:
        assert "marker77" not in surface and "ghost" not in surface
    assert b"marker77" not in (tmp_path / "audit.db").read_bytes()


@pytest.mark.parametrize(
    "recovery",
    ["25:15:00 INFO", "INFO", "09:59:59 INFO", "2026-10-01T10:00:01Z INFO", ""],
)
def test_bad_clocks_cannot_close_http_or_rule_incidents(recovery):
    a = analyze(f"10:00:00 ERROR GET /jobs 500\n{recovery} GET /jobs 200")
    assert a.quality.issue_count and a.insights.state == "open"
    assert not a.insights.impact.endpoints[0].episodes[0].recovery
    if recovery:
        signal = analyze(
            f"10:00:00 ERROR DNS lookup failed\n{recovery} DNS resolution restored"
        )
        assert not signal.assessment.ranked[0].recovery


def test_bounded_quality_list_and_physical_ids():
    a = analyze("\n".join(["{broken"] * 60 + ["ERROR disk full"]))
    assert a.quality.issue_count == a.quality.excluded == 60
    assert len(a.quality.issues) == 50
    assert a.evidence == ["L61"] and a.patterns == 1


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ('{"message":"GET /x 500","status":200}', "conflicting_http"),
        ('{"message":"GET /x 500","method":"POST"}', "conflicting_http"),
        ('{"message":"GET /x 500","path":"/z"}', "conflicting_http"),
        ('{"message":"service=a disk full","service":"b"}', "conflicting_service"),
        ('{"message":"ok","msg":"GET /x 500"}', "conflicting_message"),
        ('{"msg":"INFO x","level":"ERROR"}', "conflicting_level"),
        ('{"msg":"INFO x","level":"INFO","severity":"WARN"}', "conflicting_level"),
        ('{"msg":"a","msg":"b"}', "duplicate_key"),
        ('{"method":"GET"}', "incomplete_http"),
    ],
)
def test_untrustworthy_structured_fields_do_not_contribute(text, code):
    a = analyze("INFO first\n" + text)
    assert a.quality.issues[0].code == code
    assert a.events[1].excluded and a.assessment.scanned == 1
    assert not a.assessment.ranked and not a.insights.impact.server_errors


def test_drop_ambiguous_measurements_only():
    a = analyze(
        'INFO cpu=9% cpu=80% disk=22%\n{"message":"cpu=1%","cpu_pct":89}\nINFO memory=-9%'
    )
    assert [e.measurements for e in a.events] == [{"disk_pct": 22}, {}, {}]
    assert a.quality.issue_count == 3
    assert a.quality.excluded == 0


def test_duplicate_request_properties(client):
    r = client.post(
        "/api/reports",
        content='{"logs":"INFO one","logs":"ERROR disk full"}',
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422
    assert not client.get("/api/history").json()


def test_history_summaries_and_named_selections(client):
    original = client.post("/api/reports", json={"logs": "INFO job started"}).json()
    key = original["id"]
    path = "/api/reports/" + key
    store = client.app.state.store
    data = store.read(key)
    for _ in range(23):
        store.save(data)
    assert client.patch(path, json={"title": "  Batch A  "}).json() == {
        "id": key,
        "title": "Batch A",
    }
    assert client.get(path).json() == original["report"]
    summaries = client.get("/api/history").json()
    assert (
        len(summaries) == 24
        and summaries
        == client.get("/api/reports").json()
        + client.get("/api/reports?offset=20").json()
    )
    assert all(set(x) == {"id", "title", "created"} for x in summaries)
    assert [x["id"] for x in summaries if x["title"] == "Batch A"] == [key]
    survivor = store.save(data)
    assert (
        client.post(
            "/api/history/delete", json={"ids": [x["id"] for x in summaries]}
        ).status_code
        == 204
    )
    assert [x["id"] for x in client.get("/api/history").json()] == [survivor]
    assert client.patch(path, json={"title": "gone"}).status_code == 404


def test_history_guards_and_rollback_across_chunks(client):
    store = client.app.state.store
    keys = [f"{i:032x}" for i in range(401)]
    with store.engine.begin() as conn:
        conn.execute(
            reports.insert(),
            [dict(id=k, title="test", created="today", snapshot={}) for k in keys],
        )
    bulk = "/api/history/delete"
    for ids in [[], ["*"], keys[:1] * 2, [123], None]:
        assert client.post(bulk, json={"ids": ids}).status_code == 422
    for title in [" ", "\n", "x" * 101, 42, None]:
        assert (
            client.patch("/api/reports/" + keys[0], json={"title": title}).status_code
            == 422
        )
    assert (
        client.post(
            bulk, json={"ids": keys}, headers={"origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert client.post(bulk, json={"ids": keys + ["f" * 32]}).status_code == 409
    assert len(client.get("/api/history").json()) == 401
    assert client.post(bulk, json={"ids": keys}).status_code == 204
    assert not client.get("/api/history").json()
