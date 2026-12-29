"""Optional read-only file/SFTP pull worker. Run separately from the local UI."""

import argparse
import hashlib
import os
import sqlite3
import stat
import time
import tomllib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analysis import MAX_BYTES, MAX_LINES, analyze
from .dbcheck import read_only
from .findings import baseline
from .providers import Origin, Report, Result
from .quality import InputError
from .sources import Cursor, SourceSummary, StaleCursor, checkpoint, commit_poll
from .storage import ROOT, Store, database_path


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}$")
    kind: Literal["file", "sftp"]
    path: str = Field(min_length=1, max_length=1024)
    start_at: Literal["beginning", "end"] = "end"
    save: Literal["issues", "all"] = "issues"
    host: str = ""
    port: int = Field(default=22, ge=1, le=65535)
    username: str = ""
    key_file: str = ""
    known_hosts: str = ""

    @model_validator(mode="after")
    def validate_location(self):
        if not Path(self.path).is_absolute():
            raise ValueError("Expected absolute path")
        if self.kind == "sftp":
            if not (
                self.host
                and self.username
                and Path(self.key_file).is_absolute()
                and Path(self.known_hosts).is_absolute()
            ):
                raise ValueError(
                    "SFTP requires host, user, private key and pinned hosts"
                )
        elif self.host or self.username or self.key_file or self.known_hosts:
            raise ValueError("Local files do not take SSH settings")
        return self

    @property
    def identity(self):
        # A changed path or account must never inherit another stream's position.
        data = (self.kind, self.host, self.port, self.username, self.path)
        return hashlib.sha256(repr(data).encode()).hexdigest()


class Settings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    interval_seconds: int = Field(default=60, ge=10, le=86400)
    sources: list[Source] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def unique(self):
        if len({s.name for s in self.sources}) != len(self.sources):
            raise ValueError("Choose unique source names")
        return self


class SourceError(Exception):
    """Static diagnostic safe to expose in a local status page."""


@contextmanager
def open_source(source: Source) -> Iterator[tuple[BinaryIO, int]]:
    if source.kind == "file":
        if not Path(source.path).is_file():
            raise SourceError(
                "Local file unavailable. Check the path and read permissions."
            )
        with open(source.path, "rb") as stream:
            yield stream, os.fstat(stream.fileno()).st_size
        return
    try:
        import paramiko
    except ImportError:
        raise SourceError("Install the optional sftp extra for this source.") from None
    with paramiko.SSHClient() as client:
        client.load_host_keys(source.known_hosts)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        try:
            client.connect(
                source.host,
                port=source.port,
                username=source.username,
                key_filename=source.key_file,
                allow_agent=False,
                look_for_keys=False,
                timeout=10,
                banner_timeout=10,
                auth_timeout=10,
                channel_timeout=10,
            )
            with client.open_sftp() as sftp:
                sftp.get_channel().settimeout(15)
                with sftp.open(source.path, "rb") as stream:
                    info = stream.stat()
                    if (
                        info.st_size is None
                        or info.st_mode is None
                        or not stat.S_ISREG(info.st_mode)
                    ):
                        raise SourceError(
                            "Expected a regular file with a reported size."
                        )
                    yield stream, info.st_size
        except paramiko.SSHException:
            raise SourceError(
                "SSH verification or connection failed. Check the pinned host, account and key."
            ) from None


def anchor(stream, offset):
    size = min(128, offset)
    stream.seek(offset - size)
    data = stream.read(size)
    if len(data) != size:
        raise SourceError("File changed during the read. Retrying next poll.")
    return hashlib.sha256(data).hexdigest()


