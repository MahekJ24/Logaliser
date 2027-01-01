import json
import sqlite3
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, monitor
from .analysis import MAX_BYTES, analyze
from .dbcheck import SCHEMA, check_schema
from .findings import sample
from .knowledge import KB
from .providers import Adapter, Investigation, Report, configured, investigate
from .quality import INVALID_TEXT, InputError, invalid_constant, unique_fields
from .sources import SourceSummary
from .sources import summaries as source_summaries
from .storage import ROOT, StaleSelection, Store
from .tracing import flow_message

TEMPLATES = Jinja2Templates(directory=ROOT / "app/templates")
TEMPLATES.env.filters["flow_message"] = flow_message
DEMO = (ROOT / "examples/checkout.txt").read_text()
BRANCHED = (ROOT / "examples/branched-checkout.txt").read_text()
LINKED = (ROOT / "examples/linked-checkout.txt").read_text()
RECURRING = (ROOT / "examples/recurring-storage.txt").read_text()
LABELS = {
    "mock": "Offline rules",
    "gateway": "LLM Gateway",
    "ollama": "Ollama",
    "gemini": "Gemini",
    "openai": "OpenAI",
}


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    ids: list[Annotated[str, Field(pattern="^[a-f0-9]{32}$")]] = Field(min_length=1)

    @field_validator("ids")
    @classmethod
    def unique(cls, ids):
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate IDs")
        return ids


class Rename(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    title: str = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def valid_title(cls, title):
        if not title.strip() or INVALID_TEXT.search(title) or not title.isprintable():
            raise ValueError("Invalid title")
        return title.strip()


def contract(model):
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }


