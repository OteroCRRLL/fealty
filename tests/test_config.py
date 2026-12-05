from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from fealty.config import load_settings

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
