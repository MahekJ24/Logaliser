"""An independent test oracle. Read the actual HTTP API, never the collector database."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class Exercise:
    title: str
    description: str
    mode: str
    code: int
    outcome: str
    rule: str = ""
    state: str = ""
    failures: int = 0
    repeats: int = 0


POOL = "pool"
PATHS = {
    POOL: ["pg-client", "checkout", "edge"],
    "timeout": ["redis-client", "checkout", "edge"],
    "database": ["pg-client", "checkout", "edge"],
    "exception": ["checkout", "edge"],
}

PLAN = (
    Exercise(
        "Healthy checkout",
        "Read a price from Redis and write an order to PostgreSQL.",
        "ok",
        201,
        "created",
    ),
    Exercise(
        "Invalid quantity",
        "Reject an invalid order. A client error should leave the incident list empty.",
        "invalid",
        422,
        "invalid_quantity",
    ),
    Exercise(
        "Pool exhausted",
        "Hold the only client connection and time out a second checkout.",
        "pool",
        503,
        "pool_timeout",
        POOL,
        "open",
        1,
    ),
    Exercise(
        "Pool recovery",
        "Confirm that a real write succeeds after the connection is released.",
        "ok",
        201,
        "created",
        POOL,
        "recovering",
        1,
    ),
    Exercise(
        "Pool relapse",
        "Repeat the contention on a new trace. The existing incident should reopen.",
        "pool",
        503,
        "pool_timeout",
        POOL,
        "open",
        2,
        1,
    ),
    Exercise(
        "Second recovery",
        "Verify a successful insert and preserve the earlier recurrence.",
        "ok",
        201,
        "created",
        POOL,
        "recovering",
        2,
        1,
    ),
    Exercise(
        "Redis deadline",
        "Wait up to 80 ms on an empty Redis queue. Expect a client read timeout.",
        "redis",
        504,
        "redis_timeout",
        "timeout",
        "open",
        1,
    ),
    Exercise(
        "SQL deadline",
        "PostgreSQL should cancel a slow query with SQLSTATE 57014. The same HTTP 504 has a different cause.",
        "query",
        504,
        "sqlstate_57014",
        "database",
        "open",
        1,
    ),
    Exercise(
        "Cart exception",
        "Process a cart without a SKU and catch the resulting KeyError in checkout.",
        "exception",
        500,
        "missing_sku",
        "exception",
        "open",
        1,
    ),
    Exercise(
        "Healthy retry",
        "Place a valid order. One successful request should leave unrelated incidents unchanged.",
        "ok",
        201,
        "created",
    ),
)


def expected(step):
    if not step.rule:
        return "No incident change"
    label = step.rule + " · " + step.state
    return label + (" · 1 recurrence" if step.repeats else "")


class LabError(Exception):
    """A fixed diagnostic that can be shown to the operator."""


def source(web):
    rows = web("/api/sources")
    if len(rows) != 1 or rows[0]["name"] != "checkout-lab":
        raise LabError(
            "Expected the dedicated checkout-lab collector. Check the Compose project."
        )
    row = rows[0]
    if row["status"] == "blocked" or row["overdue"] is not False:
        raise LabError("The collector is blocked or overdue. Check the collector logs.")
    return row


def wait_for_edge(web, before, timeout):
    # A poll can land between the two producers. Wait for Nginx and keep all slices.
    deadline = time.monotonic() + timeout
    seen = set()
    while True:
        cursor = source(web)
        latest = cursor["last_report"]
        if cursor["offset"] > before["offset"] and latest and latest not in seen:
            seen.add(latest)
            last = web("/api/reports/" + latest)
            if last["analysis"]["events"][-1]["service"] == "edge":
                count = cursor["batches"] - before["batches"]
                reports = {latest: last}
                if count > 1:
                    # History has second precision. Order by source byte range instead.
                    for row in web("/api/history"):
                        if row["id"] == latest:
                            continue
                        report = web("/api/reports/" + row["id"])
                        origin = report.get("origin")
                        if (
                            origin
                            and origin["name"] == "checkout-lab"
                            and origin["start_byte"] >= before["offset"]
                        ):
                            reports[row["id"]] = report
                pos = before["offset"]
                ordered = {}
                for key, report in sorted(
                    reports.items(), key=lambda x: x[1]["origin"]["start_byte"]
                ):
                    origin = report["origin"]
                    if (
                        origin["name"] != "checkout-lab"
                        or origin["rotated"]
                        or origin["start_byte"] != pos
                    ):
                        raise LabError(
                            "Unexpected change in the checkout log. Start a clean lab."
                        )
                    pos = origin["end_byte"]
                    ordered[key] = report
                if pos != cursor["offset"] or len(ordered) != count:
                    raise LabError(
                        "The report history no longer covers the entire request."
                    )
                return ordered, cursor
        if time.monotonic() >= deadline:
            raise LabError(
                "Timed out waiting for the Nginx access record. Inspect Sources and the container logs."
            )
        time.sleep(0.4)


def board(web):
    return {i["id"]: i for i in web("/api/incidents")["items"]}


def evaluate(step, code, outcome, reports, prior, after, web):
    checks = {"response": (code, outcome) == (step.code, step.outcome)}
    events = [
        (key, event)
        for key, report in reports.items()
        for event in report["analysis"]["events"]
    ]
    edge = events[-1][1]
    checks["access log"] = (
        edge["service"] == "edge"
        and edge.get("http") == {"method": "POST", "path": "/checkout", "status": code}
        and sum(event["service"] == "edge" for _, event in events) == 1
    )
    expected_services = PATHS.get(step.rule, ["checkout", "edge"])
    checks["event sequence"] = [
        e["service"] for _, e in events
    ] == expected_services and all(e["context"]["trace"] for _, e in events)
    checks["clean offline input"] = all(
        not report["analysis"]["quality"]["issue_count"]
        and not report["allow_hosted"]
        and not report["allow_fallback"]
        and [r["route"] for r in report["results"]] == ["mock"]
        for report in reports.values()
    )
    ranked = [
        r["rule"]
        for report in reports.values()
        for r in report["analysis"]["assessment"]["ranked"]
    ]
    checks["offline rule"] = (ranked[0] if ranked else "") == (
        step.rule if step.code >= 500 else ""
    )
    changed = [item for key, item in after.items() if prior.get(key) != item]
    checks["incident count"] = prior.keys() <= after.keys() and len(changed) == int(
        bool(step.rule)
    )
    actual = "No incident change"
    incident_id = None
    if changed:
        actual = ", ".join(
            i["rule"]
            + " · "
            + i["state"]
            + (
                " · " + str(i["recurrences"]) + " recurrence"
                if i["recurrences"]
                else ""
            )
            for i in changed
        )
    if step.rule and len(changed) == 1:
        item = changed[0]
        incident_id = item["id"]
        path = PATHS[step.rule]
        checks["service and state"] = (
            item["rule"],
            item["state"],
            item["services"],
        ) == (step.rule, step.state, path)
        checks["counters"] = (
            item["failures"],
            item["impacts"],
            item["recurrences"],
        ) == (step.failures, step.failures * (len(path) - 1), step.repeats)
        old = next((i for i in prior.values() if i["rule"] == step.rule), None)
        checks["identity"] = not old or old["id"] == incident_id
        rows = [
            a
            for a in web("/api/incidents/" + incident_id)["activity"]
            if a["report"] in reports
        ]
        expected_kinds = (
            ["recovery"]
            if step.state == "recovering"
            else ["failure"] + ["impact"] * (len(path) - 1)
        )
        if step.state != "recovering":
            expected = {
                "pool": ["dependency", "dependency"],
                "redis": ["parent_span", "dependency"],
                "query": ["both", "dependency"],
                "exception": ["dependency"],
            }[step.mode]
            checks["relationship evidence"] = [
                r.get("basis") for r in rows[1:]
            ] == expected and all(
                r.get("confidence") == "moderate" and (r.get("seconds") or 0) > 0
                for r in rows[1:]
            )
        checks["evidence links"] = (
            [r["kind"] for r in rows] == expected_kinds
            and [r["service"] for r in rows] == path[: len(expected_kinds)]
            and all(
                (r["report"], r["line"], r["service"])
                == (key, event["id"], event["service"])
                for r, (key, event) in zip(rows, events, strict=False)
            )
            and all(
                (b["previous_report"], b["previous_line"]) == (a["report"], a["line"])
                for a, b in zip(rows, rows[1:], strict=False)
            )
        )
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "code": code,
        "outcome": outcome,
        "actual": actual,
        "rule": ranked[0] if ranked else None,
        "reports": list(reports),
        "incident": incident_id,
        "events": len(events),
        "services": [event["service"] for _, event in events],
    }


def exercise(step, web, send, offset, timeout=28):
    before = source(web)
    if before["offset"] != offset:
        raise LabError(
            "This log already contains another run. Reset the lab before continuing."
        )
    prior = board(web)
    started = time.monotonic()
    code, outcome = send(step.mode)
    request_ms = round((time.monotonic() - started) * 1000)
    reports, cursor = wait_for_edge(web, before, timeout)
    result = evaluate(step, code, outcome, reports, prior, board(web), web)
    result.update(
        recorded_at=datetime.now(UTC).isoformat(timespec="seconds"),
        request_ms=request_ms,
        elapsed_s=round(time.monotonic() - started, 1),
    )
    return result, cursor["offset"]
