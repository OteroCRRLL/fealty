from __future__ import annotations

import json
import logging

import pytest

from mytube.config import Settings
from mytube.logging_setup import setup_logging

pytestmark = pytest.mark.usefixtures("_restore_root_logger")


def _read_lines(settings: Settings) -> list[dict[str, object]]:
    for handler in logging.getLogger().handlers:
        handler.flush()
    text = settings.logging.file_path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_writes_json_lines_with_extra_fields(settings: Settings) -> None:
    setup_logging(settings.logging)
    logging.getLogger("mytube.test").info("hello", extra={"units": 3, "endpoint": "x"})
    entry = _read_lines(settings)[-1]
    assert entry["msg"] == "hello"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "mytube.test"
    assert entry["units"] == 3
    assert entry["endpoint"] == "x"
    assert "ts" in entry


def test_exceptions_are_logged(settings: Settings) -> None:
    setup_logging(settings.logging)
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("mytube.test").exception("failed")
    entry = _read_lines(settings)[-1]
    assert "ValueError: boom" in str(entry["exc"])


def test_alembic_info_noise_is_silenced(settings: Settings) -> None:
    setup_logging(settings.logging)
    logging.getLogger("alembic.runtime.migration").info("Context impl SQLiteImpl.")
    assert all(e["msg"] != "Context impl SQLiteImpl." for e in _read_lines(settings))


def test_setup_twice_does_not_duplicate_lines(settings: Settings) -> None:
    setup_logging(settings.logging)
    setup_logging(settings.logging)
    logging.getLogger("mytube.test").info("once")
    assert [e["msg"] for e in _read_lines(settings)].count("once") == 1
