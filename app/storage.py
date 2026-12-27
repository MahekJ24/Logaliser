"""Local report snapshots. Only parsed events and validated results reach SQLite."""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import JSON, Column, MetaData, String, Table, create_engine, select
from sqlalchemy.engine import URL

from .providers import Report

ROOT = Path(__file__).resolve().parents[1]
metadata = MetaData()
reports = Table(
    "reports",
    metadata,
    Column("id", String, primary_key=True),
    Column("created", String, nullable=False),
    Column("title", String, nullable=False),
    Column("snapshot", JSON, nullable=False),
)


def database():
    path = Path(os.getenv("LOGALISER_DB", "data/logaliser.db"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return create_engine(URL.create("sqlite", database=str(path)))


class Store:
    def __init__(self):
        self.engine = database()
        config = Config()
        config.set_main_option("script_location", str(ROOT / "migrations"))
        with self.engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")

    def save(self, report: Report) -> str:
        key = uuid4().hex
        category = next(
            (
                r.finding.category
                for r in report.results
                if r.finding and r.finding.category != "unknown"
            ),
            "Unclassified",
        )
        with self.engine.begin() as conn:
            conn.execute(
                reports.insert().values(
                    id=key,
                    created=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                    title=f"{category.title()} · {len(report.analysis.events)} events",
                    snapshot=report.model_dump(),
                )
            )
        return key

    def recent(self, offset: int = 0):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    select(reports.c.id, reports.c.created, reports.c.title)
                    .order_by(reports.c.created.desc(), reports.c.id)
                    .offset(offset)
                    .limit(20)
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
        with self.engine.begin() as conn:
            return bool(
                conn.execute(reports.delete().where(reports.c.id == key)).rowcount
            )
