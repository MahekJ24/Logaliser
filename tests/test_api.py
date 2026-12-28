import pytest
from fastapi.testclient import TestClient

from app.main import DEMO, create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr("app.main.load_dotenv", lambda *_: None)
    for key in ("OLLAMA_MODEL", "OPENAI_API_KEY", "GEMINI_API_KEY", "GATEWAY_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    with TestClient(create_app()) as client:
        yield client


def test_sample_and_history(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert "Checkout service disruption" in client.get("/").text
    assert client.get("/static/app.js").is_success
    assert client.get("/openapi.json").is_success
    preview = client.post("/api/preview", json={"logs": DEMO})
    assert len(preview.json()) == 10
    assert client.get("/api/reports").json() == []
    result = client.post("/api/reports", json={"logs": DEMO})
    assert result.status_code == 201
    body = result.json()
    key = body["id"]
    assert body["report"]["analysis"]["levels"] == {"INFO": 8, "WARN": 4, "ERROR": 6}
    assert body["report"]["results"][0]["finding"]["category"] == "database"
    assert client.get("/api/reports").json()[0]["id"] == key
    assert client.get("/api/reports?offset=1").json() == []
    assert "Database signal" in client.get(body["url"]).text
    path = "/api/reports/" + key
    assert client.get(path).json() == body["report"]
    with TestClient(create_app()) as restarted:
        assert restarted.get(path).json() == body["report"]
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 404
    assert client.get(path).status_code == 404


def test_safe_rendering_and_retention(client, tmp_path):
    result = client.post(
        "/api/reports",
        json={"logs": "INFO <script>alert(1)</script>\nERROR token=veryprivate"},
    )
    assert "veryprivate" not in result.text
    assert b"veryprivate" not in (tmp_path / "test.db").read_bytes()
    page = client.get(result.json()["url"])
    assert "&lt;script&gt;" in page.text and "<script>alert" not in page.text
    assert page.headers["cache-control"] == "no-store"


def test_rejections(client):
    url = "/api/reports"
    assert client.post(url, content="abc").status_code == 415
    assert client.post(url, json={"logs": "x" * 530000}).status_code == 413
    assert (
        client.post(
            url, json={"logs": "ok"}, headers={"origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert client.get("/", headers={"host": "example.net"}).status_code == 400
    for data in [
        {"logs": " "},
        {"logs": "ok", "routes": ["gateway"]},
        {"logs": "ok", "routes": ["mock", "mock"]},
        {"logs": "ok", "allow_fallback": True},
        {"logs": "ok", "routes": ["openai"]},
        {"logs": "ok", "allow_hosted": "false"},
        {"logs": "privatevalue", "extra": "privatevalue"},
    ]:
        r = client.post(url, json=data)
        assert r.status_code == 422 and "privatevalue" not in r.text
    assert client.post("/api/preview", json={"logs": " "}).status_code == 422
    assert client.get(url).json() == []


@pytest.mark.parametrize(
    "message",
    [
        "WARN session_id=marker438",
        "ERROR GET /asset?signature=marker438",
        "WARN password:\n\nmarker438",
        "ERROR X-Amz-Signature=marker438",
        '{"level":"WARN","msg":"sessionId=marker438"}',
    ],
)
def test_mask_before_analysis_storage_and_export(client, tmp_path, message):
    body = {"logs": message + "\nINFO ready"}
    assert "marker438" not in client.post("/api/preview", json=body).text
    saved = client.post("/api/reports", json=body)
    assert "marker438" not in saved.text and "ready" in saved.text
    assert "marker438" not in client.get(saved.json()["url"]).text
    assert "marker438" not in client.get("/api/reports/" + saved.json()["id"]).text
    assert b"marker438" not in (tmp_path / "test.db").read_bytes()


def test_offline_version_and_ranking(client, monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("Unexpected HTTP request")

    monkeypatch.setattr("httpx.AsyncClient.send", forbidden)
    record = client.post(
        "/api/reports",
        json={
            "logs": "ERROR No space left on device\nWARN lookup timed out\nunstructured"
        },
    ).json()
    assessment = record["report"]["analysis"]["assessment"]
    assert assessment["version"].startswith("3.")
    assert [r["rule"] for r in assessment["ranked"]] == ["storage", "timeout"]
    page = client.get(record["url"]).text
    assert "Offline knowledge base" in page and "Why this result?" in page
    assert "1 without a recognized level" in page
