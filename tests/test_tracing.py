import json

import pytest
from fastapi.testclient import TestClient

from app.analysis import analyze
from app.findings import prompt, sample
from app.main import LINKED, create_app
from app.quality import InputError


def test_chain_observations_and_sampling():
    a = analyze(LINKED, extended_evidence=True)
    checkout, catalog = a.assessment.flows
    assert checkout.services == ["edge", "orders", "ledger"]
    assert checkout.failures == checkout.path == ["L5", "L7", "L8"]
    assert [(e.basis, e.seconds) for e in checkout.hops] == [
        ("both", 0.041),
        ("both", 0.028),
    ]
    assert catalog.events == ["L10", "L11"] and not catalog.hops
    assert checkout.duration_s == 0.19 and catalog.duration_s == 0.02
    assert a.assessment.ranked[0].rule == "storage"
    assert "possible propagation" in a.assessment.ranked[0].observation
    assert "checkout-42" not in a.model_dump_json() + prompt(a)
    assert "order-req" not in a.model_dump_json()
    target = next(row for row in sample(a) if row["id"] == "L8")
    assert any(
        x["source"] == "L7" and x["kind"] == "possible_propagation"
        for x in target["context"]["links"]
    )
    assert set(checkout.path) <= set(a.evidence)
    assert not a.quality.issue_count and a == analyze(LINKED, extended_evidence=True)


def test_json_and_text_with_inbound_traceparent():
    trace = "1234567890abcdef" * 2
    parent = "abcdef1234567890"
    child = json.dumps(
        {
            "level": "error",
            "time": "10:00:00",
            "service.name": "data",
            "message": "disk full",
            "traceparent": f"00-{trace}-{parent}-01",
        }
    )
    caller = (
        f"10:00:02 ERROR service=api traceId={trace} spanId={parent} GET /items 503"
    )
    a = analyze(child + "\n" + caller)
    assert a.assessment.flows[0].hops[0].basis == "parent_span"
    assert trace not in a.model_dump_json() and parent not in a.model_dump_json()


@pytest.mark.parametrize(
    "key", ["request_id", "X-Request-ID", "correlationId", "request.id"]
)
def test_request_fallback_with_explicit_dependency(key):
    first = f"10:00:00 ERROR service=orders {key}=visible-332 disk full"
    second = json.dumps(
        {
            "service": "edge",
            "level": "ERROR",
            "requestId": "visible-332",
            "time": "10:00:01",
            "msg": "POST /a 503",
            "peer.service": "orders",
        }
    )
    a = analyze(first + "\n" + second)
    assert a.assessment.flows[0].path == ["L1", "L2"]
    assert a.assessment.flows[0].hops[0].basis == "dependency"
    assert a.assessment.links[-1].confidence == "limited"
    assert "visible-332" not in prompt(a)


@pytest.mark.parametrize(
    "target",
    [
        "10:00:01 ERROR service=web trace_id=ABC upstream=cache GET /a 500",
        "10:00:01 ERROR service=web trace_id=abc upstream=cache GET /a 500",
        "10:00:01 ERROR service=web trace_id=abc GET /a 500",
        "10:00:01 INFO service=web trace_id=abc dependency=data GET /a 200",
        "10:00:01 ERROR service=web trace_id=abc dependency=data no errors",
        "10:00:00 ERROR service=web trace_id=abc dependency=data GET /a 500",
        "09:59:59 ERROR service=web trace_id=abc dependency=data GET /a 500",
        "10:05:01 ERROR service=web trace_id=abc dependency=data GET /a 500",
        "25:61:00 ERROR service=web trace_id=abc dependency=data GET /a 500",
        "ERROR service=web trace_id=abc dependency=data GET /a 500",
        "10:00:01 ERROR service=data trace_id=abc dependency=data GET /a 500",
        "10:00:01 ERROR service=web dependency=data GET /a 500",
        "10:00:01 ERROR service=web request_id=abc dependency=data GET /a 500",
        "10:00:01 ERROR service=web trace_id=abc span_id=xyz dependency=data GET /a 500",
    ],
)
def test_no_direction_inferred_from_id_or_time_alone(target):
    a = analyze(
        "10:00:00 ERROR service=data trace_id=abc parent_span_id=other disk full\n"
        + target
    )
    assert not any(flow.hops for flow in a.assessment.flows)
    assert all(edge.kind != "possible_propagation" for edge in a.assessment.links)


