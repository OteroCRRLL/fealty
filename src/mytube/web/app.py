"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from mytube import __version__, db
from mytube.clock import Clock, utcnow
from mytube.config import Settings
from mytube.google_auth import (
    Credentials,
    GoogleOAuth,
    NotConnectedError,
    OAuthError,
    TokenStore,
)
from mytube.models import DEFAULT_USER_ID, Subscription
from mytube.quota import QuotaBudgetExceededError, QuotaTracker
from mytube.sync import SyncAlreadyRunningError, SyncService, scheduler_loop
from mytube.youtube import QuotaExhaustedError, YouTubeApiError, YouTubeClient

log = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"

# Short messages shown after an action. Only these keys are accepted from the URL.
NOTICES: dict[str, tuple[str, str]] = {
    "connected": ("ok", "Connected to Google. Your channels are being synced."),
    "login_cancelled": ("warn", "Google login was cancelled."),
    "login_failed": ("bad", "Google login failed. Details are in the log file."),
    "disconnected": ("ok", "Disconnected from Google."),
    "synced": ("ok", "Subscriptions synced."),
    "sync_failed": ("bad", "Sync failed. Details are in the log file."),
    "sync_running": ("warn", "A sync is already running. Try again in a moment."),
    "not_connected": ("warn", "Connect with Google first."),
    "quota": ("bad", "Daily API quota reached. It resets at midnight Pacific Time."),
}


@dataclass
class GoogleServices:
    oauth: GoogleOAuth
    store: TokenStore
    credentials: Credentials
    youtube: YouTubeClient
    sync: SyncService


def _build_google(
    settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    quota: QuotaTracker,
    clock: Clock,
) -> tuple[GoogleServices | None, str | None]:
    """Returns (services, problem). ``problem`` explains why Google is unavailable."""
    if not settings.google.is_configured:
        return None, "missing"
    try:
        store = TokenStore(sessions, settings.google.token_key.get_secret_value(), clock)
    except ValueError:
        log.error("MYTUBE_GOOGLE__TOKEN_KEY is not a valid Fernet key")
        return None, "bad_key"
    oauth = GoogleOAuth(settings.google, settings.oauth_redirect_uri, http)
    credentials = Credentials(oauth, store)
    youtube = YouTubeClient(http, credentials, quota)
    sync = SyncService(sessions, youtube, settings.sync, clock)
    return GoogleServices(oauth, store, credentials, youtube, sync), None


def _localtime(value: datetime | None) -> str:
    if value is None:
        return "never"
    return value.replace(tzinfo=UTC).astimezone().strftime("%Y-%m-%d %H:%M")


def create_app(
    settings: Settings,
    http: httpx.Client | None = None,
    clock: Clock = utcnow,
    start_scheduler: bool = True,
) -> FastAPI:
    engine = db.make_engine(settings.database.path)
    sessions = sessionmaker(engine, expire_on_commit=False)
    own_http = http is None
    http_client = http or httpx.Client(timeout=settings.sync.http_timeout_seconds)
    quota = QuotaTracker(sessions, settings.quota, clock)
    google, google_problem = _build_google(settings, sessions, http_client, quota, clock)

    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    templates.env.filters["localtime"] = _localtime

    def is_connected() -> bool:
        return google is not None and google.store.status().connected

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
                "google": google_problem or "configured",
            },
        )
        task = None
        if google is not None and start_scheduler:
            task = asyncio.create_task(
                scheduler_loop(google.sync, settings.sync.scheduler_tick_seconds, is_connected)
            )
        yield
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if own_http:
            http_client.close()
        engine.dispose()
        log.info("app stopped")

    app = FastAPI(title="MyTube", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.google = google

    @app.middleware("http")
    async def log_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        # Path only: query strings can carry OAuth codes.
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
        conn = google.store.status() if google else None
        return {
            "version": __version__,
            "config_file": str(settings.config_file) if settings.config_file else None,
            "db_path": str(settings.database.path),
            "db_ok": db.is_reachable(engine),
            "db_revision": db.current_revision(engine),
            "log_file": str(settings.logging.file_path),
            "google": google_problem or "configured",
            "google_connected": bool(conn and conn.connected),
            "quota_used_today": quota.used_today(),
            "quota_budget": quota.budget,
        }

    def redirect(notice: str) -> RedirectResponse:
        return RedirectResponse(f"/?notice={notice}", status_code=303)

    @app.get("/health")
    def health() -> dict[str, object]:
        return status()

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, notice: str | None = None) -> HTMLResponse:
        with sessions() as s:
            subs = list(
                s.scalars(
                    select(Subscription).where(
                        Subscription.user_id == DEFAULT_USER_ID, Subscription.active.is_(True)
                    )
                )
            )
        subs.sort(key=lambda sub: sub.channel.title.casefold())
        context = {
            "status": status(),
            "notice": NOTICES.get(notice or ""),
            "google_problem": google_problem,
            "connection": google.store.status() if google else None,
            "last_sync": google.sync.last_run() if google else None,
            "subscriptions": subs,
            "quota_by_endpoint": quota.by_endpoint_today(),
            "quota_day": quota.quota_day().isoformat(),
            "redirect_uri": settings.oauth_redirect_uri,
        }
        return templates.TemplateResponse(request, "index.html", context)

    @app.get("/auth/login")
    def login() -> RedirectResponse:
        if google is None:
            return redirect("not_connected")
        return RedirectResponse(google.oauth.begin_login(), status_code=303)

    @app.get(settings.google.redirect_path)
    def auth_callback(
        background: BackgroundTasks,
        state: str = "",
        code: str = "",
        error: str = "",
    ) -> RedirectResponse:
        if google is None:
            return redirect("not_connected")
        if error:
            log.info("google login not completed", extra={"error": error})
            return redirect("login_cancelled" if error == "access_denied" else "login_failed")
        try:
            token = google.oauth.finish_login(state, code)
        except OAuthError, httpx.HTTPError:
            log.exception("google login failed")
            return redirect("login_failed")
        if not token.refresh_token:
            log.error("google login returned no refresh token")
            return redirect("login_failed")
        google.store.save(token.refresh_token, token.scope)
        google.credentials.set_access_token(token)
        log.info("google connected", extra={"scope": token.scope})
        background.add_task(_sync_quietly, google.sync, "login")
        return redirect("connected")

    @app.post("/auth/disconnect")
    def disconnect() -> RedirectResponse:
        if google is None:
            return redirect("not_connected")
        refresh_token = google.store.load()
        if refresh_token:
            google.oauth.revoke(refresh_token)
        google.store.delete()
        google.credentials.forget()
        log.info("google disconnected")
        return redirect("disconnected")

    @app.post("/sync/subscriptions")
    def sync_subscriptions() -> RedirectResponse:
        if google is None:
            return redirect("not_connected")
        try:
            google.sync.sync_subscriptions(trigger="manual")
        except NotConnectedError:
            return redirect("not_connected")
        except SyncAlreadyRunningError:
            return redirect("sync_running")
        except QuotaBudgetExceededError, QuotaExhaustedError:
            return redirect("quota")
        except YouTubeApiError, httpx.HTTPError, OAuthError:
            return redirect("sync_failed")
        return redirect("synced")

    return app


def _sync_quietly(service: SyncService, trigger: str) -> None:
    with contextlib.suppress(Exception):  # failures are logged and recorded in sync_run
        service.sync_subscriptions(trigger=trigger)
