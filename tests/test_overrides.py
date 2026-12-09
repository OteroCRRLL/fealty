from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from fealty import overrides
from fealty.config import Settings
from fealty.web.app import create_app
from tests.conftest import LOCAL


def test_parse_form_handles_percentages_and_commas() -> None:
    changes = overrides.parse_form(
        {"feed.size": "30", "feed.fresh_share": "25", "player.watched_threshold": "80,5"}
    )
    assert changes == {
        "feed": {"size": 30, "fresh_share": 0.25},
        "player": {"watched_threshold": 0.805},
        # An unticked checkbox is missing from the form: it means "off".
        "quota": {"always_show": False},
        "updates": {"check": False},
    }
    assert isinstance(changes["feed"]["size"], int)
    with pytest.raises(overrides.OverrideError) as exc:
        overrides.parse_form({"feed.size": "lots"})
    assert exc.value.errors == {"feed.size": "not a number"}


def test_save_applies_live_and_stores_only_changes(settings: Settings) -> None:
    defaults = settings.model_copy(deep=True)
    feed_section = settings.feed  # services keep a reference to this object
    overrides.save(settings, defaults, {"feed": {"size": 30, "fresh_share": 0.3}})
    assert feed_section.size == 30
    stored = json.loads(overrides.overrides_path(settings).read_text(encoding="utf-8"))
    assert stored == {"feed": {"size": 30}}  # fresh_share equals the default: not stored


def test_invalid_values_change_nothing(settings: Settings) -> None:
    defaults = settings.model_copy(deep=True)
    with pytest.raises(overrides.OverrideError) as exc:
        overrides.save(settings, defaults, {"feed": {"size": 0, "fresh_share": 0.5}})
    assert "feed.size" in exc.value.errors
    assert settings.feed.fresh_share == defaults.feed.fresh_share
    assert not overrides.overrides_path(settings).exists()
    with pytest.raises(overrides.OverrideError):
        overrides.save(settings, defaults, {"sync": {"rss_interval_minutes": 1}})


def test_saved_overrides_apply_at_startup(settings: Settings) -> None:
    path = overrides.overrides_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"guests": {"share": 0.2}}), encoding="utf-8")
    overrides.apply_saved(settings)
    assert settings.guests.share == 0.2


def test_broken_saved_file_is_ignored(settings: Settings) -> None:
    path = overrides.overrides_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    overrides.apply_saved(settings)
    path.write_text(json.dumps({"feed": {"size": -5}}), encoding="utf-8")
    overrides.apply_saved(settings)
    assert settings.feed.size == 24


def test_reset_goes_back_to_config(settings: Settings) -> None:
    defaults = settings.model_copy(deep=True)
    overrides.save(settings, defaults, {"feed": {"size": 30}})
    overrides.reset(settings, defaults)
    assert settings.feed.size == 24
    assert not overrides.overrides_path(settings).exists()


def test_settings_page_changes_the_feed(settings: Settings) -> None:
    app = create_app(settings, start_scheduler=False)
    with TestClient(app, base_url=LOCAL, follow_redirects=False) as client:
        page = client.get("/settings").text
        assert 'name="feed.size" value="24"' in page
        assert 'name="feed.fresh_share" value="30.0"' in page
        resp = client.post("/settings", data={"feed.size": "12", "guests.share": "0"})
        assert resp.headers["location"] == "/settings?notice=settings_saved"
        page = client.get("/settings?notice=settings_saved").text
        assert 'name="feed.size" value="12"' in page
        assert "(default 24)" in page
        assert settings.feed.size == 12
        bad = client.post("/settings", data={"feed.size": "0"})
        assert bad.status_code == 400
        assert "Nothing was saved" in bad.text
        assert settings.feed.size == 12
        client.post("/settings/reset")
        assert settings.feed.size == 24
