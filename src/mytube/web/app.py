"""FastAPI application factory."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from mytube import __version__, db
from mytube.config import Settings

log = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"


def create_app(settings: Settings) -> FastAPI:
    engine = db.make_engine(settings.database.path)
    templates = Jinja2Templates(directory=TEMPLATES_DIR)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        db.upgrade_to_head(engine)
        log.info(
            "app started",
            extra={
                "version": __version__,
                "host": settings.server.host,
                "port": settings.server.port,
                "db_path": str(settings.database.path),
            },
        )
        yield
        engine.dispose()
        log.info("app stopped")

    app = FastAPI(title="MyTube", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine

    @app.middleware("http")
    async def log_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        log.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )
        return response

    def status() -> dict[str, object]:
        return {
            "version": __version__,
            "config_file": str(settings.config_file) if settings.config_file else None,
            "db_path": str(settings.database.path),
            "db_ok": db.is_reachable(engine),
            "db_revision": db.current_revision(engine),
            "log_file": str(settings.logging.file_path),
        }

    @app.get("/health")
    def health() -> dict[str, object]:
        return status()

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html", {"status": status()})

    return app
