"""Private checkout service. Each exercise is bounded to a single request."""

import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from secrets import token_hex
from typing import Literal

import redis
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from psycopg.errors import QueryCanceled
from psycopg_pool import ConnectionPool, PoolTimeout


@asynccontextmanager
async def lifespan(app):
    with (
        ConnectionPool(
            "host=postgres user=shop dbname=shop connect_timeout=3",
            kwargs={"autocommit": True},
            min_size=1,
            max_size=1,
            timeout=0.18,
        ) as pool,
        redis.Redis(host="redis", socket_timeout=1, socket_connect_timeout=1) as cache,
    ):
        pool.wait(timeout=15)
        with pool.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS orders (id serial PRIMARY KEY, price int NOT NULL)"
            )
        cache.set("price", 42)
        app.state.pool = pool
        app.state.cache = cache
        app.state.contended = False
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def event(trace, service, level, message, **extra):
    record = dict(
        timestamp=datetime.now(UTC).isoformat(timespec="microseconds"),
        trace_id=trace,
        service=service,
        level=level,
        message=message,
        **extra,
    )
    # One append per record. Nginx writes to the same file from another container.
    with open("/events/checkout.log", "ab", buffering=0) as output:
        output.write((json.dumps(record) + "\n").encode())


@app.post("/checkout")
def checkout(
    x_request_id: str = Header(),
    x_exercise: Literal[
        "ok", "invalid", "pool", "redis", "query", "exception"
    ] = Header(),
):
    trace = x_request_id
    pool = app.state.pool

    def failure(dependency, message, status, cause):
        if dependency:
            child = {}
            caller = {"dependency": dependency}
            # Instrument two logical spans inside checkout. The Redis case
            # deliberately omits the service name from the caller's record.
            if x_exercise in ("redis", "query"):
                caller["span_id"] = token_hex(8)
                child = {"span_id": token_hex(8), "parent_span_id": caller["span_id"]}
                if x_exercise == "redis":
                    del caller["dependency"]
            event(trace, dependency, "ERROR", message, **child)
            event(trace, "checkout", "ERROR", "Order creation failed", **caller)
        else:
            event(trace, "checkout", "ERROR", message)
        # The lab models a brief error-handling delay. All timestamps are real.
        time.sleep(0.025)
        return JSONResponse({"outcome": cause}, status_code=status)

    if x_exercise == "invalid":
        event(trace, "checkout", "INFO", "Order rejected due to invalid quantity")
        return JSONResponse({"outcome": "invalid_quantity"}, status_code=422)
    if x_exercise == "pool":
        with pool.connection() as held:
            held.execute("SELECT 1")
            try:
                with pool.connection(timeout=0.12):
                    raise RuntimeError("Expected a one-slot pool")
            except PoolTimeout:
                app.state.contended = True
                return failure(
                    "pg-client",
                    "PostgreSQL connection pool exhausted, pool usage=1/1",
                    503,
                    "pool_timeout",
                )
    if x_exercise == "redis":
        # Wait on an empty lab queue. The server wait is also bounded.
        with redis.Redis(
            host="redis",
            socket_timeout=0.08,
            socket_connect_timeout=1,
            retry_on_timeout=False,
        ) as short:
            try:
                short.blpop("empty-lab-queue", timeout=0.4)
            except redis.exceptions.TimeoutError:
                return failure(
                    "redis-client",
                    "Redis read timed out after 80ms",
                    504,
                    "redis_timeout",
                )
            raise RuntimeError("Expected a cache read timeout")
    if x_exercise == "query":
        try:
            with pool.connection() as db, db.transaction():
                db.execute("SET LOCAL statement_timeout = '60ms'")
                db.execute("SELECT pg_sleep(0.25)")
        except QueryCanceled as exc:
            return failure(
                "pg-client",
                f"PostgreSQL query timed out SQLSTATE {exc.sqlstate}",
                504,
                "sqlstate_" + exc.sqlstate,
            )
        raise RuntimeError("Expected PostgreSQL to cancel the query")

    cart = {} if x_exercise == "exception" else {"sku": "price"}
    try:
        key = cart["sku"]
    except KeyError:
        return failure(
            None, "KeyError: missing sku in shopping cart", 500, "missing_sku"
        )
    price = int(app.state.cache.get(key))
    with pool.connection() as db:
        order = db.execute(
            "INSERT INTO orders(price) VALUES (%s) RETURNING id", (price,)
        ).fetchone()[0]
    if app.state.contended:
        event(trace, "pg-client", "INFO", "PostgreSQL connection pool recovered")
        app.state.contended = False
    event(trace, "checkout", "INFO", "Order creation succeeded")
    return JSONResponse({"outcome": "created", "order": order}, status_code=201)


@app.get("/health")
def health():
    # Probes never borrow the only database slot or produce traffic evidence.
    return {"status": "ok"}