def create_app(*, demo: bool = False) -> FastAPI:
    if demo:
        options = {"mock": Adapter("Offline rules")}
    else:
        load_dotenv(ROOT / ".env")
        options = configured()

    @asynccontextmanager
    async def lifespan(app):
        with ExitStack() as stack:
            if demo:
                from .replay import Replay

                folder = Path(
                    stack.enter_context(TemporaryDirectory(prefix="logaliser-demo-"))
                )
                app.state.store = Store(folder / "demo.db")
                app.state.replay = Replay(folder)
            else:
                app.state.store = Store()
            stack.callback(app.state.store.engine.dispose)
            if demo:
                app.state.replay.advance(app.state.store, 0)
            yield

    app = FastAPI(
        title="Logaliser",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )
    app.mount("/static", StaticFiles(directory=ROOT / "app/static"), name="static")

    @app.middleware("http")
    async def local(request: Request, call_next):
        if request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            if (
                origin and origin != str(request.base_url).rstrip("/")
            ) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "Cross-origin request denied"}, 403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
            }
        )
        return response

    def report(key: str) -> Report:
        saved = app.state.store.read(key)
        if saved is None:
            raise HTTPException(404, "Report not found")
        return saved

    @app.get("/health")
    def health():
        app.state.store.recent()
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        try:
            with app.state.store.engine.connect() as conn:
                check_schema(conn.connection.driver_connection)
        except (sqlite3.Error, SQLAlchemyError):
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {
            "status": "ready",
            "version": __version__,
            "engine_version": KB.version,
            "schema": SCHEMA,
            "mode": "demo" if demo else "standalone",
        }

    @app.get("/", response_class=HTMLResponse)
    @app.get("/reports/{key}", response_class=HTMLResponse)
    async def page(request: Request, key: str = ""):
        current = (
            report(key) if key else await investigate(Investigation(logs=DEMO), options)
        )
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "report": current,
                "kb": KB,
                "by_id": {event.id: event for event in current.analysis.events},
                "assessment": current.analysis.assessment,
                "a": current.analysis,
                "key": key,
                "demo_mode": demo,
                "demo": DEMO,
                "linked": LINKED,
                "branched": BRANCHED,
                "recurring": RECURRING,
                "options": options,
                "labels": LABELS,
                "default": "gateway" if "gateway" in options else "mock",
            },
        )

    @app.get("/incidents", response_class=HTMLResponse)
    def incidents_page(request: Request):
        return TEMPLATES.TemplateResponse(
            request, "incidents.html", {"demo_mode": demo}
        )

    @app.get("/api/incidents")
    def incidents():
        return {
            "items": monitor.board(app.state.store),
            "demo": app.state.replay.summary() if demo else None,
        }

    @app.get("/api/incidents/{key}")
    def incident_detail(key: str):
        item = monitor.detail(app.state.store, key)
        if not item:
            raise HTTPException(404, "Incident not found")
        return item

    if demo:

        @app.post("/api/demo/advance")
        def advance(step: int = Query(ge=1)):
            if not app.state.replay.advance(app.state.store, step):
                raise HTTPException(
                    409, "Demo advanced in another tab. Refresh before continuing."
                )
            return app.state.replay.summary()

    @app.get("/api/sources")
    def sources() -> list[SourceSummary]:
        return source_summaries(app.state.store)

    @app.get("/api/reports")
    def history(offset: int = Query(default=0, ge=0)):
        return [dict(row) for row in app.state.store.recent(offset)]

    @app.get("/api/reports/{key}")
    def read(key: str) -> Report:
        return report(key)

    @app.delete("/api/reports/{key}", status_code=204)
    def delete(key: str):
        if not app.state.store.delete(key):
            raise HTTPException(404, "Report not found")
        return Response(status_code=204)

    @app.exception_handler(InputError)
    async def input_problem(request: Request, exc: InputError):
        return JSONResponse(
            {
                "detail": str(exc),
                "code": exc.code,
                "quality": exc.quality.model_dump() if exc.quality else None,
            },
            status_code=422,
        )

    async def submission(request: Request, model=Investigation):
        if (
            request.headers.get("content-type", "").split(";")[0].strip()
            != "application/json"
        ):
            raise HTTPException(415, "Send application/json")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 2 * MAX_BYTES + 1024:
                raise HTTPException(413, "Reduce the request to 525,312 bytes or less.")
            raw.extend(chunk)
        try:
            data = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=unique_fields,
                parse_constant=invalid_constant,
            )
            return model.model_validate(data)
        except (ValueError, RecursionError):
            raise HTTPException(
                422,
                "Check logs, route selection and hosted consent."
                if model is Investigation
                else "Check the incident action and revision."
                if model is monitor.Action
                else "Check the report IDs or title.",
            ) from None

    @app.post("/api/incidents/{key}/status", openapi_extra=contract(monitor.Action))
    async def incident_status(key: str, request: Request):
        change = await submission(request, monitor.Action)
        try:
            item = monitor.transition(app.state.store, key, change)
        except monitor.Conflict:
            raise HTTPException(
                409, "This incident changed. Review the latest evidence."
            ) from None
        if not item:
            raise HTTPException(404, "Incident not found")
        return item

    @app.get("/api/history")
    def summaries():
        return [dict(row) for row in app.state.store.recent(limit=None)]

    @app.patch("/api/reports/{key}", openapi_extra=contract(Rename))
    async def rename(key: str, request: Request):
        change = await submission(request, Rename)
        if not app.state.store.rename(key, change.title):
            raise HTTPException(404, "Report not found")
        return {"id": key, "title": change.title}

    @app.post("/api/history/delete", status_code=204, openapi_extra=contract(Selection))
    async def delete_selected(request: Request):
        change = await submission(request, Selection)
        try:
            app.state.store.delete_selected(change.ids)
        except StaleSelection:
            raise HTTPException(
                409, "History changed. Nothing was deleted. Review the updated list."
            ) from None
        return Response(status_code=204)

    @app.post("/api/preview", openapi_extra=contract(Investigation))
    async def preview(request: Request, details: bool = False):
        job = await submission(request)
        analysis = analyze(
            job.logs,
            extended_evidence=job.extended_evidence,
            strict_input=job.strict_input,
        )
        if details:
            return {"quality": analysis.quality, "sample": sample(analysis)}
        return sample(analysis)

    @app.post("/api/reports", status_code=201, openapi_extra=contract(Investigation))
    async def create(request: Request):
        job = await submission(request)
        try:
            investigation = await investigate(job, options)
        except InputError:
            raise
        except ValueError:
            raise HTTPException(
                422, "Check log limits, private key blocks and provider configuration."
            ) from None
        key = app.state.store.save(investigation)
        return {"id": key, "url": f"/reports/{key}", "report": investigation}

    return app
