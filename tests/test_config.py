from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from fealty.config import GoogleSettings, load_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_defaults_when_no_config_file(tmp_path: Path) -> None:
    s = load_settings(tmp_path / "nope.toml", env_file=tmp_path / "nope.env")
    assert s.server.host == "127.0.0.1"
    assert s.server.port == 8000
    assert s.config_file is None


def test_toml_values_are_loaded(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[server]\nport = 9123\n[logging]\nlevel = "DEBUG"\n', encoding="utf-8")
    s = load_settings(cfg, env_file=tmp_path / "nope.env")
    assert s.server.port == 9123
    assert s.logging.level == "DEBUG"
    assert s.config_file == cfg.resolve()


def test_env_var_overrides_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("[server]\nport = 9123\nhost = '127.0.0.1'\n", encoding="utf-8")
    monkeypatch.setenv("FEALTY_SERVER__PORT", "9999")
    s = load_settings(cfg, env_file=tmp_path / "nope.env")
    assert s.server.port == 9999
    # Other keys of the same section must survive the partial override.
    assert s.server.host == "127.0.0.1"


def test_dotenv_overrides_toml(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("[server]\nport = 9123\n", encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text("FEALTY_SERVER__PORT=9555\n", encoding="utf-8")
    assert load_settings(cfg, env_file=env).server.port == 9555


def test_invalid_value_is_rejected(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("[server]\nport = 70000\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_settings(cfg, env_file=tmp_path / "nope.env")


def test_config_file_from_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "other.toml"
    cfg.write_text("[server]\nport = 8111\n", encoding="utf-8")
    monkeypatch.setenv("FEALTY_CONFIG", str(cfg))
    assert load_settings(env_file=tmp_path / "nope.env").server.port == 8111


def test_repo_config_toml_is_valid() -> None:
    s = load_settings(REPO_ROOT / "config.toml", env_file=REPO_ROOT / "does-not-exist.env")
    assert s.server.host == "127.0.0.1"  # must stay local-only until we add access control


def test_your_own_google_project_takes_precedence_over_the_shared_one() -> None:
    shared = GoogleSettings(
        shared_client_id="shared.apps.googleusercontent.com",
        shared_client_secret="GOCSPX-shared",
        token_key=SecretStr("k"),
    )
    assert shared.uses_shared_project
    assert shared.is_configured
    assert shared.oauth_client == ("shared.apps.googleusercontent.com", "GOCSPX-shared")
    assert shared.login_expiry_days == 0  # the shared project is published

    own = shared.model_copy(
        update={"client_id": "mine.apps.googleusercontent.com", "client_secret": SecretStr("s")}
    )
    assert own.uses_own_project
    assert not own.uses_shared_project
    assert own.oauth_client == ("mine.apps.googleusercontent.com", "s")
    assert own.login_expiry_days == own.testing_token_days

    nothing = GoogleSettings(token_key=SecretStr("k"))
    assert not nothing.is_configured


def test_the_shared_client_comes_from_its_own_file(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[google]\nredirect_path = "/auth/callback"\n', encoding="utf-8")
    assert not load_settings(config, env_file=tmp_path / "x.env").google.uses_shared_project
    (tmp_path / "shared-client.toml").write_text(
        '[google]\nshared_client_id = "id.apps.googleusercontent.com"\n'
        'shared_client_secret = "GOCSPX-x"\nclient_id = "ignored"\n',
        encoding="utf-8",
    )
    google = load_settings(config, env_file=tmp_path / "x.env").google
    assert google.uses_shared_project
    assert google.oauth_client == ("id.apps.googleusercontent.com", "GOCSPX-x")
    assert google.client_id == ""  # only the shared values are read from that file


def test_the_shared_client_is_never_committed() -> None:
    # Regression: GitHub's push protection refused it in config.toml, even base64-encoded
    # (2026-12-09). It lives in a git-ignored file that releases include.
    repo = Path(__file__).resolve().parents[1]
    assert "shared_client_id" not in (repo / "config.toml").read_text(encoding="utf-8")
    assert "shared-client.toml" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
