"""Local control panel, separate from the normal Logaliser process."""

from pathlib import Path
from threading import Lock

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .checks import PLAN, LabError, exercise, expected
from .report import render

ROOT = Path(__file__).parent


class Session:
    def __init__(self):
        self.results = []
        self.offset = 0
        self.lock = Lock()
        self.error = ""

    def summary(self):
        return {
            "plan": [
                dict(
                    title=s.title,
                    description=s.description,
                    expected=expected(s),
                    code=s.code,
                    outcome=s.outcome,
                )
                for s in PLAN
            ],
            "results": self.results.copy(),
            "running": self.lock.locked(),
            "error": self.error,
        }

    def run(self, number):
        if not self.lock.acquire(blocking=False):
            raise HTTPException(409, "Another request is in progress.")
        try:
            if (
                self.error
                or number != len(self.results) + 1
                or not 1 <= number <= len(PLAN)
            ):
                raise HTTPException(409, "Refresh the lab before continuing.")
            with httpx.Client(timeout=6, trust_env=False) as client:

                def web(path):
                    response = client.get(
                        "http://workbench:8000" + path, headers={"Host": "localhost"}
                    )
                    response.raise_for_status()
                    return response.json()

                def send(mode):
                    response = client.post(
                        "http://edge:8080/checkout", headers={"X-Exercise": mode}
                    )
                    return response.status_code, response.json()["outcome"]

                result, self.offset = exercise(PLAN[number - 1], web, send, self.offset)
                self.results.append(result)
        except LabError as err:
            self.error = str(err)
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            self.error = "A service failed or returned an unexpected response. Inspect the lab logs before resetting."
        finally:
            self.lock.release()
        return self.summary()


def create_app():
    app = FastAPI(openapi_url=None)
    session = Session()
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @app.middleware("http")
    async def local(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            }
        )
        return response

    @app.get("/api/lab")
    def status():
        return session.summary()

    @app.get("/results.html")
    def report():
        return HTMLResponse(
            render(session.summary()),
            headers={
                "Content-Disposition": 'attachment; filename="Logaliser-Lab-Results.html"'
            },
        )

    @app.post("/api/next")
    def advance(request: Request, x_lab_step: int = Header()):
        origin = request.headers.get("origin")
        if (
            origin and origin != str(request.base_url).rstrip("/")
        ) or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "Use the local lab console.")
        return session.run(x_lab_step)

    @app.get("/")
    def home():
        return FileResponse(ROOT / "index.html")

    @app.get("/{name}")
    def asset(name: str):
        if name not in {"lab.css", "lab.js"}:
            raise HTTPException(404)
        return FileResponse(ROOT / name)

    return app


app = create_app()
