"""Persist an offline report and its checkpoint together without saving connection details."""

from datetime import UTC, datetime
from secrets import token_hex
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from .monitor import Bridge, track
from .providers import Report
from .storage import Store, reports, source_state


class SourceStatus(BaseModel):
    name: str
    kind: Literal["file", "sftp"]
    checked: str = ""
    status: str = "waiting"
    detail: str = ""
    offset: int = 0
    batches: int = 0
    events: int = 0
    rotations: int = 0
    last_report: str | None = None


class Cursor(SourceStatus):
    identity: str
    join_key: str = Field(default_factory=lambda: token_hex(32))
    trail: list[Bridge] = []
    anchor: str = ""
    initialized: bool = False
    skipping: bool = False
    mask_next: bool = False
    version: int = 0


def summaries(store: Store) -> list[SourceStatus]:
    with store.engine.connect() as conn:
        rows = conn.execute(select(source_state.c.state).order_by(source_state.c.name))
        result = [SourceStatus.model_validate(row.state) for row in rows]
        ids = [row.last_report for row in result if row.last_report]
        present = set(conn.scalars(select(reports.c.id).where(reports.c.id.in_(ids))))
        for row in result:
            if row.last_report not in present:
                row.last_report = None
        return result


def checkpoint(store: Store, name: str) -> Cursor | None:
    with store.engine.connect() as conn:
        row = conn.scalar(
            select(source_state.c.state).where(source_state.c.name == name)
        )
        return Cursor.model_validate(row) if row else None


class StaleCursor(Exception):
    """Another collector has committed this poll. Drop the duplicate batch."""


def commit_poll(
    store: Store, cursor: Cursor, report: Report | None, *, issues_only=False
) -> SourceStatus:
    state = cursor.model_copy()
    state.checked = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    state.version += 1
    with store.engine.begin() as conn:
        values = {"state": state.model_dump(), "version": state.version}
        if cursor.version:
            stmt = (
                source_state.update()
                .where(
                    source_state.c.name == state.name,
                    source_state.c.version == cursor.version,
                )
                .values(**values)
            )
        else:
            stmt = (
                insert(source_state)
                .values(name=state.name, **values)
                .on_conflict_do_nothing()
            )
        if conn.execute(stmt).rowcount != 1:
            raise StaleCursor
        if report:
            report_id = uuid4().hex
            changed = track(conn, state, report, report_id)
            data = report.analysis
            if (
                issues_only
                and not changed
                and data.insights.state == "quiet"
                and not data.quality.issue_count
            ):
                state.detail += " Quiet batch omitted from history."
            else:
                state.last_report = store.insert_report(conn, report, report_id)
            conn.execute(
                source_state.update()
                .where(source_state.c.name == state.name)
                .values(state=state.model_dump())
            )
    return SourceStatus.model_validate(state.model_dump())
