from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import create_app


def test_demo_replays_real_reports_in_disposable_store(tmp_path, monkeypatch):
    original = tmp_path / "original.db"
    monkeypatch.setenv("LOGALISER_DB", str(original))
    monkeypatch.setenv("GATEWAY_API_KEY", "never_used")
    with (
        patch("app.main.configured", side_effect=AssertionError),
        patch("app.providers.infer", side_effect=AssertionError),
        TestClient(create_app(demo=True)) as client,
    ):
        db = Path(client.app.state.store.engine.url.database)
        assert db.is_file() and not original.exists()
        assert "Offline demo" in client.get("/incidents").text
        assert client.get("/static/incidents.js").is_success

        def state():
            return client.get("/api/incidents").json()

        def advance(step):
            return client.post(f"/api/demo/advance?step={step}", json={})

        def ledger():
            return next(i for i in state()["items"] if i["service"] == "ledger")

        first = ledger()
        endpoint = "/api/incidents/" + first["id"]

        def action(name, item, **kwargs):
            return client.post(
                endpoint + "/status",
                json={"action": name, "revision": item["revision"]},
                **kwargs,
            )

        assert first["state"] == "open" and first["rule"] == "storage"
        assert (
            action(
                "resolve", first, headers={"origin": "https://other.invalid"}
            ).status_code
            == 403
        )
        assert action("garbage", first).status_code == 422
        assert action("reopen", first).status_code == 409
        assert action("investigate", first).json()["state"] == "investigating"
        assert action("resolve", first).status_code == 409
        assert advance(1).json()["step"] == 2
        assert advance(1).status_code == 409
        assert (
            ledger()["services"] == ["ledger", "orders", "edge"]
            and ledger()["impacts"] == 2
        )
        assert {i["rule"] for i in state()["items"]} == {"dns", "storage"}
        assert advance(2).json()["step"] == 3 and ledger()["state"] == "recovering"
        resolved = action("resolve", ledger()).json()
        assert resolved["state"] == "resolved"
        assert advance(3).json()["step"] == 4
        assert ledger()["state"] == "open" and first["id"] == ledger()["id"]
        assert (
            ledger()["recurrences"],
            ledger()["batches"],
            ledger()["failures"],
            ledger()["impacts"],
        ) == (1, 4, 2, 4)
        detail = client.get(endpoint).json()
        for event in detail["activity"]:
            if event["report"]:
                report = client.get("/api/reports/" + event["report"]).json()
                assert event["line"] in [e["id"] for e in report["analysis"]["events"]]
                assert report["results"][0]["route"] == "mock"
        assert action("resolve", ledger()).is_success
        assert action("reopen", ledger()).json()["recurrences"] == 1
        assert advance(4).json()["step"] == 1
        assert ledger()["batches"] == 1 and ledger()["recurrences"] == 0
        assert len(client.get("/api/history").json()) == 1
        assert client.get("/api/reports/" + first["latest_report"]).status_code == 404
    assert not db.exists() and not original.exists()
