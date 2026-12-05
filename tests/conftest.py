from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session, sessionmaker

from fealty import db
from fealty.config import Settings, load_settings

# The PC's own address: tests act as the browser on the PC (other hosts count as remote).
LOCAL = "http://127.0.0.1:8000"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep tests away from the real config.toml, .env and environment overrides."""
    for key in list(os.environ):
        if key.startswith("FEALTY_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)


def _write_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        f"""
[database]
path = "{(tmp_path / "data" / "test.db").as_posix()}"

[logging]
dir = "{(tmp_path / "logs").as_posix()}"
level = "DEBUG"

[quota]
daily_budget = 100
""",
        encoding="utf-8",
    )
    return config


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings without Google credentials."""
    return load_settings(_write_config(tmp_path), env_file=tmp_path / "missing.env")


@pytest.fixture
def google_settings(tmp_path: Path) -> Settings:
    """Settings with (fake) Google credentials, as if .env were filled in."""
    env = tmp_path / "test.env"
    env.write_text(
        "FEALTY_GOOGLE__CLIENT_ID=test-client-id\n"
        "FEALTY_GOOGLE__CLIENT_SECRET=test-client-secret\n"
        f"FEALTY_GOOGLE__TOKEN_KEY={Fernet.generate_key().decode()}\n",
        encoding="utf-8",
    )
    return load_settings(_write_config(tmp_path), env_file=env)


@pytest.fixture
def sessions(settings: Settings) -> sessionmaker[Session]:
    engine = db.make_engine(settings.database.path)
    db.upgrade_to_head(engine)
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def router() -> respx.Router:
    """Fake Google/YouTube HTTP endpoints. Unmatched requests fail the test."""
    return respx.Router(assert_all_mocked=True, assert_all_called=False)


@pytest.fixture
def http(router: respx.Router) -> Iterator[httpx.Client]:
    with httpx.Client(transport=httpx.MockTransport(router.handler)) as client:
        yield client


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 12, 4, 12, 0, 0))


@pytest.fixture
def _restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
