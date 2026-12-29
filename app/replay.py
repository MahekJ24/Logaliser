"""A presenter-controlled, temporary log source. No external accounts or services."""

from pathlib import Path
from threading import Lock

from sqlalchemy import delete

from .collect import Source, poll
from .monitor import remove_evidence
from .storage import reports, source_state

STAGES = [
    (
        "Storage fills up",
        "Follow the first failed database write on the ledger service.",
        "Trace checkout",
        """2026-10-07T10:00:00Z INFO service=ledger disk=71% threshold=90%
2026-10-07T10:00:05Z WARN service=ledger disk=96% threshold=90%
2026-10-07T10:00:08Z WARN service=ledger disk=100% threshold=90%
2026-10-07T10:00:09Z ERROR service=ledger trace_id=order-892 span_id=db-write parent_span_id=orders-api PostgreSQL could not extend file, no space left on device
""",
    ),
    (
        "Checkout fails",
        "The same request reached orders and edge. The mailer failure belongs to a different request.",
        "Send recovery",
        """2026-10-07T10:00:10Z ERROR service=mailer trace_id=notification-912 DNS lookup failed
2026-10-07T10:00:11Z ERROR service=orders trace_id=order-892 span_id=orders-api parent_span_id=edge-api dependency=ledger database write failed
2026-10-07T10:00:12Z ERROR service=edge trace_id=order-892 span_id=edge-api upstream=orders POST /checkout 503 in 3200ms
2026-10-07T10:00:13Z INFO service=edge trace_id=health-992 GET /health 200 in 4ms
""",
    ),
    (
        "Space is restored",
        "The ledger reports recovery. Check the evidence before confirming resolution.",
        "Repeat failure",
        """2026-10-07T10:02:00Z INFO service=ledger removed expired archives 12 GiB
2026-10-07T10:02:03Z INFO service=ledger disk=62% threshold=90%
2026-10-07T10:02:06Z INFO service=ledger disk space restored
2026-10-07T10:02:08Z INFO service=edge POST /checkout 201 in 104ms
""",
    ),
    (
        "The failure returns",
        "The storage incident reopens under its original ID. The earlier recovery stays on the timeline.",
        "Replay from start",
        """2026-10-07T10:03:00Z WARN service=ledger disk=94% threshold=90%
2026-10-07T10:03:06Z WARN service=ledger disk=100% threshold=90%
2026-10-07T10:03:10Z ERROR service=ledger trace_id=order-894 PostgreSQL could not extend file, no space left on device
2026-10-07T10:03:12Z ERROR service=orders trace_id=order-894 dependency=ledger database write failed
2026-10-07T10:03:13Z ERROR service=edge trace_id=order-894 upstream=orders POST /checkout 503 in 3130ms
""",
    ),
]


class Replay:
    def __init__(self, folder: Path):
        self.path = folder / "checkout.log"
        self.source = Source(
            name="shop-production",
            path=str(self.path),
            kind="file",
            start_at="beginning",
        )
        self.lock = Lock()
        self.step = 0
        self.ids = []

    def advance(self, store, expected):
        with self.lock:
            if expected != self.step:
                return False
            if self.step == len(STAGES):
                # This object is only created with a new private demo database.
                with store.engine.begin() as conn:
                    remove_evidence(conn, self.ids)
                    conn.execute(
                        delete(source_state).where(
                            source_state.c.name == self.source.name
                        )
                    )
                    conn.execute(delete(reports).where(reports.c.id.in_(self.ids)))
                self.step = 0
                self.ids.clear()
            self.path.write_text(
                "".join(stage[3] for stage in STAGES[: self.step + 1]), encoding="utf8"
            )
            state = poll(store, self.source)
            if state.status != "analyzed" or not state.last_report:
                raise RuntimeError("Demo batch did not produce a report")
            self.ids.append(state.last_report)
            self.step += 1
            return True

    def summary(self):
        title, description, button, _ = STAGES[self.step - 1]
        return dict(
            step=self.step,
            total=len(STAGES),
            title=title,
            description=description,
            button=button,
        )