def read_batch(stream, size, cursor, source):
    """Read complete LF-delimited records only. Commit partial lines on a later poll."""
    if not cursor.initialized:
        cursor.initialized = True
        if source.start_at == "end":
            cursor.offset = size
            cursor.anchor = anchor(stream, size)
            if size:
                stream.seek(size - 1)
                cursor.skipping = stream.read(1) != b"\n"
            cursor.status = "waiting"
            cursor.detail = "Following new lines from the initial end of file."
            return None
    rotated = cursor.offset > size or (
        cursor.offset and cursor.anchor != anchor(stream, cursor.offset)
    )
    if rotated:
        cursor.offset = 0
        cursor.skipping = cursor.mask_next = False
        cursor.rotations += 1
        cursor.trail = []
    stream.seek(cursor.offset)
    chunk = stream.read(min(MAX_BYTES, size - cursor.offset))
    last = chunk.rfind(b"\n")
    if last < 0:
        if len(chunk) == MAX_BYTES:
            raise SourceError(
                "No complete line within 256 KiB. Repair the source or rotate the file."
            )
        cursor.status = "waiting"
        cursor.detail = "Waiting for a complete line." if chunk else "Up to date."
        cursor.anchor = anchor(stream, cursor.offset)
        return None
    records = chunk[: last + 1].split(b"\n")[:-1][:MAX_LINES]
    chunk_start = cursor.offset
    if cursor.skipping:
        cursor.offset += len(records.pop(0)) + 1
        cursor.skipping = False
    start = cursor.offset
    data = b"".join(record + b"\n" for record in records)
    cursor.offset += len(data)
    cursor.anchor = anchor(stream, cursor.offset)
    count = min(128, cursor.offset - chunk_start)
    stream.seek(cursor.offset - count)
    consumed = cursor.offset - chunk_start
    if stream.read(count) != chunk[consumed - count : consumed]:
        raise SourceError("File changed during the read. Retrying next poll.")
    logs = data.decode("utf-8")
    if not logs.strip():
        cursor.status = "waiting"
        cursor.detail = "Skipped blank or incomplete initial records."
        return None
    analysis = analyze(
        logs, mask_first=cursor.mask_next, source_key=bytes.fromhex(cursor.join_key)
    )
    cursor.mask_next = analysis._mask_next
    cursor.batches += 1
    cursor.events += analysis.assessment.scanned
    cursor.status = "analyzed"
    cursor.detail = f"{analysis.assessment.scanned} events scanned. {analysis.quality.issue_count} input issues."
    # No provider configuration or client is loaded by this worker.
    return Report(
        analysis=analysis,
        results=[
            Result(route="mock", model="Offline rules", finding=baseline(analysis))
        ],
        allow_hosted=False,
        allow_fallback=False,
        origin=Origin(
            name=source.name,
            start_byte=start,
            end_byte=cursor.offset,
            rotated=bool(rotated),
        ),
    )


def poll(store: Store, source: Source, *, interval_seconds: int | None = None):
    current = checkpoint(store, source.name)
    if current is None:
        current = Cursor(name=source.name, kind=source.kind, identity=source.identity)
    current.interval_seconds = interval_seconds
    if source.identity != current.identity:
        current.status = "blocked"
        current.detail = "Source location changed. Use a new source name or restore its original location."
        return commit_poll(store, current, None)
    cursor = current.model_copy()
    try:
        with open_source(source) as (stream, size):
            report = read_batch(stream, size, cursor, source)
    except (OSError, EOFError, ValueError, SourceError) as err:
        current.status = "blocked"
        if isinstance(err, (InputError, SourceError)):
            current.detail = str(err)
        elif isinstance(err, UnicodeError):
            current.detail = "Cannot decode UTF-8. Repair or rotate the file."
        else:
            current.detail = (
                "Source unavailable. Check the connection, file and read permissions."
            )
        return commit_poll(store, current, None)
    return commit_poll(store, cursor, report, issues_only=source.save == "issues")


def healthy(config: Settings) -> bool:
    """Inspect stored heartbeats only. Never open a log file or contact a server."""
    try:
        with closing(read_only(database_path())) as db:
            for source in config.sources:
                row = db.execute(
                    "SELECT state FROM source_state WHERE name=?", (source.name,)
                ).fetchone()
                if not row:
                    return False
                cursor = Cursor.model_validate_json(row[0])
                status = SourceSummary.model_validate(cursor.model_dump())
                if (
                    cursor.identity != source.identity
                    or status.interval_seconds != config.interval_seconds
                    or status.overdue is not False
                    or status.status not in ("waiting", "analyzed")
                ):
                    return False
    except (OSError, sqlite3.Error, ValueError):
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--check",
        action="store_true",
        help="Check continuous collector heartbeats without polling.",
    )
    modes.add_argument(
        "--once", action="store_true", help="Poll each configured source once and exit."
    )
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    try:
        config = Settings.model_validate(
            tomllib.loads(args.config.read_text(encoding="utf8"))
        )
    except (OSError, ValueError):
        parser.error(
            "Cannot load sources. Check the TOML, distinct names, absolute paths and connection settings."
        )
    if args.check:
        if healthy(config):
            print("All configured sources have recent successful checks.")
            return 0
        print(
            "A collector check is overdue, blocked, missing or incompatible. Review Sources."
        )
        return 1
    store = Store()
    try:
        while True:
            failed = False
            for source in config.sources:
                try:
                    state = poll(
                        store,
                        source,
                        interval_seconds=None if args.once else config.interval_seconds,
                    )
                    print(state.name, state.status, state.detail, flush=True)
                    failed |= state.status == "blocked"
                except StaleCursor:
                    print(source.name, "Another poll committed first.", flush=True)
                except Exception:
                    # Avoid leaking paths, source text or SSH diagnostics to shared logs.
                    print(
                        source.name,
                        "Poll failed. Check the worker and database.",
                        flush=True,
                    )
                    failed = True
            if args.once:
                return int(failed)
            time.sleep(config.interval_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
