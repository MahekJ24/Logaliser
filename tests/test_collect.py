import sys
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.collect import Settings, Source, main, poll
from app.main import create_app
from app.sources import StaleCursor, checkpoint, commit_poll, summaries
from app.storage import Store


@pytest.fixture
def reader(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGALISER_DB", str(tmp_path / "db"))
    store = Store()
    path = tmp_path / "private-path"
    source = Source(name="ledger", kind="file", path=str(path), start_at="beginning")
    yield store, source, path
    store.engine.dispose()


def append(path, line):
    with path.open("ab") as file:
        file.write(line.encode())


def test_incremental_reader_restart_and_snapshot(reader, monkeypatch):
    store, source, path = reader
    monkeypatch.setenv("GATEWAY_API_KEY", "ignored")
    path.write_bytes(b"INFO ok\r\nERROR con")
    with (
        patch("httpx.AsyncClient.send", side_effect=AssertionError),
        patch("app.providers.infer", side_effect=AssertionError),
    ):
        first = poll(store, source)
        assert first.offset == 9 and not first.last_report and first.batches == 1
        assert poll(store, source).status == "waiting"
        append(path, "nection refused\n")
        store.engine.dispose()
        restored = Store()
        status = poll(restored, source)
        assert status.offset == path.stat().st_size and status.events == 2
        saved = restored.read(status.last_report)
        assert saved.origin.start_byte == 9 and saved.origin.name == "ledger"
        assert saved.analysis.events[0].message == "connection refused"
        assert (
            saved.results[0].route == "mock"
            and not saved.allow_hosted
            and not saved.allow_fallback
        )
        assert (
            poll(restored, source).status == "waiting" and len(restored.recent()) == 1
        )
        restored.engine.dispose()
    with TestClient(create_app()) as client:
        r = client.get("/api/sources")
        assert (
            "private-path" not in r.text
            and "anchor" not in r.text
            and "identity" not in r.text
        )
        assert r.json()[0]["last_report"] == status.last_report
        assert "Source ledger" in client.get("/reports/" + status.last_report).text
        assert client.delete("/api/reports/" + status.last_report).status_code == 204
        assert client.get("/api/sources").json()[0]["last_report"] is None
        assert poll(store, source).status == "waiting" and not store.recent()


def test_tail_mode_starts_after_fragment_and_rotation(reader):
    store, source, path = reader
    source = source.model_copy(update={"start_at": "end", "save": "all"})
    path.write_text("ERROR old\nERROR in progress")
    assert poll(store, source).events == 0
    append(path, " continued\nINFO current\n")
    result = poll(store, source)
    assert (
        result.events == 1
        and "continued" not in store.read(result.last_report).model_dump_json()
    )
    path.write_text("ERROR disk full\n")
    small = poll(store, source)
    assert small.rotations == 1 and store.read(small.last_report).origin.rotated
    path.write_text("WARN service=db database response timed out\n")
    large = poll(store, source)
    assert large.rotations == 2 and large.events == 3
    assert store.read(large.last_report).origin.start_byte == 0


def test_marker_across_poll_boundary_and_blank_lines(reader):
    store, source, path = reader
    path.write_text("ERROR password:\n")
    poll(store, source)
    append(path, "\n")
    poll(store, source)
    append(path, "ERROR secretmarker-313 disk full\nERROR DNS lookup failed\n")
    status = poll(store, source)
    report = store.read(status.last_report)
    assert report.analysis.events[0].message == "[redacted]"
    assert report.results[0].finding.category == "network"
    assert b"secretmarker" not in (path.parent / "db").read_bytes()


@pytest.mark.parametrize(
    "data",
    [
        b"{broken\n",
        b"ERROR invalid \xff\n",
        b"INFO " + b"a" * 4100 + b"\n",
        b"INFO " + b"x" * 262144,
        b"\x00\n",
    ],
)
def test_bad_batch_preserves_checkpoint_and_retries(reader, data):
    store, source, path = reader
    path.write_bytes(data)
    assert poll(store, source).status == "blocked"
    assert checkpoint(store, source.name).offset == 0
    assert not store.recent()
    path.write_text("ERROR disk full\n")
    assert poll(store, source).batches == 1


def test_source_change_and_concurrent_polls(reader):
    store, source, path = reader
    assert poll(store, source).status == "blocked"
    path.write_text("ERROR disk full\n")
    cursor = checkpoint(store, source.name)
    result = poll(store, source)
    report = store.read(result.last_report)
    with pytest.raises(StaleCursor):
        commit_poll(store, cursor, report)
    assert len(store.recent()) == 1
    other = source.model_copy(update={"path": str(path.parent / "other")})
    assert poll(store, other).status == "blocked"
    assert checkpoint(store, source.name).offset == result.offset


def test_database_failure_does_not_consume_data(reader):
    store, source, path = reader
    path.write_text("ERROR disk full\n")
    with (
        patch.object(store, "insert_report", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        poll(store, source)
    assert not summaries(store)
    assert poll(store, source).events == 1


def test_2001_lines_split_at_record_boundary(reader):
    store, source, path = reader
    path.write_text("INFO ready\n" * 2000 + "ERROR disk full\n")
    assert poll(store, source).events == 2000
    status = poll(store, source)
    assert status.events == 2001 and status.batches == 2
    assert (
        len(store.recent()) == 1
        and store.read(status.last_report).analysis.assessment.scanned == 1
    )


def test_cli_runs_sources_independently_and_reports_errors(reader, monkeypatch, capsys):
    store, source, path = reader
    config = path.parent / "poll.toml"
    path.write_text("ERROR disk full\n")
    config.write_text(
        f'[[sources]]\nname="missing"\nkind="file"\npath="/missing-secret/log"\n'
        f'[[sources]]\nname="good"\nkind="file"\npath="{path}"\nstart_at="beginning"\n'
    )
    monkeypatch.setattr(sys, "argv", ["collect", "--config", str(config), "--once"])
    assert main() == 1
    output = capsys.readouterr().out
    assert "missing-secret" not in output and "good analyzed" in output
    assert len(store.recent()) == 1
    config.write_text("[[sources]]\npassword='leak-marker'\n")
    with pytest.raises(SystemExit):
        main()
    assert "leak-marker" not in capsys.readouterr().err


def test_no_connection_parameters_from_browser_or_duplicate_configs(reader):
    _, source, _ = reader
    with pytest.raises(ValueError):
        Settings(sources=[source, source])
    with pytest.raises(ValueError):
        Source(name="bad", kind="file", path="relative")
    with pytest.raises(ValueError):
        Source(name="bad", kind="sftp", path="/file")
    with pytest.raises(ValueError):
        Source(name="bad", kind="file", path="/file", host="test")
    with TestClient(create_app()) as client:
        assert client.post("/api/sources", json=source.model_dump()).status_code == 405
        assert client.get("/api/sources").json() == []


def test_interruption_before_commit_keeps_prior_position(reader):
    store, source, path = reader
    path.write_text("INFO ready\n")
    first = poll(store, source)
    append(path, "ERROR disk full\n")
    with patch(
        "app.collect.anchor",
        side_effect=[checkpoint(store, source.name).anchor, OSError("connection lost")],
    ):
        blocked = poll(store, source)
    assert blocked.status == "blocked" and blocked.offset == first.offset
    assert not store.recent()
    assert poll(store, source).events == 2 and len(store.recent()) == 1
