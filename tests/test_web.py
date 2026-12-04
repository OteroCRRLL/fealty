from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from mytube import db
from mytube.config import Settings
from mytube.logging_setup import setup_logging
from mytube.web.app import create_app


def test_health_reports_db_ok_and_baseline_revision(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        body = client.get("/health").json()
    assert body["db_ok"] is True
    assert body["db_revision"] == "0001_baseline"
    assert settings.database.path.is_file()


def test_index_page_renders(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "MyTube is running" in resp.text
    assert "0001_baseline" in resp.text


def test_startup_is_idempotent(settings: Settings) -> None:
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            assert client.get("/health").json()["db_ok"] is True
    assert db.current_revision(db.make_engine(settings.database.path)) == "0001_baseline"


@pytest.mark.usefixtures("_restore_root_logger")
def test_requests_are_logged(settings: Settings) -> None:
    setup_logging(settings.logging)
    with TestClient(create_app(settings)) as client:
        client.get("/health")
    for handler in logging.getLogger().handlers:
        handler.flush()
    lines = settings.logging.file_path.read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines]
    req = [e for e in entries if e["msg"] == "request" and e["path"] == "/health"]
    assert req
    assert req[0]["status"] == 200
    assert isinstance(req[0]["duration_ms"], float)
    assert any(e["msg"] == "app started" for e in entries)
