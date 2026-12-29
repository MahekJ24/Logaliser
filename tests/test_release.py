"""Release checks use temporary databases and exercise real SQLite snapshots."""

import os
import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app import __version__, maintenance
from app.__main__ import main as launch
from app.collect import Settings, Source, healthy, poll
from app.collect import main as collect
from app.demo import create_demo
from app.knowledge import KB
from app.main import create_app
from app.monitor import Action, board, detail, transition
from app.sources import SourceSummary, checkpoint, summaries
from app.storage import Store, source_state

FAILURE = "2026-01-02T13:01:00Z ERROR service=ledger trace_id=trial-1 no space left on device\n"


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "local ? #" / "actual.db"
    monkeypatch.setenv("LOGALISER_DB", str(path))
    monkeypatch.setattr("app.main.load_dotenv", lambda *_: None)
    monkeypatch.setattr("app.maintenance.load_dotenv", lambda *_: None)
    return path


@pytest.fixture
def instance(db_path, tmp_path):
    path = tmp_path / "input.log"
    path.write_text(FAILURE)
    source = Source(kind="file", name="orders", path=str(path), start_at="beginning")
    store = Store()
    yield store, source
    store.engine.dispose()


def test_launch_and_version(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["app", "--version"])
    with pytest.raises(SystemExit) as e:
        launch()
    assert e.value.code == 0 and __version__ in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["app", "--port", "8088"])
    with patch("app.__main__.uvicorn.run") as run:
        launch()
        params = run.call_args.kwargs
        assert params["host"] == "127.0.0.1" and params["port"] == 8088
        assert not params["access_log"] and not params["proxy_headers"]
    monkeypatch.setattr(sys, "argv", ["app", "--port", "0"])
    with pytest.raises(SystemExit) as e:
        launch()
    assert e.value.code == 2


def test_readiness_is_safe_and_detects_partial_schema(db_path):
    with TestClient(create_app()) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/openapi.json").json()["info"]["version"] == __version__
        assert client.get("/ready").json() == {
            "status": "ready",
            "version": __version__,
            "mode": "standalone",
            "engine_version": KB.version,
            "schema": "003",
        }
        assert client.get("/api/history").json() == []
        with client.app.state.store.engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE incident_activity")
        result = client.get("/ready")
        assert result.status_code == 503 and result.json() == {"status": "unavailable"}
    with TestClient(create_demo()) as client:
        assert client.get("/ready").json()["mode"] == "demo"


def test_round_trip_with_committed_wal_and_checkpoint(
    instance, db_path, tmp_path, capsys
):
    store, source = instance
    backup = tmp_path / "snapshots" / "one.db"
    restored = tmp_path / "recovered.db"
    with closing(sqlite3.connect(db_path)) as keep_open:
        assert keep_open.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        result = poll(store, source)
        (item,) = board(store)
        transition(store, item.id, Action(action="investigate", revision=item.revision))
        assert os.path.getsize(str(db_path) + "-wal") > 0
        assert maintenance.main(["backup", str(backup)]) == 0
        if os.name == "posix":
            assert backup.stat().st_mode & 0o077 == 0
        assert maintenance.main(["verify", str(backup)]) == 0
        original = detail(store, item.id)
        cursor = checkpoint(store, source.name)
        assert store.delete(result.last_report)
        assert maintenance.main(["restore", str(backup), str(restored)]) == 0
        assert "Reports 1" in capsys.readouterr().out
    other = Store(restored)
    try:
        assert detail(other, item.id) == original
        assert checkpoint(other, source.name) == cursor
        assert other.read(result.last_report).origin.name == source.name
        assert poll(other, source).status == "waiting"
        assert len(other.recent()) == 1 and not store.recent()
    finally:
        other.engine.dispose()


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_backup_refuses_existing_files_and_sidecars(instance, tmp_path, suffix):
    dest = tmp_path / "out.db"
    conflict = tmp_path / ("out.db" + suffix)
    conflict.write_bytes(b"untouched")
    assert maintenance.main(["backup", str(dest)]) == 1
    assert conflict.read_bytes() == b"untouched"
    if suffix:
        assert not dest.exists()


def test_refuse_unrelated_corrupt_missing_or_old_database(db_path, tmp_path, capsys):
    dest = tmp_path / "destination.db"
    assert maintenance.main(["backup", str(dest)]) == 1
    assert not db_path.exists()
    corrupt = tmp_path / "private-name.db"
    corrupt.write_bytes(b"not SQLite")
    assert maintenance.main(["restore", str(corrupt), str(dest)]) == 1
    assert not dest.exists()
    old = tmp_path / "old.db"
    with closing(sqlite3.connect(old)) as conn:
        conn.executescript(
            "CREATE TABLE alembic_version(version_num TEXT); INSERT INTO alembic_version VALUES('002');"
        )
    original = old.read_bytes()
    assert maintenance.main(["verify", str(old)]) == 1
    assert old.read_bytes() == original
    assert "private-name" not in capsys.readouterr().err


def test_failure_to_publish_never_replaces_existing_database(
    instance, db_path, tmp_path
):
    dest = tmp_path / "restore.db"
    with patch("app.maintenance.os.link", side_effect=OSError):
        assert maintenance.main(["restore", str(db_path), str(dest)]) == 1
    assert not dest.exists() and not list(tmp_path.glob(".logaliser-*"))
    assert maintenance.main(["restore", str(db_path), str(db_path)]) == 1
    assert maintenance.main(["verify", str(db_path)]) == 0


def test_worker_health_does_not_touch_the_log(instance, tmp_path, monkeypatch):
    store, source = instance
    cfg = Settings(sources=[source], interval_seconds=10)
    config = tmp_path / "source.toml"
    config.write_text(
        f'interval_seconds=10\n[[sources]]\nname="orders"\nkind="file"\npath="{source.path}"\nstart_at="beginning"\n'
    )
    monkeypatch.setattr(sys, "argv", ["worker", "--config", str(config), "--check"])
    assert collect() == 1
    assert not checkpoint(store, source.name)
    poll(store, source)
    assert not healthy(cfg) and summaries(store)[0].overdue is None
    poll(store, source, interval_seconds=10)
    before = checkpoint(store, source.name)
    with patch("app.collect.open_source", side_effect=AssertionError):
        assert collect() == 0
        assert not healthy(cfg.model_copy(update={"interval_seconds": 60}))
    assert checkpoint(store, source.name) == before
    assert not summaries(store)[0].overdue
    before.checked = "2020-04-05 12:00:00"
    with store.engine.begin() as conn:
        conn.execute(update(source_state).values(state=before.model_dump()))
    assert collect() == 1
    with TestClient(create_app()) as client:
        response = client.get("/api/sources")
        assert response.json()[0]["overdue"] is True
        assert source.path not in response.text and before.join_key not in response.text
        assert client.get("/ready").is_success
    assert SourceSummary(
        name="old", kind="file", interval_seconds=10, checked="broken"
    ).overdue
    assert poll(store, source, interval_seconds=10).status == "waiting"
    assert healthy(cfg)
    with patch("app.collect.open_source", side_effect=OSError):
        assert poll(store, source, interval_seconds=10).status == "blocked"
    assert not healthy(cfg)


def test_unstarted_worker_health_never_initializes_sqlite(db_path):
    cfg = Settings(sources=[Source(name="orders", kind="file", path="/no-log")])
    assert not healthy(cfg) and not db_path.exists()
