"""Integration tests use actual file reads, the offline engine and a migrated SQLite store."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.collect import Source, poll
from app.main import BRANCHED, DEMO, create_app
from app.monitor import Action, Change, board, detail, transition
from app.sources import Cursor, StaleCursor, checkpoint, commit_poll, summaries
from app.storage import StaleSelection, Store

FULL = "2026-10-07T10:00:01Z ERROR service=ledger trace_id=private-id-12 request_id=job-123 parent_span_id=caller-123 no space left on device"
NEXT = "2026-10-07T10:00:02Z ERROR service=orders trace_id=private-id-12 request_id=job-123 span_id=caller-123 dependency=ledger POST /orders 503"
RESTORE = "2026-10-07T10:02:00Z INFO service=ledger disk space restored"


@pytest.fixture
def stream(tmp_path, monkeypatch):
    path = tmp_path / "fixture.log"
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "fixture.db"))
    store = Store()
    source = Source(name="web", kind="file", path=str(path), start_at="beginning")

    def append(*records):
        with path.open("a") as log:
            log.writelines(line + "\n" for line in records)
        return poll(store, source)

    yield store, source, path, append
    store.engine.dispose()


def test_persists_links_across_restart_without_disclosing_correlation_fields(stream):
    store, source, _, append = stream
    a = append(FULL)
    store.engine.dispose()
    reopened = Store()
    try:
        b = append(NEXT)
        (case,) = board(reopened)
        assert case.services == ["ledger", "orders"]
        assert (case.batches, case.failures, case.impacts) == (2, 1, 1)
        before, after = detail(reopened, case.id)["activity"]
        assert after.previous_report == a.last_report == before.report
        assert after.report == b.last_report and after.previous_line == "L1"
        cursor = checkpoint(store, source.name)
        assert len(cursor.trail) == 2
        public = (
            str(summaries(store))
            + str(detail(store, case.id))
            + store.read(a.last_report).model_dump_json()
        )
        for key in (
            "private-id-12",
            "job-123",
            "caller-123",
            cursor.join_key,
            cursor.trail[0].token,
        ):
            assert key not in public
        assert "private-id-12" not in cursor.model_dump_json()
        assert poll(store, source).status == "waiting" and len(board(store)) == 1
    finally:
        reopened.engine.dispose()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("private-id-12", "different-12"),
        ("job-123", "job-999"),
        ("caller-123", "other-123"),
        ("dependency=ledger", ""),
        ("dependency=ledger", "dependency=cache"),
        ("10:00:02", "10:00:00"),
        ("10:00:02", "10:00:01"),
        ("10:00:02", "10:05:02"),
        ("2026-10-07T10:00:02Z ", ""),
        ("private-id-12", "private-id-12 trace_id=other-abc"),
    ],
)
def test_independent_failures_are_not_linked_by_aliases_or_proximity(stream, old, new):
    store, _, _, append = stream
    append(FULL)
    append(NEXT.replace(old, new))
    assert {item.service for item in board(store)} == {"ledger", "orders"}
    assert all(not item.impacts for item in board(store))


def test_same_error_in_separate_sources_rotation_and_success(stream):
    store, source, path, append = stream
    append(FULL)
    poll(store, source.model_copy(update={"name": "other"}))
    assert len(board(store)) == 2
    path.write_text(NEXT + "\n")
    assert poll(store, source).rotations == 1
    assert len(board(store)) == 3
    append(
        FULL,
        "2026-10-07T10:00:02Z INFO service=ledger trace_id=private-id-12 GET /retry 200",
        NEXT.replace("10:00:02", "10:00:03"),
    )
    assert not any(i.impacts for i in board(store))


def test_quiet_batch_only_saved_for_correct_recovery(stream):
    store, _, _, append = stream
    append(FULL)
    append(
        "2026-10-07T10:00:12Z INFO service=ledger GET /health 200",
        RESTORE.replace("ledger", "other"),
        RESTORE.replace("10:02", "09:59"),
        RESTORE.replace("10-07", "10-09"),
    )
    assert board(store)[0].state == "open"
    prior = len(store.recent())
    append(RESTORE)
    assert len(store.recent()) == prior + 1
    (case,) = board(store)
    assert case.state == "recovering"
    append("2026-10-07T10:10:20Z INFO service=ledger ok")
    assert len(store.recent()) == prior + 1
    append(FULL.replace("10:00", "10:11"))
    (again,) = board(store)
    assert again.id == case.id and again.state == "open" and again.recurrences == 1


def test_matching_http_method_service_and_route(stream):
    store, _, _, append = stream
    append(NEXT)
    success = "2026-10-07T10:00:22Z INFO service=orders POST /orders 201"
    append(
        success.replace("POST", "GET"),
        success.replace("/orders", "/health"),
        success.replace("service=orders", "service=edge"),
    )
    assert board(store)[0].state == "open"
    append(success)
    assert board(store)[0].state == "recovering"


def test_manual_resolve_drops_stale_links_and_allows_recurrence(stream):
    store, _, _, append = stream
    append(FULL)
    old = checkpoint(store, "web")
    (case,) = board(store)
    closed = transition(
        store, case.id, Action(action="resolve", revision=case.revision)
    )
    assert not checkpoint(store, "web").trail
    with pytest.raises(StaleCursor):
        commit_poll(store, old, None)
    append(FULL.replace("private-id-12", "other-id-3"), NEXT)
    assert len(board(store)) == 2
    assert detail(store, closed.id)["incident"]["recurrences"] == 1


def test_failed_report_insert_rolls_back_evidence_and_cursor(stream):
    store, _, _, append = stream
    with (
        patch.object(store, "insert_report", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        append(FULL)
    assert not board(store) and not checkpoint(store, "web") and not store.recent()
    append(NEXT)
    assert board(store)[0].impacts == 1


def test_history_delete_rebuilds_activity_and_prunes_dependent_links(stream):
    store, _, _, append = stream
    first = append(FULL)
    middle = append(NEXT)
    append(
        "2026-10-07T10:00:03Z ERROR service=edge trace_id=private-id-12 upstream=orders GET /pay 500"
    )
    (case,) = board(store)
    assert case.impacts == 2
    with pytest.raises(StaleSelection):
        store.delete_selected([first.last_report, "missing"])
    assert board(store)[0].impacts == 2
    assert store.delete(middle.last_report)
    retained = detail(store, case.id)
    assert len(retained["activity"]) == 1 and retained["incident"]["impacts"] == 0
    assert not checkpoint(store, "web").trail
    assert store.delete(first.last_report)
    assert not board(store) and detail(store, case.id) is None


def test_bounded_trail_and_unclassified_errors(stream):
    store, _, _, append = stream
    append(
        *(
            f"10:00:01 ERROR service=jobs trace_id=trace-{i} rejected"
            for i in range(280)
        )
    )
    assert len(checkpoint(store, "web").trail) == 256
    (case,) = board(store)
    assert case.failures == 280 and case.impacts == 0 and case.batches == 1


def test_no_tracking_or_replay_for_manual_logs(stream):
    with TestClient(create_app()) as client:
        assert client.post("/api/reports", json={"logs": DEMO}).status_code == 201
        assert client.get("/api/incidents").json() == {"items": [], "demo": None}
        assert 'id="advance"' not in client.get("/incidents").text
        assert client.post("/api/demo/advance?step=1").status_code == 404
        assert client.get("/api/incidents/unknown").status_code == 404
        assert (
            client.post(
                "/api/incidents/unknown/status",
                json={"revision": "old", "action": "resolve"},
            ).status_code
            == 404
        )


def test_late_dated_failure_cannot_reopen_recovery_or_bridge_into_another_request(
    stream,
):
    store, _, _, append = stream
    append(FULL)
    append(RESTORE)
    append(FULL.replace("10:00:01", "10:01:20"))
    (item,) = board(store)
    assert item.state == "recovering" and item.recurrences == 0
    assert detail(store, item.id)["activity"][-1].late
    assert not checkpoint(store, "web").trail
    append(NEXT.replace("10:00:02", "10:02:40"))
    assert len(board(store)) == 2


@pytest.mark.parametrize("split", [False, True])
def test_parallel_branches_conflicts_and_span_links_across_polls(stream, split):
    store, _, _, append = stream
    if split:
        for line in BRANCHED.splitlines():
            append(line)
            store.engine.dispose()
    else:
        append(*BRANCHED.splitlines())
    cases = {case.service: case for case in board(store)}
    assert set(cases) == {"ledger", "exports", "inventory", "pricing", "cart"}
    ledger = cases["ledger"]
    assert (ledger.failures, ledger.impacts) == (2, 5)
    rows = detail(store, ledger.id)["activity"]
    assert [(r.service, r.basis, r.seconds) for r in rows if r.kind == "impact"] == [
        ("orders", "dependency", 0.013),
        ("receipts", "dependency", 0.03),
        ("edge", "both", 0.038),
        ("orders", "both", 0.02),
        ("edge", "parent_span", 0.031),
    ]
    for i, j in [(0, 1), (0, 2), (1, 3), (4, 5), (5, 6)]:
        assert (rows[j].previous_report, rows[j].previous_line) == (
            rows[i].report,
            rows[i].line,
        )
        assert rows[j].confidence == "moderate"
    assert "caller-two" not in str(rows) + checkpoint(store, "web").model_dump_json()
    if split:
        assert store.delete(rows[1].report)
        remaining = detail(store, ledger.id)
        assert remaining["incident"]["impacts"] == 3
        assert [r.service for r in remaining["activity"]] == [
            "ledger",
            "receipts",
            "ledger",
            "orders",
            "edge",
        ]


@pytest.mark.parametrize(
    ("retry", "expected"),
    [
        ("request_id=job-123 retry succeeded", 0),
        ("request_id=job-999 retry succeeded", 1),
        ("request_id=job-123 not recovered", 1),
    ],
)
def test_clear_success_only_for_matching_request(stream, retry, expected):
    store, _, _, append = stream
    append(FULL)
    append(
        "2026-10-07T10:00:01.500Z INFO service=ledger trace_id=private-id-12 " + retry
    )
    append(NEXT)
    assert sum(case.impacts for case in board(store)) == expected


def test_request_fallback_without_trace_never_uses_parent_span(stream):
    store, _, _, append = stream
    append(
        "10:00:00 ERROR service=data request_id=foo span_id=sub parent_span_id=top disk full"
    )
    append("10:00:01 ERROR service=job request_id=foo span_id=top task failed")
    append("10:00:02 ERROR service=edge request_id=foo dependency=data GET /a 503")
    cases = {case.service: case for case in board(store)}
    assert set(cases) == {"data", "job"}
    latest = detail(store, cases["data"].id)["activity"][-1]
    assert (latest.basis, latest.confidence, latest.seconds) == (
        "dependency",
        "limited",
        2,
    )


def test_legacy_bridge_needs_a_named_service_and_old_activity_remains_readable(stream):
    store, _, _, append = stream
    append(FULL)
    state = checkpoint(store, "web").model_dump()
    del state["trail"][0]["span"]
    cursor = Cursor.model_validate(state)
    assert cursor.trail[0].span == ""
    old = Change.model_validate(dict(kind="impact", time="10:00:02", service="edge"))
    assert old.basis is old.confidence is old.seconds is None