def test_aliases_do_not_bridge_unrelated_traces_or_query_strings():
    a = analyze(
        "10:00:00 ERROR service=data request_id=retry trace_id=one disk full\n"
        "10:00:01 ERROR service=api request_id=retry trace_id=two dependency=data GET /a 500\n"
        "10:00:02 ERROR service=web GET /?trace_id=one 503"
    )
    assert not a.assessment.flows
    assert not a.events[-1].context.key
    assert a.events[-1].http.status == 503


def test_untimed_group_is_context_only_and_collisions_split():
    a = analyze(
        "ERROR service=api request_id=req GET /a 500\nERROR service=db request_id=req disk full\n"
        + "INFO waiting\n" * 32
        + "INFO service=app request_id=req done"
    )
    (flow,) = a.assessment.flows
    assert flow.events == ["L1", "L2"] and not flow.path and flow.duration_s is None
    a = analyze(
        "10:00:00 ERROR service=api trace_id=one span_id=s01 parent_span_id=top disk full\n"
        "10:00:01 ERROR service=other trace_id=one parent_span_id=top disk full\n"
        "10:00:02 ERROR service=web trace_id=one span_id=top GET /a 500"
    )
    assert not a.assessment.flows[0].path


@pytest.mark.parametrize(
    "field",
    [
        "requestId=null",
        "trace_id=abc traceId=def",
        "traceparent=broken",
        "traceparent=00-" + "0" * 32 + "-" + "a" * 16 + "-01",
        "span_id=abc parent_span_id=abc",
    ],
)
def test_unusable_id_fields_do_not_poison_diagnosis(field):
    logs = f"ERROR service=orders {field} disk full"
    a = analyze(logs)
    assert a.quality.issues[0].code == "invalid_context"
    assert a.assessment.ranked[0].rule == "storage" and a.events[0].context.invalid
    with pytest.raises(InputError):
        analyze(logs, strict_input=True)


def test_different_request_does_not_create_a_local_causal_edge():
    a = analyze(
        "ERROR service=db request_id=one disk full\nERROR service=db request_id=two database write failed\nERROR service=db request_id=three POST /a 503"
    )
    assert not any(
        e.kind in ("possible_cause", "possible_impact") for e in a.assessment.links
    )


def test_api_trace_reloads_without_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "test.db"))
    with TestClient(create_app()) as client:
        saved = client.post("/api/reports", json={"logs": LINKED}).json()
        assert client.get("/api/reports/" + saved["id"]).json() == saved["report"]
        html = client.get(saved["url"]).text
        assert "Possible failure path" in html and "Shared request context" in html
        assert 'data-flow="T1"' in html
        assert b"checkout-42" not in (tmp_path / "test.db").read_bytes()


def test_2000_timed_hops_stay_bounded():
    lines = "\n".join(
        f"12:00:00.{i:06} ERROR service=s{i} trace_id=abc dependency=s{i - 1} fail"
        for i in range(2000)
    )
    a = analyze(lines)
    (flow,) = a.assessment.flows
    assert len(flow.path) == 2000 and len(flow.hops) == 1999
    assert {"L1", "L2000"} <= set(a.evidence)


def test_successful_retry_breaks_a_stale_failure_chain():
    a = analyze(
        "10:00:00 ERROR service=ledger trace_id=order parent_span_id=caller disk full\n"
        "10:00:01 INFO service=ledger trace_id=order retry succeeded\n"
        "10:00:02 ERROR service=web trace_id=order span_id=caller dependency=ledger GET /a 500"
    )
    assert a.assessment.flows[0].failures == ["L1", "L3"]
    assert not a.assessment.flows[0].hops
