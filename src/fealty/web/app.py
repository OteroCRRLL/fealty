"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import BackgroundTasks, FastAPI, Form, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import SecretStr
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from fealty import __version__, db, overrides
from fealty.catalog import RssClient, channel_stats
from fealty.clock import Clock, utcnow
from fealty.comments import ORDER_TOP, REASON_DISABLED, CommentService
from fealty.config import ANY_ADDRESS, Settings, load_settings
from fealty.feed import SessionFilters
from fealty.feed_service import (
    FeedNotFoundError,
    FeedResult,
    FeedService,
    InvalidSessionError,
)
from fealty.formatting import (
    format_ago,
    format_count,
    format_duration,
    format_names,
    format_views,
)
from fealty.google_auth import (
    Credentials,
    GoogleOAuth,
    NotConnectedError,
    OAuthError,
    TokenStore,
)
from fealty.guests import GuestService
from fealty.history_import import HistoryFileError, parse_history
from fealty.library import LibraryService, UnknownVideoError
from fealty.models import DEFAULT_USER_ID, Channel, OAuthToken, Subscription, Video
from fealty.quota import QuotaBudgetExceededError, QuotaTracker
from fealty.remote import (
    COOKIE_NAME,
    Lockout,
    RemoteSessions,
    device_label,
    hash_pin,
    is_local,
    pin_problem,
    verify_pin,
)
from fealty.retention import forget_account_data, purge_expired
from fealty.setup import (
    API_LIBRARY_URL,
    AUDIENCE_URL,
    AUTH_OVERVIEW_URL,
    BRANDING_URL,
    CLIENTS_URL,
    CREDENTIALS_URL,
    ENV_API_KEY,
    ENV_CLIENT_ID,
    ENV_CLIENT_SECRET,
    ENV_REMOTE_PIN_HASH,
    ENV_TESTING_TOKEN_DAYS,
    ENV_TOKEN_KEY,
    PROJECT_CREATE_URL,
    KeyCheck,
    api_disabled_in,
    api_key_problem,
    check_api_key,
    client_id_problem,
    client_secret_problem,
    is_valid_token_key,
    new_token_key,
    update_env_file,
)
from fealty.shared_limits import SharedLimits
from fealty.sync import (
    KIND_CATALOG,
    KIND_GUESTS,
    KIND_REFRESH,
    KIND_RSS,
    KIND_SUBSCRIPTIONS,
    SyncAlreadyRunningError,
    SyncService,
    scheduler_loop,
)
from fealty.updates import (
    KIND_INSTALLER,
    UpdateChecker,
    UpdateLauncher,
    exit_soon,
    install_kind,
    launch_installer,
)
from fealty.youtube import (
    REASON_NO_API_KEY,
    QuotaExhaustedError,
    YouTubeApiError,
    YouTubeClient,
)

log = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"

# Short messages shown after an action. Only these keys are accepted from the URL.
# Most recent items shown in the "Watched" and "Hidden" lists of the library page.
LIBRARY_LIST_LIMIT = 200

NOTICES: dict[str, tuple[str, str]] = {
    "connected": ("ok", "Connected to Google. Your channels are being synced."),
    "login_cancelled": ("warn", "Google login was cancelled."),
    "login_failed": ("bad", "Google login failed. Details are in the log file."),
    "disconnected": ("ok", "Disconnected from Google."),
    "synced": ("ok", "Subscriptions synced."),
    "sync_failed": ("bad", "Sync failed. Details are in the log file."),
    "sync_running": ("warn", "A sync is already running. Try again in a moment."),
    "catalog_started": ("ok", "Catalog download started. Reload the page to see progress."),
    "rss_started": ("ok", "Checking for new uploads. Reload the page in a moment."),
    "refresh_started": ("ok", "Refreshing the oldest video details. Reload the page in a moment."),
    "update_checked": ("ok", "Checked for updates."),
    "import_done": ("ok", "History imported."),
    "import_undone": ("ok", "Import undone."),
    "import_failed": ("bad", "Couldn't import that file."),
    "import_too_big": (
        "bad",
        "That file is too big. In Google Takeout, export only YouTube's “history”.",
    ),
    "pin_saved": ("ok", "PIN saved. Any device signed in before has to enter it again."),
    "pin_removed": ("ok", "PIN removed: Fealty can only be opened on this PC now."),
    "devices_signed_out": ("ok", "All other devices are signed out."),
    "update_none": ("warn", "There is no newer release to install."),
    "update_unsupported": ("warn", "This copy can't update itself: see the Version section."),
    "guests_started": ("ok", "Looking for guest channels. Reload the page in a minute."),
    "not_connected": ("warn", "Connect with Google first."),
    "settings_saved": ("ok", "Saved. The next Refresh of the feed uses the new values."),
    "settings_reset": ("ok", "Back to the values of config.toml."),
    "settings_invalid": ("bad", "Some values are not valid. Nothing was saved."),
    "unknown_channel": ("bad", "Unknown channel."),
    "quota": ("bad", "Daily API quota reached. It resets at midnight Pacific Time."),
}

# Messages of the Setup page. Only these keys are accepted from the URL.
SETUP_NOTICES: dict[str, tuple[str, str]] = {
    "google_saved": ("ok", "Saved. Now connect with Google (step 3)."),
    "already_configured": ("warn", "Google is already set up. To change it, edit .env."),
    "paste_not_login": (
        "bad",
        "That address isn't Google's answer: copy the whole address from the browser's bar "
        "after allowing access (it starts with http://127.0.0.1 and contains code=).",
    ),
    "published_saved": ("ok", "Noted: no more 7-day countdown in the sidebar."),
}


# Page tokens and comment ids from the API: letters, digits and a few symbols.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.=-]{0,300}$")


def _token_ok(value: str) -> bool:
    return bool(_TOKEN_RE.match(value))


@dataclass(frozen=True)
class SidebarChannel:
    channel_id: str
    title: str
    thumbnail_url: str | None
    has_new: bool  # uploads in the last [feed] fresh_days
    boosted: bool


@dataclass
class GoogleServices:
    oauth: GoogleOAuth
    store: TokenStore
    credentials: Credentials
    youtube: YouTubeClient
    sync: SyncService


