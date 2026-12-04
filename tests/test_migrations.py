from __future__ import annotations

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

import mytube.models  # noqa: F401 - registers tables
from mytube import db


def test_migrations_match_models(tmp_path: Path) -> None:
    """The schema built by migrations must equal the ORM models (no forgotten migration)."""
    engine = db.make_engine(tmp_path / "m.db")
    db.upgrade_to_head(engine)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), db.Base.metadata)
    assert diff == []


def test_downgrade_to_baseline_and_back(tmp_path: Path) -> None:
    from alembic import command

    engine = db.make_engine(tmp_path / "m.db")
    db.upgrade_to_head(engine)
    cfg = db.alembic_config(engine)
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0001_baseline")
    assert db.current_revision(engine) == "0001_baseline"
    db.upgrade_to_head(engine)
    assert db.current_revision(engine) == "0002_channels_auth_quota"
