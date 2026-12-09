"""Docker keeps .env in the data volume: FEALTY_ENV_FILE says where it is."""

from __future__ import annotations

from pathlib import Path

import pytest

from fealty.config import load_settings

ROOT = Path(__file__).resolve().parents[1]


def test_env_file_location_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / "data" / ".env"
    env.parent.mkdir()
    env.write_text("FEALTY_SERVER__PORT=8123\n", encoding="utf-8")
    monkeypatch.setenv("FEALTY_ENV_FILE", str(env))
    settings = load_settings(ROOT / "config.toml")
    assert settings.env_path == env.resolve()
    assert settings.server.port == 8123


@pytest.mark.parametrize("host", ["0.0.0.0", "::"])
def test_login_returns_to_this_computer_when_listening_everywhere(host: str) -> None:
    """Regression (Docker): listening on every network (0.0.0.0) is not an address a browser
    can open, and Google only accepts 127.0.0.1 for desktop apps."""
    settings = load_settings(ROOT / "config.toml")
    settings.server.host = host
    settings.server.port = 8040
    assert settings.oauth_redirect_uri == "http://127.0.0.1:8040/auth/callback"
