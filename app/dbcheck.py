"""Small read-only checks shared by startup probes and the snapshot CLI."""

import sqlite3
from pathlib import Path

SCHEMA = "003"

# Only compile these statements on readiness checks. Never read log contents.
PROBES = (
    "SELECT id, created, title, snapshot FROM reports LIMIT 0",
    "SELECT name, version, state FROM source_state LIMIT 0",
    "SELECT id, source, state FROM incidents LIMIT 0",
    "SELECT seq, incident, report, data FROM incident_activity LIMIT 0",
)


def check_schema(db: sqlite3.Connection):
    versions = db.execute("SELECT version_num FROM alembic_version").fetchall()
    if versions != [(SCHEMA,)]:
        raise sqlite3.DatabaseError("Incompatible database revision")
    for query in PROBES:
        db.execute(query).close()


def read_only(path: Path):
    if not path.is_file():
        raise FileNotFoundError
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
