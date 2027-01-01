"""Verify and copy a local Logaliser database without overwriting any file."""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from dotenv import load_dotenv

from . import ROOT
from .dbcheck import SCHEMA, check_schema, read_only
from .storage import database_path


def verify(path: Path):
    with closing(read_only(path)) as db:
        db.execute("BEGIN")
        check_schema(db)
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("Failed integrity check")
        reports = db.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        incidents = db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
        sources = db.execute("SELECT COUNT(*) FROM source_state").fetchone()[0]
        return f"Schema {SCHEMA} · Reports {reports} · Incidents {incidents} · Sources {sources}"


def require_unused(path: Path):
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(path) + suffix):
            raise FileExistsError


def snapshot(source: Path, destination: Path):
    """Use the SQLite online backup API so committed WAL pages are included."""
    require_unused(destination)
    with closing(read_only(source)) as original:
        check_schema(original)
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent, prefix=".logaliser-") as tmp:
            candidate = Path(tmp) / "snapshot.db"
            candidate.touch(mode=0o600)
            deadline = monotonic() + 60

            def progress(status, remaining, total):
                if status != sqlite3.SQLITE_DONE and monotonic() > deadline:
                    raise TimeoutError

            with closing(sqlite3.connect(candidate)) as output:
                original.backup(output, pages=256, progress=progress)
                # A portable snapshot must not depend on a separate WAL file.
                output.execute("PRAGMA journal_mode=DELETE").fetchone()
            summary = verify(candidate)
            require_unused(destination)
            # Publish atomically on the same filesystem and fail if another writer won.
            os.link(candidate, destination)
            return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("backup", help="Snapshot the configured database")
    backup.add_argument("destination", type=Path)
    check = commands.add_parser("verify", help="Check schema and SQLite integrity")
    check.add_argument("source", type=Path)
    restore = commands.add_parser("restore", help="Recover into a new file")
    restore.add_argument("source", type=Path)
    restore.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "verify":
            result = verify(args.source)
        elif args.action == "restore":
            verify(args.source)
            result = snapshot(args.source, args.destination)
        else:
            load_dotenv(ROOT / ".env")
            result = snapshot(database_path(), args.destination)
    except FileExistsError:
        print(
            "Choose a new destination. A file or SQLite sidecar already exists.",
            file=sys.stderr,
        )
        return 1
    except FileNotFoundError:
        print(
            "Source database not found. Check the path and working directory.",
            file=sys.stderr,
        )
        return 1
    except (OSError, sqlite3.Error):
        print(
            f"Could not {args.action}. Check schema {SCHEMA}, integrity, disk space, permissions and filesystem support.",
            file=sys.stderr,
        )
        return 1
    print(f"{args.action.capitalize()} successful. {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
