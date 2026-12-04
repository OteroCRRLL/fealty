from __future__ import annotations

from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from mytube import db


def test_alembic_config_accepts_percent_encoded_url() -> None:
    # Regression: a Windows path 'C:/...' is rendered by SQLAlchemy as 'C%3A/...', which
    # ConfigParser rejected with "invalid interpolation syntax".
    engine = create_engine("sqlite:///C%3A/Users/someone/data/test.db")
    cfg = db.alembic_config(engine)
    assert cfg.get_main_option("sqlalchemy.url") == "sqlite:///C%3A/Users/someone/data/test.db"


def test_upgrade_creates_db_and_reaches_head(tmp_path: Path) -> None:
    engine = db.make_engine(tmp_path / "nested" / "x.db")
    assert db.current_revision(engine) is None
    db.upgrade_to_head(engine)
    head = ScriptDirectory.from_config(db.alembic_config(engine)).get_current_head()
    assert db.current_revision(engine) == head
    assert db.is_reachable(engine)
