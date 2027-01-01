"""Exercise grading against the real collector without requiring Docker locally."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.collect import Source, poll
from app.main import create_app
from lab.control import main
from lab.control.checks import PLAN, LabError, exercise

RESPONSES = {
    "ok": (201, "created"),
    "invalid": (422, "invalid_quantity"),
    "pool": (503, "pool_timeout"),
    "redis": (504, "redis_timeout"),
    "query": (504, "sqlstate_57014"),
    "exception": (500, "missing_sku"),
}
DEPENDENCIES = {
    "pool": ("pg-client", "PostgreSQL connection pool exhausted, pool usage=1/1"),
    "redis": ("redis-client", "Redis read timed out after 80ms"),
    "query": ("pg-client", "PostgreSQL query timed out SQLSTATE 57014"),
}


class Traffic:
    def __init__(self, client, path):
        self.client = client
        self.path = path
        path.touch()
        self.source = Source(
            name="checkout-lab",
            kind="file",
            path=str(path),
            start_at="beginning",
            save="all",
        )
        self.split = False
        self.break_trace = False
        self.contended = False
        self.tick = 0
        self.flush()

    def flush(self):
        poll(self.client.app.state.store, self.source, interval_seconds=10)

    def web(self, path):
        response = self.client.get(path)
        assert response.is_success
        return response.json()

    def send(self, mode):
        self.tick += 1
        trace = uuid4().hex

        def log(service, level, message, **fields):
            nonlocal line
            line += 1
            with self.path.open("a") as f:
                row = dict(
                    timestamp=f"2026-10-07T10:01:{self.tick:02}.00{line}Z",
                    trace_id=trace,
                    service=service,
                    level=level,
                    message=message,
                    **fields,
                )
                f.write(json.dumps(row) + "\n")
            if self.split:
                self.flush()

        line = 0
        code, outcome = RESPONSES[mode]
        if mode in DEPENDENCIES:
            dep, msg = DEPENDENCIES[mode]
            child = (
                {}
                if mode == "pool"
                else {"span_id": "cli-op", "parent_span_id": "api-op"}
            )
            caller = {} if mode == "redis" else {"dependency": dep}
            if child:
                caller["span_id"] = "api-op"
            log(dep, "ERROR", msg, **child)
            log("checkout", "ERROR", "Order creation failed", **caller)
            self.contended = mode == "pool"
        elif mode == "exception":
            log("checkout", "ERROR", "KeyError: missing sku in shopping cart")
        else:
            if self.contended:
                log("pg-client", "INFO", "PostgreSQL connection pool recovered")
                self.contended = False
            log(
                "checkout",
                "INFO",
                "Invalid quantity" if mode == "invalid" else "Order creation succeeded",
            )
        if self.break_trace:
            trace = uuid4().hex
        log(
            "edge",
            "ERROR" if code >= 500 else "INFO",
            f"POST /checkout {code} in 0.145s",
            dependency="checkout",
        )
        self.flush()
        return code, outcome


@pytest.fixture
def traffic(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "lab.db"))
    monkeypatch.setattr("app.main.load_dotenv", lambda *_: None)
    with TestClient(create_app()) as client:
        yield Traffic(client, tmp_path / "lab.log")


@pytest.mark.parametrize("split", [False, True])
def test_lab_matrix_with_one_or_many_poll_windows(traffic, split):
    traffic.split = split
    offset = 0
    for step in PLAN:
        result, offset = exercise(step, traffic.web, traffic.send, offset, timeout=0)
        assert result["passed"], (step.title, result)
        assert len(result["reports"]) == (result["events"] if split else 1)
    items = traffic.web("/api/incidents")["items"]
    assert len(items) == 4
    assert {i["rule"]: i["recurrences"] for i in items} == {
        "pool": 1,
        "database": 0,
        "timeout": 0,
        "exception": 0,
    }


def test_unlinked_edge_fails_even_with_correct_status(traffic):
    traffic.break_trace = True
    result, _ = exercise(PLAN[2], traffic.web, traffic.send, 0, timeout=0)
    assert result["code"] == 503 and result["checks"]["response"]
    assert not result["passed"] and not result["checks"]["incident count"]


def test_wrong_upstream_response_and_stale_run_are_detected(traffic):
    def wrong(mode):
        traffic.send(mode)
        return 201, "unverified"

    result, _ = exercise(PLAN[0], traffic.web, wrong, 0, timeout=0)
    assert not result["passed"] and not result["checks"]["response"]
    with pytest.raises(LabError, match="another run"):
        exercise(PLAN[1], traffic.web, traffic.send, 0, timeout=0)


def test_missing_poll_times_out(traffic):
    with pytest.raises(LabError, match="Timed out"):
        exercise(PLAN[0], traffic.web, lambda _: (201, "created"), 0, timeout=0)


def test_console_rejects_cross_origin_and_double_submit():
    with TestClient(main.create_app()) as client:
        assert len(client.get("/api/lab").json()["plan"]) == 10
        headers = {"X-Lab-Step": "1"}
        assert (
            client.post(
                "/api/next", headers={**headers, "origin": "https://outside.invalid"}
            ).status_code
            == 403
        )
        assert client.post("/api/next", headers={"X-Lab-Step": "2"}).status_code == 409
        assert client.post("/api/next").status_code == 422
        with patch(
            "lab.control.main.exercise", return_value=({"passed": True}, 100)
        ) as run:
            assert client.post("/api/next", headers=headers).is_success
            assert client.post("/api/next", headers=headers).status_code == 409
            assert run.call_count == 1
        assert client.get("/checks.py").status_code == 404


def test_download_is_self_contained_and_data_cannot_close_the_script_tag():
    from lab.control.report import render

    with TestClient(main.create_app()) as client:
        for path in ["/", "/lab.js", "/lab.css"]:
            assert client.get(path).is_success
        report = client.get("/results.html")
        assert "attachment" in report.headers["content-disposition"]
        assert '<script id="snapshot"' in report.text
        assert (
            'src="/lab.js"' not in report.text and 'href="/lab.css"' not in report.text
        )
    assert "</script><script>alert(1)" not in render(
        {"error": "</script><script>alert(1)"}
    )


def test_incorrect_link_basis_fails_the_live_grader(traffic):
    def tampered(path):
        result = traffic.web(path)
        if "activity" in result:
            result["activity"][-1]["basis"] = "parent_span"
        return result

    result, _ = exercise(PLAN[2], tampered, traffic.send, 0, timeout=0)
    assert result["checks"]["response"] and result["checks"]["evidence links"]
    assert not result["passed"] and not result["checks"]["relationship evidence"]
