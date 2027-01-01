"""Local report snapshots. Only parsed events and validated results reach SQLite."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import (
    JSON,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
)
from sqlalchemy.engine import URL

from . import ROOT as ROOT
from .providers import Report

metadata = MetaData()
reports = Table(
    "reports",
    metadata,
    Column("id", String, primary_key=True),
    Column("created", String, nullable=False),
    Column("title", String, nullable=False),
    Column("snapshot", JSON, nullable=False),
)


source_state = Table(
    "source_state",
    metadata,
    Column("name", String, primary_key=True),
    Column("version", Integer, nullable=False),
    Column("state", JSON, nullable=False),
)


def database_path():
    return Path(os.getenv("LOGALISER_DB", "data/logaliser.db"))


def database(path=None):
    path = Path(path) if path is not None else database_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return create_engine(URL.create("sqlite", database=str(path)))


class StaleSelection(Exception):
    """Roll back the entire operation when any of the requested IDs no longer exists."""


class Store:
    def __init__(self, path=None):
        self.engine = database(path)
        config = Config()
        config.set_main_option("script_location", str(ROOT / "migrations"))
        with self.engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")

    def save(self, report: Report) -> str:
        with self.engine.begin() as conn:
            return self.insert_report(conn, report)

    @staticmethod
    def insert_report(conn, report: Report, key=None) -> str:
        key = key or uuid4().hex
        category = next(
            (
                r.finding.category
                for r in report.results
                if r.finding and r.finding.category != "unknown"
            ),
            "Unclassified",
        )
        count = sum(not e.excluded for e in report.analysis.events)
        title = f"{category.title()} · {count} {'event' if count == 1 else 'events'}"
        if report.origin:
            title = f"{report.origin.name} · {title}"
        conn.execute(
            reports.insert().values(
                id=key,
                created=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                title=title,
                snapshot=report.model_dump(),
            )
        )
        return key

    def recent(self, offset: int = 0, limit: int | None = 20):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    select(reports.c.id, reports.c.created, reports.c.title)
                    .order_by(reports.c.created.desc(), reports.c.id)
                    .offset(offset)
                    .limit(limit)
                )
                .mappings()
                .all()
            )

    def read(self, key: str):
        with self.engine.connect() as conn:
            row = (
                conn.execute(select(reports).where(reports.c.id == key))
                .mappings()
                .first()
            )
            if row:
                return Report.model_validate(row["snapshot"])

    def delete(self, key: str) -> bool:
        try:
            self.delete_selected([key])
        except StaleSelection:
            return False
        return True

    def delete_selected(self, ids: list[str]):
        from .monitor import remove_evidence

        with self.engine.begin() as conn:
            for i in range(0, len(ids), 400):
                batch = ids[i : i + 400]
                result = conn.execute(reports.delete().where(reports.c.id.in_(batch)))
                if result.rowcount != len(batch):
                    raise StaleSelection
                remove_evidence(conn, batch)

    def rename(self, key: str, title: str) -> bool:
        with self.engine.begin() as conn:
            return bool(
                conn.execute(
                    reports.update().where(reports.c.id == key).values(title=title)
                ).rowcount
            )
