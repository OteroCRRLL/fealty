"""Application settings.

Values come from, in increasing priority:
1. ``config.toml`` (tunables, committed to git),
2. ``.env`` (secrets, git-ignored),
3. real environment variables (``MYTUBE_<SECTION>__<KEY>``).
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

CONFIG_PATH_ENV = "MYTUBE_CONFIG"
DEFAULT_CONFIG_FILE = "config.toml"
DEFAULT_ENV_FILE = ".env"

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)


class DatabaseSettings(BaseModel):
    path: Path = Path("data/mytube.db")


class LoggingSettings(BaseModel):
    dir: Path = Path("logs")
    file_name: str = "mytube.log"
    level: LogLevel = "INFO"
    max_bytes: int = Field(default=5_000_000, gt=0)
    backup_count: int = Field(default=5, ge=0)

    @property
    def file_path(self) -> Path:
        return self.dir / self.file_name


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MYTUBE_",
        env_nested_delimiter="__",
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    server: ServerSettings = ServerSettings()
    database: DatabaseSettings = DatabaseSettings()
    logging: LoggingSettings = LoggingSettings()

    # Where the TOML values came from; shown on the status page.
    config_file: Path | None = None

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
    if env_file is not None:
        return Settings(_env_file=env_file, **values)  # type: ignore[call-arg]
    return Settings(**values)
