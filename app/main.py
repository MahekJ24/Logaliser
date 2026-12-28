from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .analysis import MAX_BYTES, analyze
from .findings import sample
from .knowledge import KB
from .providers import Investigation, Report, configured, investigate
from .storage import ROOT, Store

TEMPLATES = Jinja2Templates(directory=ROOT / "app/templates")
DEMO = (ROOT / "examples/checkout.txt").read_text()
RECURRING = (ROOT / "examples/recurring-storage.txt").read_text()
LABELS = {
    "mock": "Offline rules",
    "gateway": "LLM Gateway",
    "ollama": "Ollama",
    "gemini": "Gemini",
    "openai": "OpenAI",
}


def create_app() -> FastAPI:
    load_dotenv(ROOT / ".env")
    options = configured()

    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Store()
        try:
            yield
        finally:
            app.state.store.engine.dispose()

    app = FastAPI(
        title="Logaliser",
        version="0.1.0",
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
                "demo": DEMO,
                "recurring": RECURRING,
                "recent": app.state.store.recent(),
                "options": options,
                "labels": LABELS,
                "default": "gateway" if "gateway" in options else "mock",
            },
        )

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

    async def submission(request: Request) -> Investigation:
        if (
            request.headers.get("content-type", "").split(";")[0].strip()
            != "application/json"
        ):
            raise HTTPException(415, "Send application/json")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 2 * MAX_BYTES + 1024:
                raise HTTPException(413, "Reduce the log sample")
            raw.extend(chunk)
        try:
            return Investigation.model_validate_json(raw)
        except ValueError:
            raise HTTPException(
                422, "Check logs, route selection and hosted consent."
            ) from None

    contract = {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": Investigation.model_json_schema()}
            },
        }
    }

    @app.post("/api/preview", openapi_extra=contract)
    async def preview(request: Request):
        job = await submission(request)
        try:
            return sample(analyze(job.logs, extended_evidence=job.extended_evidence))
        except ValueError:
            raise HTTPException(
                422, "Check line count, size and private key blocks."
            ) from None

    @app.post("/api/reports", status_code=201, openapi_extra=contract)
    async def create(request: Request):
        job = await submission(request)
        try:
            investigation = await investigate(job, options)
        except ValueError:
            raise HTTPException(
                422, "Check log limits, private key blocks and provider configuration."
            ) from None
        key = app.state.store.save(investigation)
        return {"id": key, "url": f"/reports/{key}", "report": investigation}

    return app
