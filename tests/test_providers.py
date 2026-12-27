import asyncio
import json

import httpx
import pytest

from app.analysis import analyze
from app.findings import baseline
from app.providers import Adapter, Investigation, configured, investigate

LOGS = "ERROR database offline password=veryprivate"
FINDING = baseline(analyze(LOGS)).model_dump()


def run(handler, routes=("gateway",), **options):
    job = Investigation(logs=LOGS, routes=list(routes), **options)
    configured = {
        r: Adapter("test", "https://example.org", "api-secret", 1, 2) for r in routes
    }
    return asyncio.run(investigate(job, configured, httpx.MockTransport(handler)))


def reply(finding=FINDING, provider="ollama"):
    return httpx.Response(
        200,
        headers={"x-request-id": "abc"},
        json={
            "model": provider + "/demo",
            "gateway": {"request_id": "abc", "provider": provider},
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            "choices": [{"message": {"content": json.dumps(finding)}}],
        },
    )


def test_gateway_contract():
    def handle(request):
        body = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer api-secret"
        assert "veryprivate" not in request.content.decode()
        assert body["routing"] == {
            "privacy_policy": "local_only",
            "allowed_providers": ["mock", "ollama"],
            "allow_fallback": False,
        }
        assert body["response_format"]["json_schema"]["strict"]
        spec = body["response_format"]["json_schema"]["schema"]
        assert spec["additionalProperties"] is False
        assert all(p["type"] == "string" for p in spec["properties"].values())
        assert spec["properties"]["evidence_id"]["enum"] == ["L1"]
        return reply()

    r = run(handle).results[0]
    assert r.finding.model_dump() == FINDING and r.estimated_usd == 0.00002
    assert r.request_id == "abc" and r.model == "ollama/demo"


def test_fallback_explicit_and_local():
    def handle(request):
        routing = json.loads(request.content)["routing"]
        assert routing["allow_fallback"] and routing["privacy_policy"] == "local_only"
        return reply()

    assert run(handle, allow_fallback=True).results[0].estimated_usd is None


def test_hosted_gateway_requires_consent():
    assert run(lambda _: reply(provider="gemini")).results[0].error

    def handle(request):
        assert json.loads(request.content)["routing"] == {"allow_fallback": False}
        return reply(provider="gemini")

    assert run(handle, allow_hosted=True).results[0].provider == "gemini"


def test_native_adapters():
    def handle(request):
        body = json.loads(request.content)
        assert "routing" not in body and "veryprivate" not in request.content.decode()
        if "contents" in body:
            assert request.headers["x-goog-api-key"] == "api-secret"
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(FINDING)}]}}
                    ]
                },
            )
        if "format" in body:
            assert "authorization" not in request.headers
            return httpx.Response(
                200, json={"message": {"content": json.dumps(FINDING)}}
            )
        assert body["store"] is False
        return reply()

    report = run(handle, ("ollama", "gemini", "openai"), allow_hosted=True)
    assert [r.provider for r in report.results] == ["ollama", "gemini", "openai"]
    assert all(r.finding.category == "database" for r in report.results)


@pytest.mark.parametrize(
    "failure",
    [301, 401, 429, 500, 503, "timeout", "connection", "invalid", "citation", "huge"],
)
def test_failure_isolation_and_no_bypass(failure):
    seen = []

    def handle(request):
        seen.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("veryprivate")
        if failure == "connection":
            raise httpx.ConnectError("veryprivate")
        if failure == "citation":
            return reply({**FINDING, "related_id": "L99"})
        if failure == "huge":
            return httpx.Response(200, content=b"x" * 65537)
        if failure == "invalid":
            return httpx.Response(200, json={})
        return httpx.Response(
            failure,
            headers={"location": "https://example.org/next", "x-request-id": "abc"},
            text="veryprivate",
        )

    report = run(handle, ("gateway", "mock"))
    bad, good = report.results
    assert len(seen) == 1 and bad.error and not bad.finding and good.finding
    if isinstance(failure, int):
        assert bad.request_id == "abc"
    assert "veryprivate" not in report.model_dump_json()


def test_configuration(monkeypatch):
    for k in (
        "GATEWAY_MODEL",
        "GATEWAY_PORT",
        "GATEWAY_INPUT_USD_PER_MILLION",
        "GATEWAY_OUTPUT_USD_PER_MILLION",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GATEWAY_API_KEY", "api-secret")
    monkeypatch.setenv("OLLAMA_MODEL", "local:small")
    config = configured()
    assert config["gateway"].model == "demo"
    assert config["gateway"].url == "http://127.0.0.1:3000/v1/chat/completions"
    assert "api-secret" not in repr(config)
    monkeypatch.setenv("OLLAMA_MODEL", "foo:cloud")
    with pytest.raises(ValueError):
        configured()
