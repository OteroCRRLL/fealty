from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine

from mytube import db


def test_alembic_config_accepts_percent_encoded_url() -> None:
    # Regression: a Windows path 'C:/...' is rendered by SQLAlchemy as 'C%3A/...', which
    # ConfigParser rejected with "invalid interpolation syntax".
    engine = create_engine("sqlite:///C%3A/Users/someone/data/test.db")
    cfg = db.alembic_config(engine)
    assert cfg.get_main_option("sqlalchemy.url") == "sqlite:///C%3A/Users/someone/data/test.db"


def test_upgrade_creates_db_and_reaches_baseline(tmp_path: Path) -> None:
    engine = db.make_engine(tmp_path / "nested" / "x.db")
    assert db.current_revision(engine) is None
    db.upgrade_to_head(engine)
    assert db.current_revision(engine) == "0001_baseline"
    assert db.is_reachable(engine)
