from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from mytube.config import Settings, load_settings


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep tests away from the real config.toml, .env and environment overrides."""
    import os

    for key in list(os.environ):
        if key.startswith("MYTUBE_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    config = tmp_path / "config.toml"
    config.write_text(
        f"""
[database]
path = "{(tmp_path / "data" / "test.db").as_posix()}"

[logging]
dir = "{(tmp_path / "logs").as_posix()}"
level = "DEBUG"
""",
        encoding="utf-8",
    )
    return load_settings(config, env_file=tmp_path / "missing.env")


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