# Import results waiting to be shown (normally one).
MAX_PENDING_DETAILS = 20
# Requests that only read. Anything else changes something and must come from Fealty's own pages.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Sent on every page: no other website may show Fealty inside a frame (to trick clicks on it).
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
}


def is_cross_site(method: str, headers: Mapping[str, str]) -> bool:
    """True for a request another website made the browser send (CSRF).

    Fealty trusts the browser on this computer, so without this any page you visit could post
    a hidden form to 127.0.0.1 (say, to disconnect Google). Browsers label every request with
    where it comes from (``Sec-Fetch-Site``); older ones send ``Origin`` with forms.
    """
    site = headers.get("sec-fetch-site")
    if site in ("cross-site", "same-site"):
        # A link or a redirect from another site (Google's login) may open a page; forms,
        # images and scripts from it may not (images could spend quota: /watch/<id>/stats).
        return not (method in SAFE_METHODS and headers.get("sec-fetch-mode") == "navigate")
    origin = headers.get("origin")
    if method not in SAFE_METHODS and origin is not None:
        return origin == "null" or urlsplit(origin).netloc != headers.get("host", "")
    return False


def _on_shared_quota(settings: Settings) -> bool:
    """Public data counted on Fealty's shared project (no API key of your own to use instead)."""
    return settings.google.uses_shared_project and not settings.google.api_key.get_secret_value()


def _daily_budget(settings: Settings, shared_share: int | None = None) -> int:
    """This PC's daily budget. On the shared project, a share of its 10,000 units: from Fealty's
    website if it was read (``shared_share``), else from config.toml; never above your own."""
    budget = settings.quota.daily_budget
    if _on_shared_quota(settings):
        budget = min(budget, shared_share or settings.quota.shared_daily_budget)
    return budget


def _build_google(
    settings: Settings,
    sessions: sessionmaker[Session],
    http: httpx.Client,
    quota: QuotaTracker,
    clock: Clock,
    guests: GuestService,
    shared_share: int | None = None,
) -> tuple[GoogleServices | None, str | None]:
    """Returns (services, problem). ``problem`` explains why Google is unavailable."""
    # Fealty's shared project: each PC gets a smaller share of the project's daily quota and
    # keeps fewer videos per channel, so the project's 10,000 units go round. With an API key
    # of your own, public data uses your key's project instead: full budget, whole catalogs.
    quota.set_budget(_daily_budget(settings, shared_share))
    sync_settings = settings.sync
    if _on_shared_quota(settings) and not sync_settings.catalog_max_videos:
        sync_settings = sync_settings.model_copy(
            update={"catalog_max_videos": sync_settings.shared_catalog_max_videos}
        )
    if not settings.google.is_configured:
        return None, "missing"
    try:
        store = TokenStore(sessions, settings.google.token_key.get_secret_value(), clock)
    except ValueError:
        log.error("FEALTY_GOOGLE__TOKEN_KEY is not a valid Fernet key")
        return None, "bad_key"
    oauth = GoogleOAuth(settings.google, settings.oauth_redirect_uri, http)
    credentials = Credentials(oauth, store)
    youtube = YouTubeClient(
        http,
        credentials,
        quota,
        settings.google.api_key.get_secret_value(),
        key_for_public_data=settings.google.uses_shared_project,
    )
    sync = SyncService(
        sessions, youtube, RssClient(http), sync_settings, clock, guests, settings.retention
    )
    return GoogleServices(oauth, store, credentials, youtube, sync), None


def ensure_token_key(settings: Settings) -> None:
    """With the shared project nothing is set up by hand: make the key that encrypts the Google
    login the first time (a login saved with another key just can't be read any more)."""
    key = settings.google.token_key.get_secret_value()
    if not settings.google.uses_shared_project or is_valid_token_key(key):
        return
    key = new_token_key()
    update_env_file(settings.env_path, {ENV_TOKEN_KEY: key})
    settings.google.token_key = SecretStr(key)
    log.info("token key created for the shared google project")


def _localtime(value: datetime | None) -> str:
    if value is None:
        return "never"
    return value.replace(tzinfo=UTC).astimezone().strftime("%Y-%m-%d %H:%M")


# Windows doesn't know this type: without it the web manifest would be served as a download.
mimetypes.add_type("application/manifest+json", ".webmanifest")

# The folder Fealty runs from (pyproject.toml, docs/install.ps1, .env): src/fealty/web/app.py.
APP_ROOT = Path(__file__).resolve().parents[3]
UPDATE_LOOP_SECONDS = 3600  # how often the update loop wakes up to see if a check is due


