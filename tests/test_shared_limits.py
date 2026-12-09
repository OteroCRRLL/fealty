"""The shared project's daily share, adjustable from Fealty's website."""

from __future__ import annotations

import httpx
import pytest
import respx
from pydantic import SecretStr

from fealty.config import Settings
from fealty.shared_limits import SharedLimits, parse_daily_share
from fealty.web.app import _daily_budget
from tests.conftest import FakeClock

URL = "https://example.test/limits.json"


@pytest.mark.parametrize(
    ("body", "share"),
    [
        ({"shared_daily_budget": 800}, 800),
        ({"shared_daily_budget": 10}, None),  # less than 50: a mistake
        ({"shared_daily_budget": 20_000}, None),  # more than Google gives
        ({"shared_daily_budget": "800"}, None),
        ({"shared_daily_budget": True}, None),
        ([800], None),
        ({}, None),
    ],
)
def test_parse_daily_share(body: object, share: int | None) -> None:
    assert parse_daily_share(body) == share


def test_check_keeps_the_last_good_value(
    http: httpx.Client, router: respx.Router, clock: FakeClock
) -> None:
    ok = httpx.Response(200, json={"shared_daily_budget": 600})
    route = router.get(URL).mock(return_value=ok)
    limits = SharedLimits(http, URL, 24, clock)
    assert limits.due()
    assert limits.check() == 600
    assert route.calls.last.request.headers["user-agent"] == "fealty-limits-check"
    assert not limits.due()
    clock.advance(hours=24)
    route.mock(return_value=httpx.Response(500))
    assert limits.check() == 600  # GitHub Pages down: keep it
    route.mock(return_value=httpx.Response(200, text="not json"))
    assert limits.check() == 600


def test_daily_budget_with_the_shared_project(settings: Settings) -> None:
    settings.quota.daily_budget = 8_000
    settings.quota.shared_daily_budget = 1_000
    assert _daily_budget(settings) == 8_000  # no shared project
    settings.google.shared_client_id = "id.apps.googleusercontent.com"
    settings.google.shared_client_secret = "s"
    assert _daily_budget(settings) == 1_000
    assert _daily_budget(settings, shared_share=600) == 600  # from Fealty's website
    assert _daily_budget(settings, shared_share=9_000) == 8_000  # never above your own
    settings.google.api_key = SecretStr("AIza-mine")
    assert _daily_budget(settings, shared_share=600) == 8_000  # your key, your quota
