"""Application settings.

Values come from, in increasing priority:
1. ``config.toml`` (tunables, committed to git),
2. ``.env`` (secrets, git-ignored),
3. real environment variables (``FEALTY_<SECTION>__<KEY>``).
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

CONFIG_PATH_ENV = "FEALTY_CONFIG"
# Listening on every network (Docker); the login then returns to this computer instead.
ANY_ADDRESS = frozenset({"0.0.0.0", "::"})
LOOPBACK = "127.0.0.1"
# Where .env is (default: the current folder). Docker keeps it in the data volume.
ENV_FILE_ENV = "FEALTY_ENV_FILE"
DEFAULT_CONFIG_FILE = "config.toml"
DEFAULT_ENV_FILE = ".env"
# Fealty's shared Google client, next to config.toml; added to releases, never committed.
SHARED_CLIENT_FILE = "shared-client.toml"
SHARED_CLIENT_KEYS = ("shared_client_id", "shared_client_secret")

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    # Addresses ("host:port") that count as this computer: no PIN, Setup page allowed. For
    # Fealty on a server of your home network, e.g. ["my-nas:8000"] (Docker). When set, ONLY
    # these count (not 127.0.0.1, which another device could fake). Everyone who can open
    # them gets full access: only addresses of your own network, never one on the internet.
    local_addresses: list[str] = []


class DatabaseSettings(BaseModel):
    path: Path = Path("data/fealty.db")


class LoggingSettings(BaseModel):
    dir: Path = Path("logs")
    file_name: str = "fealty.log"
    level: LogLevel = "INFO"
    max_bytes: int = Field(default=5_000_000, gt=0)
    backup_count: int = Field(default=5, ge=0)

    @property
    def file_path(self) -> Path:
        return self.dir / self.file_name


class GoogleSettings(BaseModel):
    """OAuth client for the YouTube Data API. Secrets come from .env, never config.toml.

    Two ways to connect: Fealty's shared Google project (the default, nothing to set up) or your
    own project (``client_id`` + ``client_secret`` in .env), which always takes precedence."""

    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    # Fealty's shared project: a "desktop app" OAuth client, read from shared-client.toml next
    # to config.toml. That file is never committed (it is git-ignored, like .env): the release
    # script adds it to each published download. Its secret is public by design: Google treats
    # a desktop app's secret as not confidential (the app runs on the user's PC); the login
    # stays safe through the user's consent on Google's page, the 127.0.0.1 redirect and PKCE.
    # Empty (e.g. running from a Git copy) = no shared project: use your own.
    shared_client_id: str = ""
    shared_client_secret: str = ""

    # Fernet key used to encrypt the stored refresh token.
    token_key: SecretStr = SecretStr("")
    # Optional API key, only for public data the login's read-only permission can't read:
    # comments. Without it the video page just says comments need it.
    api_key: SecretStr = SecretStr("")
    redirect_path: str = "/auth/callback"
    # While the OAuth app is in "Testing" mode, Google expires the login after 7 days; the
    # sidebar shows how many are left. 0 = the app is published (no expiry).
    testing_token_days: int = Field(default=7, ge=0)

    @property
    def uses_own_project(self) -> bool:
        return bool(self.client_id and self.client_secret.get_secret_value())

    @property
    def uses_shared_project(self) -> bool:
        return not self.uses_own_project and bool(
            self.shared_client_id and self.shared_client_secret
        )

    @property
    def oauth_client(self) -> tuple[str, str]:
        """(client id, client secret) of the project in use."""
        if self.uses_own_project:
            return self.client_id, self.client_secret.get_secret_value()
        return self.shared_client_id, self.shared_client_secret

    @property
    def login_expiry_days(self) -> int:
        """Days until Google ends the login (0 = never). The shared project is published."""
        return 0 if self.uses_shared_project else self.testing_token_days

    @property
    def is_configured(self) -> bool:
        has_client = self.uses_own_project or self.uses_shared_project
        return has_client and bool(self.token_key.get_secret_value())


class QuotaSettings(BaseModel):
    # The sidebar shows the quota only from this share of the daily budget (it means nothing
    # to most people until it runs out)...
    sidebar_from_share: float = Field(default=0.8, ge=0, le=1)
    # ...or always (Settings page).
    always_show: bool = False
    # Google gives 10,000 units/day; we stop earlier to keep headroom.
    daily_budget: int = Field(default=8_000, gt=0, le=10_000)
    # Google resets the quota at midnight Pacific Time.
    reset_timezone: str = "America/Los_Angeles"
    # Big downloads (whole catalogs, guests) stop when only this share of the daily budget is
    # left, so new uploads and the 30-day refresh always have room.
    reserve_share: float = Field(default=0.2, ge=0, lt=1)
    # When Google says the project's quota is used up, wait until it resets plus a random delay
    # of up to this many minutes, so the PCs sharing a project don't all retry at once.
    resume_jitter_minutes: int = Field(default=60, ge=0)
    # With Fealty's shared project, each PC uses at most this many units a day: the project's
    # 10,000 are for everyone. A new user's first download then takes a few days if needed.
    shared_daily_budget: int = Field(default=1_000, gt=0, le=10_000)
    # The owner can change that share for every copy from Fealty's website (shared_limits.py).
    shared_limits_check: bool = True
    shared_limits_url: str = "https://oterocrrll.github.io/fealty/limits.json"
    shared_limits_interval_hours: float = Field(default=24.0, gt=0)


class SyncSettings(BaseModel):
    subscriptions_interval_hours: float = Field(default=6.0, gt=0)
    rss_interval_minutes: float = Field(default=60.0, gt=0)
    # First catalog pass: this many newest videos per channel, before any full catalog.
    catalog_first_pass_videos: int = Field(default=50, gt=0)
    # Keep at most this many newest videos per channel (0 = the whole catalog). Fewer stored
    # videos means a cheaper download and a cheaper 30-day refresh.
    catalog_max_videos: int = Field(default=0, ge=0)
    # The same, with Fealty's shared project (used when catalog_max_videos is 0).
    shared_catalog_max_videos: int = Field(default=300, ge=0)
    # RSS feeds read at the same time on the first download.
    rss_workers: int = Field(default=8, ge=1, le=32)
    scheduler_tick_seconds: float = Field(default=60.0, gt=0)
    http_timeout_seconds: float = Field(default=20.0, gt=0)


class RetentionSettings(BaseModel):
    """How long data read from YouTube is kept. YouTube's developer policies (III.E.4): public
    data at most 30 days before it is refreshed or deleted; account data (the subscription
    list) deleted within 7 days of disconnecting."""

    # Delete what hasn't been refreshed in this many days. Google's limit is 30: never more.
    max_age_days: int = Field(default=30, ge=1, le=30)
    # Refresh videos and channels once they are this old (margin before max_age_days).
    refresh_after_days: int = Field(default=25, ge=1, le=29)
    # How often the refresh job runs. Each run refreshes an even share of the catalog, so the
    # cost is spread out (about 1 unit per 50 videos).
    refresh_interval_hours: float = Field(default=6.0, gt=0)
    # At most this many API units per refresh run.
    refresh_max_units: int = Field(default=200, ge=1)


class FeedSettings(BaseModel):
    """Tunables of the feed algorithm (see docs/architecture.md, section 5)."""

    size: int = Field(default=24, gt=0, le=200)
    # Videos per page of the Newest view (uploads newest first, not shuffled).
    newest_page_size: int = Field(default=48, gt=0, le=200)
    # Share of slots for videos published in the last ``fresh_days`` days.
    fresh_share: float = Field(default=0.3, ge=0, le=1)
    fresh_days: float = Field(default=7.0, gt=0)
    # In the fresh slots a channel weighs 1 / (its uploads in the window) ** fresh_damping,
    # so channels that upload daily don't win every time. 0 = off, 0.5 = square root.
    fresh_damping: float = Field(default=0.5, ge=0, le=2)
    # Weight of a boosted channel in the fresh slots (a normal channel weighs 1).
    boost_weight: float = Field(default=3.0, ge=1)
    # Within a channel, a video's weight halves every this many newer uploads.
    half_life_uploads: float = Field(default=50.0, gt=0)
    # Chance of picking uniformly from the channel's whole catalog instead ("old gems").
    explore_share: float = Field(default=0.15, ge=0, le=1)


class GuestSettings(BaseModel):
    # Share of feed cards given to guest channels (0 turns guests off).
    share: float = Field(default=0.1, ge=0, le=0.5)
    # A guest needs this many recommendation votes (one per creator, see below).
    min_signals: float = Field(default=2, gt=0)
    # A creator pointing at more channels than this gets a proportionally smaller vote
    # (a reaction channel credits everything it reacts to; that's not a recommendation).
    wide_creator_links: int = Field(default=100, ge=1)
    # Guests never take the first cards of a feed.
    min_position: int = Field(default=4, ge=0)
    # Days between re-reading featured channels and refreshing a guest's videos.
    refresh_days: int = Field(default=7, ge=1)
    # Run discovery this often (hours).
    interval_hours: int = Field(default=24, ge=1)
    # A guest's video is chosen among its most viewed of the last N days...
    recent_days: int = Field(default=365, ge=1)
    # ...at random among the top N.
    top_videos: int = Field(default=3, ge=1)
    # Recent uploads downloaded per guest channel.
    videos_per_guest: int = Field(default=50, ge=1, le=50)
    # Each N feeds a guest is shown without being opened halve its weight.
    skip_half_life: float = Field(default=5, gt=0)
    # Max @handle lookups (1 unit each) per discovery run.
    max_handle_lookups: int = Field(default=200, ge=0)


class FilterSettings(BaseModel):
    """Session filters ("today I want…"). Only the thresholds live here."""

    # "Short" videos last less than this; "long" ones more than long_min_minutes.
    short_max_minutes: int = Field(default=15, ge=1)
    long_min_minutes: int = Field(default=40, ge=1)


class CommentSettings(BaseModel):
    """Comments on the video page: read-only, fetched when a video is opened, never stored."""

    # Comments per page ("Load more" asks for the next one). 1 API unit per page.
    page_size: int = Field(default=20, ge=1, le=100)


class PlayerSettings(BaseModel):
    # A video counts as watched once this share of it has been played.
    watched_threshold: float = Field(default=0.7, gt=0, le=1)
    # How often the player saves the position (seconds).
    progress_interval_seconds: int = Field(default=5, ge=1, le=60)
    # Don't offer to resume before this many seconds (it was just a peek).
    resume_min_seconds: int = Field(default=10, ge=0)
    # Max videos in the "Continue watching" and "Watch later" rows of the feed page.
    shelf_size: int = Field(default=8, ge=1, le=50)


class HistoryImportSettings(BaseModel):
    """Importing the YouTube watch history from Google Takeout (see history_import.py)."""

    # Bigger files are refused: a Takeout with only "history" is a few MB; one with videos is GBs.
    max_file_mb: int = Field(default=100, ge=1, le=2000)
    # Once unzipped: a tiny zip can unpack to GBs ("zip bomb") and freeze the PC.
    max_unzipped_mb: int = Field(default=500, ge=1, le=10_000)


class RemoteSettings(BaseModel):
    """Opening Fealty from the phone through Tailscale (see remote.py)."""

    # scrypt hash of the PIN, written by the Settings page to .env. None = remote access off.
    pin_hash: SecretStr | None = None
    pin_min_length: int = Field(default=6, ge=4, le=64)
    # A signed-in phone stays signed in this long.
    session_days: int = Field(default=90, ge=1, le=365)
    # This many wrong PINs within lockout_minutes lock remote sign-in for lockout_minutes.
    max_attempts: int = Field(default=5, ge=1)
    lockout_minutes: int = Field(default=15, ge=1)


class UpdateSettings(BaseModel):
    """Update notices (see updates.py). Only published GitHub releases count."""

    # Ask GitHub once in a while whether a newer release exists (no personal data is sent).
    check: bool = True
    check_interval_hours: float = Field(default=24.0, gt=0)
    repo: str = Field(default="OteroCRRLL/fealty", pattern=r"^[\w.-]+/[\w.-]+$")


class AboutSettings(BaseModel):
    """Fealty's public pages (GitHub Pages). YouTube's policies ask for the privacy policy to be
    reachable from the app at all times; the same URLs go in the Google project's branding."""

    home_url: str = "https://oterocrrll.github.io/fealty/"
    privacy_url: str = "https://oterocrrll.github.io/fealty/privacy.html"
    setup_guide_url: str = "https://github.com/OteroCRRLL/fealty/blob/main/docs/setup-google.md"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FEALTY_",
        env_nested_delimiter="__",
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    server: ServerSettings = ServerSettings()
    database: DatabaseSettings = DatabaseSettings()
    logging: LoggingSettings = LoggingSettings()
    google: GoogleSettings = GoogleSettings()
    quota: QuotaSettings = QuotaSettings()
    sync: SyncSettings = SyncSettings()
    retention: RetentionSettings = RetentionSettings()
    feed: FeedSettings = FeedSettings()
    player: PlayerSettings = PlayerSettings()
    guests: GuestSettings = GuestSettings()
    filters: FilterSettings = FilterSettings()
    comments: CommentSettings = CommentSettings()
    about: AboutSettings = AboutSettings()
    updates: UpdateSettings = UpdateSettings()
    remote: RemoteSettings = RemoteSettings()
    history_import: HistoryImportSettings = HistoryImportSettings()

    @property
    def oauth_redirect_uri(self) -> str:
        # "Every network" (Docker) is where Fealty listens, not an address to send a browser to.
        host = LOOPBACK if self.server.host in ANY_ADDRESS else self.server.host
        return f"http://{host}:{self.server.port}{self.google.redirect_path}"

    # Where the TOML values came from; shown on the status page.
    config_file: Path | None = None
    # The .env file: the Setup page writes the Google values there.
    env_path: Path = Path(DEFAULT_ENV_FILE)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The TOML file is passed in as init kwargs, so it must have the LOWEST priority.
        return env_settings, dotenv_settings, init_settings


def _read_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_settings(config_path: Path | None = None, env_file: Path | None = None) -> Settings:
    """Load settings from the TOML file (if it exists), then .env and environment variables."""
    if config_path is None:
        config_path = Path(os.environ.get(CONFIG_PATH_ENV, DEFAULT_CONFIG_FILE))
    values: dict[str, Any] = {}
    if config_path.is_file():
        values = _read_toml(config_path)
        values["config_file"] = config_path.resolve()
    shared_file = config_path.parent / SHARED_CLIENT_FILE
    if shared_file.is_file():
        shared = _read_toml(shared_file).get("google", {})
        google = values.setdefault("google", {})
        google.update({key: shared[key] for key in SHARED_CLIENT_KEYS if key in shared})
    env_file = env_file or Path(os.environ.get(ENV_FILE_ENV, DEFAULT_ENV_FILE))
    values["env_path"] = env_file.resolve()
    return Settings(_env_file=env_file, **values)  # type: ignore[call-arg]