def create_app(
    settings: Settings,
    http: httpx.Client | None = None,
    clock: Clock = utcnow,
    start_scheduler: bool = True,
    app_root: Path = APP_ROOT,
    launch_update: UpdateLauncher = launch_installer,
    exit_app: Callable[[], None] = exit_soon,
) -> FastAPI:
    # config.toml (+ .env) values, before the Settings page's changes: "Reset" goes back here.
    defaults = settings.model_copy(deep=True)
    overrides.apply_saved(settings)
    engine = db.make_engine(settings.database.path)
    sessions = sessionmaker(engine, expire_on_commit=False)
    own_http = http is None
    http_client = http or httpx.Client(timeout=settings.sync.http_timeout_seconds)
    quota = QuotaTracker(sessions, settings.quota, clock)
    guests = GuestService(sessions, settings.guests, clock)
    ensure_token_key(settings)
    shared_limits = SharedLimits(
        http_client,
        settings.quota.shared_limits_url,
        settings.quota.shared_limits_interval_hours,
        clock,
    )
    google, google_problem = _build_google(settings, sessions, http_client, quota, clock, guests)

    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    templates.env.filters["localtime"] = _localtime
    templates.env.filters["duration"] = format_duration
    templates.env.filters["ago"] = lambda value: format_ago(value, clock())
    templates.env.filters["views"] = format_views
    templates.env.filters["names"] = format_names
    templates.env.filters["count"] = format_count

    def sidebar() -> dict[str, object]:
        """Data for the sidebar on every page: channels, quota, sync and Google login."""
        now = clock()
        fresh_cut = now - timedelta(days=settings.feed.fresh_days)
        latest = func.max(Video.published_at)
        with sessions() as s:
            rows = s.execute(
                select(Channel.id, Channel.title, Channel.thumbnail_url, latest)
                .join(Subscription, Subscription.channel_id == Channel.id)
                .outerjoin(
                    Video,
                    (Video.channel_id == Channel.id)
                    & Video.available.is_(True)
                    & (Video.live_content == "none"),
                )
                .where(Subscription.user_id == DEFAULT_USER_ID, Subscription.active.is_(True))
                .group_by(Channel.id)
            ).all()
        boosted = feed.boosted_channels()
        channels = sorted(
            (
                SidebarChannel(cid, title, thumb, bool(last and last >= fresh_cut), cid in boosted)
                for cid, title, thumb, last in rows
            ),
            # Channels with something new first, then alphabetical.
            key=lambda c: (not c.has_new, c.title.lower()),
        )
        conn = google.store.status() if google else None
        renew_days = None
        token_days = settings.google.login_expiry_days
        if conn and conn.connected and conn.connected_since and token_days:
            left = conn.connected_since + timedelta(days=token_days) - now
            renew_days = max(left.total_seconds() / 86400, 0)
        runs = [google.sync.last_run(k) for k in (KIND_RSS, KIND_SUBSCRIPTIONS)] if google else []
        finished = [r.finished_at for r in runs if r and r.finished_at]
        used = quota.used_today()
        return {
            "channels": channels,
            "quota_used": used,
            "quota_budget": quota.budget,
            # Google said the project's quota is used up, or this PC used its budget for today.
            "quota_paused_until": quota.paused_until,
            "quota_full": used >= quota.budget,
            # Only near the limit (or when it's used up), unless always on in Settings.
            "show_quota": settings.quota.always_show
            or used >= quota.budget * settings.quota.sidebar_from_share
            or quota.paused_until is not None,
            "quota_resets_at": quota.next_reset(),
            "on_shared_quota": _on_shared_quota(settings),
            "last_sync": max(finished) if finished else None,
            "google_problem": google_problem,
            "needs_reconnect": bool(conn and conn.needs_reconnect),
            "connected": bool(conn and conn.connected),
            "renew_days": renew_days,
            "home_url": settings.about.home_url,
            "privacy_url": settings.about.privacy_url,
            "new_release": updater.status.latest
            if settings.updates.check and updater.status.available
            else None,
        }

    templates.env.globals["sidebar"] = sidebar
    library = LibraryService(sessions, settings.player, clock)
    feed = FeedService(
        sessions,
        settings.feed,
        clock,
        hidden=library.hidden_ids,
        guests=guests,
        filters=settings.filters,
    )

    def is_connected() -> bool:
        return google is not None and google.store.status().connected

    scheduler_task: asyncio.Task[None] | None = None
    updater = UpdateChecker(
        http_client,
        settings.updates.repo,
        __version__,
        timedelta(hours=settings.updates.check_interval_hours),
        clock,
    )
    app_kind = install_kind(app_root)

    async def update_loop() -> None:
        while True:
            try:
                if settings.updates.check and updater.due():
                    await asyncio.to_thread(updater.check)
            except Exception:
                log.exception("update check loop failed")
            try:
                check_limits = settings.quota.shared_limits_check and _on_shared_quota(settings)
                if check_limits and shared_limits.due():
                    share = await asyncio.to_thread(shared_limits.check)
                    quota.set_budget(_daily_budget(settings, share))
            except Exception:
                log.exception("shared limits check failed")
            await asyncio.sleep(UPDATE_LOOP_SECONDS)

    def ensure_scheduler() -> None:
        """Start the background syncs once Google is set up (at startup or from the Setup page)."""
        nonlocal scheduler_task
        if google is None or not start_scheduler or scheduler_task is not None:
            return
        scheduler_task = asyncio.create_task(
            scheduler_loop(google.sync, settings.sync.scheduler_tick_seconds, is_connected)
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        db.upgrade_to_head(engine)
        # YouTube's time limits apply even if Google was never connected again.
        purge_expired(sessions, settings.retention, clock())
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
        ensure_scheduler()
        update_task = asyncio.create_task(update_loop()) if start_scheduler else None
        yield
        if update_task is not None:
            update_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await update_task
        if scheduler_task is not None:
            scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await scheduler_task
        if own_http:
            http_client.close()
        engine.dispose()
        log.info("app stopped")

    app = FastAPI(title="Fealty", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.google = google
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # --- Local (this PC) or remote (the phone, through Tailscale) ---------------------------
    # Forms that change the setup carry this per-run token (see the Setup page section).
    setup_token = secrets.token_urlsafe(32)
    # Decided from the Host header, which a device that can reach Fealty may fake. Fine when
    # only this computer can reach it (the default). On a server published to the network the
    # owner lists the trusted addresses, and then only those count: not 127.0.0.1.
    if settings.server.local_addresses:
        local_hosts = set(settings.server.local_addresses)
    else:
        local_hosts = {
            f"{host}:{settings.server.port}"
            for host in ("127.0.0.1", "localhost", settings.server.host)
            if host not in ANY_ADDRESS  # "every network" is not an address of this computer
        }
    remote_sessions = RemoteSessions(sessions, settings.remote, clock)
    lockout = Lockout(settings.remote, clock)
    # Reachable from the phone before the PIN (the sign-in page and what it needs to look right).
    remote_open = ("/pin", "/static/")
    # Only from the PC, even with the PIN: setup, updates, Google's login (it can only return to
    # 127.0.0.1 anyway) and phone access itself.
    pc_only = ("/setup", "/updates/", "/auth/", "/remote/")

    def request_is_local(request: Request) -> bool:
        return is_local(request.headers.get("host", ""), request.headers, local_hosts)

    def remote_pin_hash() -> str | None:
        stored = settings.remote.pin_hash
        value = stored.get_secret_value() if stored else ""
        return value or None

    @app.middleware("http")
    async def remote_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        local = request_is_local(request)
        request.state.remote = not local
        path = request.url.path
        if local or path.startswith(remote_open):
            return await call_next(request)
        signed_in = await asyncio.to_thread(remote_sessions.valid, request.cookies.get(COOKIE_NAME))
        if not signed_in:
            if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                target = path + (f"?{request.url.query}" if request.url.query else "")
                return RedirectResponse(f"/pin?{urlencode({'next': target})}", status_code=303)
            return JSONResponse({"detail": "Sign in with the PIN first."}, status_code=401)
        if path.startswith(pc_only):
            return templates.TemplateResponse(request, "pc_only.html", {}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def same_site_only(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if is_cross_site(request.method, request.headers):
            log.warning(
                "cross-site request refused",
                extra={"method": request.method, "path": request.url.path},
            )
            return PlainTextResponse(
                "Refused: this request came from another website.", status_code=403
            )
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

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
            "google_project": "own" if settings.google.uses_own_project else "shared",
            "google_connected": bool(conn and conn.connected),
            "quota_used_today": quota.used_today(),
            "quota_budget": quota.budget,
        }

    def redirect(notice: str) -> RedirectResponse:
        return RedirectResponse(f"/status?notice={notice}", status_code=303)

    @app.get("/health")
    def health() -> dict[str, object]:
        # "app" lets the desktop shortcut tell Fealty from another program on the same port.
        return {"app": "fealty", **status()}

    @app.get("/status", response_class=HTMLResponse)
    def status_page(request: Request, notice: str | None = None) -> HTMLResponse:
        boosted = feed.boosted_channels()
        with sessions() as s:
            channels = channel_stats(s, DEFAULT_USER_ID, clock())
            eligible_videos = s.scalar(
                select(func.count(Video.id))
                .join(Subscription, Subscription.channel_id == Video.channel_id)
                .where(
                    Subscription.user_id == DEFAULT_USER_ID,
                    Subscription.active.is_(True),
                    Video.available.is_(True),
                    Video.live_content == "none",
                )
            )
        guest_list = guests.guests(include_dismissed=True)
        last_runs = (
            {
                kind: google.sync.last_run(kind)
                for kind in (KIND_SUBSCRIPTIONS, KIND_CATALOG, KIND_RSS, KIND_REFRESH, KIND_GUESTS)
            }
            if google
            else {}
        )
        context = {
            "status": status(),
            "notice": NOTICES.get(notice or ""),
            "google_problem": google_problem,
            "connection": google.store.status() if google else None,
            "last_runs": last_runs,
            "sync_running": bool(google and google.sync.is_running),
            "channels": channels,
            "boosted": boosted,
            "pending_catalogs": sum(1 for c in channels if c.catalog_synced_at is None),
            "eligible_videos": eligible_videos or 0,
            "quota_by_endpoint": quota.by_endpoint_today(),
            "quota_day": quota.quota_day().isoformat(),
            "redirect_uri": settings.oauth_redirect_uri,
            "guests": guest_list,
            "guest_recommenders": guests.recommenders(g.channel_id for g in guest_list),
            "guest_settings": settings.guests,
            "updates": updater.status,
            "updates_on": settings.updates.check,
            "app_kind": app_kind,
            "token": setup_token,
        }
        return templates.TemplateResponse(request, "status.html", context)

    @app.get("/", response_class=HTMLResponse, response_model=None)
    def feed_page(request: Request) -> Response:
        conn = google.store.status() if google else None
        if conn is None or not (conn.connected or conn.needs_reconnect):
            # First run (or a broken .env): the Setup page explains what is missing, or has
            # the "Connect with Google" button.
            return RedirectResponse("/setup", status_code=303)
        shelf = settings.player.shelf_size
        context = {
            "connected": is_connected(),
            "google_problem": google_problem,
            "continue_watching": library.continue_watching(shelf),
            "filter_settings": settings.filters,
            "fresh_days": settings.feed.fresh_days,
            "watch_later": library.watch_later(shelf),
        }
        return templates.TemplateResponse(request, "feed.html", context)

    def render_feed(request: Request, get_result: Callable[[], FeedResult]) -> HTMLResponse:
        try:
            result = get_result()
        except InvalidSessionError:
            return HTMLResponse("Invalid session.", status_code=400)
        except FeedNotFoundError:
            return HTMLResponse("Feed not found.", status_code=404)
        return templates.TemplateResponse(request, "feed_items.html", {"result": result})

    @app.get("/feed/current", response_class=HTMLResponse)
    def feed_current(
        request: Request,
        session: str = "",
        duration: str = "",
        new_only: str = "",
        channel: str = "",
    ) -> HTMLResponse:
        filters = SessionFilters.parse(duration, new_only, channel)
        return render_feed(request, lambda: feed.current(session, filters))

    @app.get("/feed/new", response_class=HTMLResponse)
    def feed_new(
        request: Request,
        session: str = "",
        duration: str = "",
        new_only: str = "",
        channel: str = "",
        release: str = "",
    ) -> HTMLResponse:
        """A new feed. ``release`` = the feed on screen, when leaving it by a filter change."""
        filters = SessionFilters.parse(duration, new_only, channel)
        return render_feed(request, lambda: feed.refresh(session, filters, release or None))

    @app.get("/feed/view", response_class=HTMLResponse)
    def feed_view(request: Request, session: str = "", index: int = 0) -> HTMLResponse:
        return render_feed(request, lambda: feed.view(session, index))

    @app.post("/feed/opened", response_class=HTMLResponse)
    def feed_opened(
        request: Request,
        session: Annotated[str, Form()] = "",
        feed_id: Annotated[str, Form()] = "",
        video_id: Annotated[str, Form()] = "",
        duration: Annotated[str, Form()] = "",
        new_only: Annotated[str, Form()] = "",
        channel: Annotated[str, Form()] = "",
    ) -> Response:
        try:
            card = feed.open_video(
                session, feed_id, video_id, SessionFilters.parse(duration, new_only, channel)
            )
        except InvalidSessionError, FeedNotFoundError:
            return Response(status_code=400)
        if card is None:
            return Response(status_code=204)
        return templates.TemplateResponse(request, "feed_card.html", {"card": card})

    @app.post("/feed/action", response_class=HTMLResponse)
    def feed_action(
        request: Request,
        session: Annotated[str, Form()] = "",
        feed_id: Annotated[str, Form()] = "",
        video_id: Annotated[str, Form()] = "",
        action: Annotated[str, Form()] = "",
        duration: Annotated[str, Form()] = "",
        new_only: Annotated[str, Form()] = "",
        channel: Annotated[str, Form()] = "",
    ) -> Response:
        """Buttons on a feed card. Watched/hide replace the card; later just saves it."""
        try:
            if action == "watched":
                library.set_watched(video_id, True)
            elif action == "veto":
                library.set_vetoed(video_id, True)
            elif action == "later":
                library.set_later(video_id, True)
                return Response(status_code=204)
            elif action == "not_interested":
                found = library.video(video_id)
                if found is None:
                    return Response(status_code=400)
                guests.set_dismissed(found[0].channel_id, True)
            else:
                return Response(status_code=400)
            card = feed.replace_video(
                session,
                feed_id,
                video_id,
                filters=SessionFilters.parse(duration, new_only, channel),
            )
        except InvalidSessionError, FeedNotFoundError, UnknownVideoError:
            return Response(status_code=400)
        if card is None:
            return Response(status_code=204)
        return templates.TemplateResponse(request, "feed_card.html", {"card": card})

    # --- player and library ----------------------------------------------------------------

    @app.get("/watch/{video_id}", response_class=HTMLResponse)
    def watch(request: Request, video_id: str) -> HTMLResponse:
        found = library.video(video_id)
        if found is None:
            return HTMLResponse("Unknown video.", status_code=404)
        video, channel_title = found
        context = {
            "video": video,
            "channel_title": channel_title,
            "state": library.state(video_id),
            "resume_at": library.resume_at(video_id),
            "player": settings.player,
        }
        return templates.TemplateResponse(request, "watch.html", context)

    comments = (
        CommentService(google.youtube, sessions, settings.comments, clock) if google else None
    )

    def _comments_call(
        request: Request, video_id: str, fetch: Callable[[CommentService, str], object]
    ) -> HTMLResponse:
        """Run a comments API call and render the result, or a short message instead."""
        found = library.video(video_id)
        if found is None:
            return HTMLResponse("Unknown video.", status_code=404)
        context: dict[str, object] = {"video_id": video_id}
        if comments is None:
            context["problem"] = "Fealty is not connected to Google."
        else:
            try:
                context["result"] = fetch(comments, found[0].channel_id)
            except QuotaBudgetExceededError, QuotaExhaustedError:
                context["problem"] = "No API quota left today: comments are back tomorrow."
            except YouTubeApiError as exc:
                if exc.reason == REASON_DISABLED:
                    context["problem"] = "Comments are turned off for this video."
                elif exc.reason == REASON_NO_API_KEY:
                    context["problem"] = "Comments need a Google API key: add one on the "
                    context["problem_link"] = ("/setup#api-key", "Setup page")
                else:
                    log.warning("comments failed", extra={"video_id": video_id, "error": str(exc)})
                    context["problem"] = "Couldn't load the comments."
            except httpx.HTTPError as exc:
                log.warning("comments failed", extra={"video_id": video_id, "error": str(exc)})
                context["problem"] = "Couldn't load the comments."
        return templates.TemplateResponse(request, "comments.html", context)

    @app.get("/watch/{video_id}/comments", response_class=HTMLResponse)
    def watch_comments(
        request: Request, video_id: str, order: str = ORDER_TOP, page: str = ""
    ) -> HTMLResponse:
        if not _token_ok(page):
            return HTMLResponse("Bad page.", status_code=400)
        return _comments_call(
            request,
            video_id,
            lambda svc, channel: {
                "threads": svc.threads(video_id, channel, order, page or None),
                "order": order,
            },
        )

    @app.get("/watch/{video_id}/replies", response_class=HTMLResponse)
    def watch_replies(request: Request, video_id: str, parent: str, page: str = "") -> HTMLResponse:
        if not _token_ok(page) or not _token_ok(parent) or not parent:
            return HTMLResponse("Bad request.", status_code=400)
        return _comments_call(
            request,
            video_id,
            lambda svc, channel: {
                "replies": svc.replies(parent, channel, page or None),
                "parent": parent,
            },
        )

    @app.get("/watch/{video_id}/stats")
    def watch_stats(video_id: str) -> JSONResponse:
        """Current views, likes and comment count, fetched when the page opens (1 unit)."""
        if comments is None or library.video(video_id) is None:
            return JSONResponse({}, status_code=404)
        try:
            stats = comments.refresh_stats(video_id)
        except (QuotaBudgetExceededError, YouTubeApiError, httpx.HTTPError) as exc:
            log.warning("stats failed", extra={"video_id": video_id, "error": str(exc)})
            return JSONResponse({}, status_code=503)
        if stats is None:
            return JSONResponse({}, status_code=404)
        return JSONResponse(
            {
                "views": format_views(stats.views),
                "likes": format_count(stats.likes),
                "comments": format_count(stats.comments),
            }
        )

    @app.post("/watch/{video_id}/progress")
    def watch_progress(
        video_id: str,
        position: Annotated[float, Form()],
        duration: Annotated[float, Form()] = 0.0,
    ) -> dict[str, bool]:
        try:
            watched = library.save_progress(video_id, position, duration or None)
        except UnknownVideoError:
            return {"watched": False}
        return {"watched": watched}

    @app.post("/watch/{video_id}/error", status_code=204)
    def watch_error(video_id: str, code: Annotated[int, Form()]) -> None:
        library.report_player_error(video_id, code)

    @app.post("/videos/{video_id}/state")
    def video_state(
        video_id: str,
        action: Annotated[str, Form()],
        next_url: Annotated[str, Form(alias="next")] = "/library",
    ) -> RedirectResponse:
        actions: dict[str, Callable[[], None]] = {
            "watched": lambda: library.set_watched(video_id, True),
            "unwatched": lambda: library.set_watched(video_id, False),
            "veto": lambda: library.set_vetoed(video_id, True),
            "unveto": lambda: library.set_vetoed(video_id, False),
            "later": lambda: library.set_later(video_id, True),
            "unlater": lambda: library.set_later(video_id, False),
            "forget_progress": lambda: library.forget_progress(video_id),
        }
        if action not in actions:
            return RedirectResponse("/library", status_code=303)
        with contextlib.suppress(UnknownVideoError):
            actions[action]()
        return RedirectResponse(_safe_next(next_url), status_code=303)

    # --- settings page ---------------------------------------------------------------------

    def settings_page(
        request: Request,
        notice: str | None,
        errors: dict[str, str] | None = None,
        pin_error: str | None = None,
    ) -> HTMLResponse:
        context = {
            "phone": {
                "local": request_is_local(request),
                "pin_set": remote_pin_hash() is not None,
                "devices": remote_sessions.list(),
                "min_length": settings.remote.pin_min_length,
                "error": pin_error,
                "token": setup_token,
            },
            "rows": overrides.form_values(settings),
            "defaults": dict(
                (f"{f.section}.{f.key}", value) for f, value in overrides.form_values(defaults)
            ),
            "notice": NOTICES.get(notice or ""),
            "errors": errors or {},
        }
        status_code = 400 if errors or pin_error else 200
        return templates.TemplateResponse(
            request, "settings.html", context, status_code=status_code
        )

    @app.get("/settings", response_class=HTMLResponse)
    def settings_get(request: Request, notice: str | None = None) -> HTMLResponse:
        return settings_page(request, notice)

    @app.post("/settings", response_model=None)
    async def settings_post(request: Request) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        try:
            overrides.save(settings, defaults, overrides.parse_form(form))
        except overrides.OverrideError as exc:
            return settings_page(request, "settings_invalid", exc.errors)
        return RedirectResponse("/settings?notice=settings_saved", status_code=303)

    @app.post("/settings/reset")
    def settings_reset() -> RedirectResponse:
        overrides.reset(settings, defaults)
        return RedirectResponse("/settings?notice=settings_reset", status_code=303)

    @app.get("/newest", response_class=HTMLResponse)
    def newest_page(request: Request, channel: str | None = None, page: int = 1) -> HTMLResponse:
        page = max(page, 1)
        items, more = library.newest(
            channel_id=channel or None, page=page, page_size=settings.feed.newest_page_size
        )
        channel_title = items[0].channel_title if channel and items else None
        context = {
            "items": items,
            "page": page,
            "more": more,
            "channel": channel or None,
            "channel_title": channel_title,
        }
        return templates.TemplateResponse(request, "newest.html", context)

    @app.post("/library/import", response_model=None)
    async def library_import(
        request: Request, file: UploadFile, token: Annotated[str, Form()] = ""
    ) -> Response:
        if not setup_allowed(request, token):
            return forbidden
        limit = settings.history_import.max_file_mb * 1024 * 1024
        data = await file.read(limit + 1)
        if len(data) > limit:
            return library_redirect("import_too_big")
        try:
            entries = await asyncio.to_thread(
                parse_history,
                file.filename or "",
                data,
                settings.history_import.max_unzipped_mb * 1024 * 1024,
            )
        except HistoryFileError as exc:
            log.info("history import refused", extra={"reason": str(exc)})
            return library_redirect("import_failed", detail=str(exc))
        result = await asyncio.to_thread(library.import_watched, entries)
        summary = (
            f"{result.in_file} videos in your history, {result.known} from your channels, "
            f"{result.marked} newly marked watched."
        )
        return library_redirect("import_done", detail=summary)

    @app.post("/library/import/undo", response_model=None)
    def library_import_undo(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        count = library.undo_import()
        return library_redirect("import_undone", detail=f"{count} videos unmarked.")

    # The import's result, kept here and shown once: text in the address could be anyone's
    # (a link to /library?…=<fake message> would show it as Fealty's own).
    import_details: dict[str, str] = {}

    def library_redirect(notice: str, detail: str | None = None) -> RedirectResponse:
        query = {"notice": notice}
        if detail:
            if len(import_details) >= MAX_PENDING_DETAILS:
                import_details.clear()
            key = secrets.token_urlsafe(8)
            import_details[key] = detail
            query["detail"] = key
        return RedirectResponse(f"/library?{urlencode(query)}#import", status_code=303)

    @app.get("/library", response_class=HTMLResponse)
    def library_page(
        request: Request, notice: str | None = None, detail: str | None = None
    ) -> HTMLResponse:
        context = {
            "notice": NOTICES.get(notice or ""),
            "imported": import_details.pop(detail, None) if detail else None,
            "history": {
                "local": request_is_local(request),
                "token": setup_token,
                "imported_count": library.imported_count(),
                "max_mb": settings.history_import.max_file_mb,
            },
            "continue_watching": library.continue_watching(),
            "watch_later": library.watch_later(),
            "watched": library.watched(limit=LIBRARY_LIST_LIMIT),
            "vetoed": library.vetoed(limit=LIBRARY_LIST_LIMIT),
        }
        return templates.TemplateResponse(request, "library.html", context)

    @app.post("/channels/{channel_id}/boost")
    def set_boost(channel_id: str, boosted: Annotated[str, Form()] = "") -> RedirectResponse:
        try:
            feed.set_boost(channel_id, boosted == "1")
        except KeyError:
            return redirect("unknown_channel")
        return RedirectResponse("/status#channels", status_code=303)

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
        return finish_login(background, state, code, error)

    def finish_login(
        background: BackgroundTasks, state: str, code: str, error: str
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
        background.add_task(_after_login, google.sync)
        return redirect("connected")

    @app.post("/auth/paste", response_model=None)
    def auth_paste(
        request: Request,
        background: BackgroundTasks,
        token: Annotated[str, Form()] = "",
        url: Annotated[str, Form()] = "",
    ) -> Response:
        """Fealty on another computer: Google sends the browser back to 127.0.0.1 (the
        computer you are on), where nothing answers. The address in the browser's bar still
        carries the answer: pasted here, it finishes the login."""
        if not setup_allowed(request, token):
            return forbidden
        query = parse_qs(urlsplit(url.strip()).query)
        state, code, error = (query.get(k, [""])[0] for k in ("state", "code", "error"))
        if not (state and (code or error)):
            return RedirectResponse("/setup?notice=paste_not_login#connect", status_code=303)
        return finish_login(background, state, code, error)

    @app.post("/auth/disconnect")
    def disconnect() -> RedirectResponse:
        if google is None:
            return redirect("not_connected")
        refresh_token = google.store.load()
        if refresh_token:
            google.oauth.revoke(refresh_token)
        google.store.delete()
        google.credentials.forget()
        # YouTube's policies: account data goes when the user disconnects.
        with sessions.begin() as s:
            removed = forget_account_data(s)
        log.info("google disconnected", extra={"subscriptions_deleted": removed})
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

    @app.post("/sync/catalogs")
    def sync_catalogs(background: BackgroundTasks) -> RedirectResponse:
        if google is None or not is_connected():
            return redirect("not_connected")
        if google.sync.is_running:
            return redirect("sync_running")
        background.add_task(_run_quietly, google.sync.sync_catalogs, "manual")
        return redirect("catalog_started")

    @app.post("/sync/guests")
    def sync_guests(background: BackgroundTasks) -> RedirectResponse:
        if google is None or not is_connected():
            return redirect("not_connected")
        if google.sync.is_running:
            return redirect("sync_running")
        background.add_task(_run_quietly, google.sync.discover_guests, "manual")
        return redirect("guests_started")

    @app.post("/guests/{channel_id}/dismiss")
    def dismiss_guest(channel_id: str, dismissed: Annotated[str, Form()] = "1") -> RedirectResponse:
        guests.set_dismissed(channel_id, dismissed == "1")
        return RedirectResponse("/status#guests", status_code=303)

    @app.post("/sync/new-uploads")
    def sync_new_uploads(background: BackgroundTasks) -> RedirectResponse:
        if google is None or not is_connected():
            return redirect("not_connected")
        if google.sync.is_running:
            return redirect("sync_running")
        background.add_task(_run_quietly, google.sync.check_new_uploads, "manual")
        return redirect("rss_started")

    @app.post("/sync/refresh")
    def sync_refresh(background: BackgroundTasks) -> RedirectResponse:
        if google is None or not is_connected():
            return redirect("not_connected")
        if google.sync.is_running:
            return redirect("sync_running")
        background.add_task(_run_quietly, google.sync.refresh_data, "manual")
        return redirect("refresh_started")

    # --- Setup page -------------------------------------------------------------------------
    # Writes Google values to .env. Two guards against other websites driving it from the
    # browser: the Host must be this computer's own address (no DNS tricks), and every form
    # carries a random token that only pages served by this app know.
    def setup_allowed(request: Request, token: str | None = None) -> bool:
        if not request_is_local(request):
            return False
        return token is None or secrets.compare_digest(token, setup_token)

    def setup_context(
        problem: str | None = None, key_check: KeyCheck | None = None, notice: str | None = None
    ) -> dict[str, object]:
        g = settings.google
        conn = google.store.status() if google else None
        subs_run = google.sync.last_run(KIND_SUBSCRIPTIONS) if google else None
        api_disabled = bool(
            subs_run and subs_run.status == "error" and api_disabled_in(subs_run.summary)
        )
        return {
            "notice": SETUP_NOTICES.get(notice or ""),
            "problem": problem,
            "key_check": key_check,
            "token": setup_token,
            "configured": google is not None,
            "google_problem": google_problem,
            "client_id": g.client_id,
            "redirect_uri": settings.oauth_redirect_uri,
            "connection": conn,
            "subs_run": subs_run,
            "api_disabled": api_disabled,
            "published": g.login_expiry_days == 0,
            "shared": g.uses_shared_project,
            "own_project": g.uses_own_project,
            "has_api_key": bool(g.api_key.get_secret_value()),
            "guide_url": settings.about.setup_guide_url,
            "api_library_url": API_LIBRARY_URL,
            "credentials_url": CREDENTIALS_URL,
            "audience_url": AUDIENCE_URL,
            "project_create_url": PROJECT_CREATE_URL,
            "auth_overview_url": AUTH_OVERVIEW_URL,
            "branding_url": BRANDING_URL,
            "clients_url": CLIENTS_URL,
            "home_url": settings.about.home_url,
            "privacy_url": settings.about.privacy_url,
            "authorized_domain": urlsplit(settings.about.home_url).hostname or "",
            "env_path": str(settings.env_path),
        }

    def render_setup(request: Request, status_code: int = 200, **kwargs: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "setup.html",
            setup_context(**kwargs),
            status_code=status_code,  # type: ignore[arg-type]
        )

    def reload_google() -> None:
        """Read .env again and start the Google services, without restarting the app."""
        nonlocal google, google_problem, comments
        fresh = load_settings(settings.config_file, env_file=settings.env_path)
        settings.google = fresh.google
        google, google_problem = _build_google(
            settings, sessions, http_client, quota, clock, guests, shared_limits.daily_share
        )
        comments = (
            CommentService(google.youtube, sessions, settings.comments, clock) if google else None
        )
        app.state.google = google
        ensure_scheduler()

    forbidden = HTMLResponse(
        "Open Fealty at its own address (http://127.0.0.1:...) to use the Setup page.",
        status_code=403,
    )

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request, notice: str | None = None) -> HTMLResponse:
        if not setup_allowed(request):
            return forbidden
        return render_setup(request, notice=notice)

    @app.post("/setup/google", response_model=None)
    async def setup_google(
        request: Request,
        token: Annotated[str, Form()] = "",
        client_id: Annotated[str, Form()] = "",
        client_secret: Annotated[str, Form()] = "",
    ) -> Response:
        if not setup_allowed(request, token):
            return forbidden
        if settings.google.uses_own_project:
            return RedirectResponse("/setup?notice=already_configured", status_code=303)
        client_id = client_id.strip()
        # Left empty: keep the secret already in .env, if any (it is never shown back).
        client_secret = client_secret.strip() or settings.google.client_secret.get_secret_value()
        problem = client_id_problem(client_id) or client_secret_problem(client_secret)
        if problem:
            return render_setup(request, status_code=400, problem=problem)
        values = {ENV_CLIENT_ID: client_id, ENV_CLIENT_SECRET: client_secret}
        if not is_valid_token_key(settings.google.token_key.get_secret_value()):
            values[ENV_TOKEN_KEY] = new_token_key()
            # A login saved with another key can't be read any more.
            with sessions.begin() as s:
                s.execute(delete(OAuthToken))
        if google is not None:
            # Leaving the shared project: its login doesn't work with your own client.
            refresh_token = google.store.load()
            if refresh_token:
                google.oauth.revoke(refresh_token)
            google.store.delete()
        update_env_file(settings.env_path, values)
        reload_google()
        log.info("google set up from the setup page", extra={"ok": google is not None})
        return RedirectResponse("/setup?notice=google_saved#connect", status_code=303)

    @app.post("/setup/api-key", response_class=HTMLResponse)
    def setup_api_key(
        request: Request,
        token: Annotated[str, Form()] = "",
        api_key: Annotated[str, Form()] = "",
    ) -> HTMLResponse:
        if not setup_allowed(request, token):
            return forbidden
        api_key = api_key.strip()
        problem = api_key_problem(api_key)
        if problem:
            return render_setup(request, status_code=400, problem=problem)
        result = check_api_key(http_client, quota, api_key)
        if not result.ok and not result.unknown:
            return render_setup(request, status_code=400, key_check=result)
        update_env_file(settings.env_path, {ENV_API_KEY: api_key})
        settings.google.api_key = SecretStr(api_key)
        if settings.google.uses_shared_project:
            reload_google()  # your key's quota from now on: a bigger budget, whole catalogs
        elif google is not None:
            google.youtube.set_api_key(api_key)
        return render_setup(request, key_check=result)

    @app.post("/setup/published", response_model=None)
    def setup_published(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        update_env_file(settings.env_path, {ENV_TESTING_TOKEN_DAYS: "0"})
        settings.google.testing_token_days = 0
        return RedirectResponse("/setup?notice=published_saved#publish", status_code=303)

    # --- Phone access (PIN) -------------------------------------------------------------------

    def safe_next(target: str) -> str:
        # Only paths of this app: never send the user to another site after signing in.
        return target if target.startswith("/") and not target.startswith("//") else "/"

    def pin_page(
        request: Request, next_path: str, error: str | None = None, status_code: int = 200
    ) -> Response:
        locked = lockout.locked_until()
        context = {
            "next": safe_next(next_path),
            "error": error,
            "no_pin": remote_pin_hash() is None,
            "locked_until": locked,
        }
        return templates.TemplateResponse(request, "pin.html", context, status_code=status_code)

    @app.get("/pin", response_model=None)
    def pin_get(request: Request, next: str = "/") -> Response:
        if request_is_local(request):
            return RedirectResponse(safe_next(next), status_code=303)
        return pin_page(request, next)

    @app.post("/pin", response_model=None)
    def pin_post(
        request: Request, pin: Annotated[str, Form()] = "", next: Annotated[str, Form()] = "/"
    ) -> Response:
        stored = remote_pin_hash()
        # The attempt counts before the (slow) check, so parallel guesses can't all slip in.
        if stored is None or not lockout.begin_attempt():
            return pin_page(request, next, status_code=403)
        if not verify_pin(pin, stored):
            log.warning("wrong PIN for remote access")
            return pin_page(request, next, "Wrong PIN.", status_code=401)
        lockout.succeeded()
        token = remote_sessions.create(device_label(request.headers.get("user-agent", "")))
        response = RedirectResponse(safe_next(next), status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=settings.remote.session_days * 86400,
            httponly=True,
            secure=request.headers.get("x-forwarded-proto") == "https"
            or request.url.scheme == "https",
            samesite="lax",
            path="/",
        )
        return response

    @app.post("/pin/signout")
    def pin_signout(request: Request) -> RedirectResponse:
        remote_sessions.end(request.cookies.get(COOKIE_NAME))
        response = RedirectResponse("/pin", status_code=303)
        response.delete_cookie(COOKIE_NAME, path="/")
        return response

    @app.post("/remote/pin", response_model=None)
    def remote_set_pin(
        request: Request,
        token: Annotated[str, Form()] = "",
        pin: Annotated[str, Form()] = "",
        pin_again: Annotated[str, Form()] = "",
    ) -> Response:
        if not setup_allowed(request, token):
            return forbidden
        problem = pin_problem(pin, settings.remote.pin_min_length)
        if problem is None and pin != pin_again:
            problem = "The two PINs are different."
        if problem:
            return settings_page(request, None, pin_error=problem)
        hashed = hash_pin(pin)
        update_env_file(settings.env_path, {ENV_REMOTE_PIN_HASH: hashed})
        settings.remote.pin_hash = SecretStr(hashed)
        remote_sessions.end_all()  # a new PIN: devices signed in with the old one must re-enter
        log.info("remote access PIN set")
        return RedirectResponse("/settings?notice=pin_saved#phone", status_code=303)

    @app.post("/remote/pin/remove", response_model=None)
    def remote_remove_pin(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        update_env_file(settings.env_path, {ENV_REMOTE_PIN_HASH: None})
        settings.remote.pin_hash = None
        remote_sessions.end_all()
        log.info("remote access PIN removed")
        return RedirectResponse("/settings?notice=pin_removed#phone", status_code=303)

    @app.post("/remote/signout-all", response_model=None)
    def remote_signout_all(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        remote_sessions.end_all()
        return RedirectResponse("/settings?notice=devices_signed_out#phone", status_code=303)

    # --- Updates ---------------------------------------------------------------------------
    # Same guards as the Setup page: only from Fealty's own address, with the page's token.

    @app.post("/updates/check", response_model=None)
    async def updates_check(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        await asyncio.to_thread(updater.check)
        return RedirectResponse("/status?notice=update_checked#version", status_code=303)

    @app.post("/updates/install", response_model=None)
    def updates_install(request: Request, token: Annotated[str, Form()] = "") -> Response:
        if not setup_allowed(request, token):
            return forbidden
        latest = updater.status.latest
        if latest is None or not updater.status.available:
            return RedirectResponse("/status?notice=update_none#version", status_code=303)
        if app_kind != KIND_INSTALLER:
            return RedirectResponse("/status?notice=update_unsupported#version", status_code=303)
        launch_update(app_root, latest.tag)
        exit_app()
        return templates.TemplateResponse(
            request, "updating.html", {"tag": latest.tag, "current": __version__}
        )

    return app


def _safe_next(url: str) -> str:
    """Only allow redirects to our own pages (no open redirect)."""
    if url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return "/library"


def _run_quietly(job: Callable[[str], object], trigger: str) -> None:
    with contextlib.suppress(Exception):  # failures are logged and recorded in sync_run
        job(trigger)


def _after_login(service: SyncService) -> None:
    """First sync after connecting: channels, then their catalogs."""
    _run_quietly(service.sync_subscriptions, "login")
    _run_quietly(service.sync_catalogs, "login")
