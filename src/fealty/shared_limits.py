"""Limits of Fealty's shared Google project, adjustable from Fealty's website.

The 10,000 daily units of the shared project are for every PC that uses it. If they get tight
(or Google grants more), the owner edits ``docs/limits.json`` on GitHub Pages and every copy
picks the new daily share up within a day, without a new release.

Only copies using the shared project ask. The request is anonymous: no personal data is sent
(GitHub sees the IP address, like any website), the same as the update check. Whatever the file
says, a copy never goes above its own ``quota.daily_budget``; if the file can't be read, the
value from config.toml (``quota.shared_daily_budget``) stays.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import httpx

from fealty.clock import Clock

log = logging.getLogger(__name__)

# Generic client name: no personal details in requests (see the privacy policy).
USER_AGENT = "fealty-limits-check"
# A file saying less than this is a mistake, not a decision: ignore it.
MIN_DAILY_SHARE = 50
GOOGLE_DAILY_QUOTA = 10_000


def parse_daily_share(body: object) -> int | None:
    """``{"shared_daily_budget": 800}`` -> 800. Anything malformed or out of range -> None."""
    if not isinstance(body, dict):
        return None
    value = body.get("shared_daily_budget")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not MIN_DAILY_SHARE <= value <= GOOGLE_DAILY_QUOTA:
        return None
    return value


class SharedLimits:
    def __init__(self, http: httpx.Client, url: str, interval_hours: float, clock: Clock) -> None:
        self._http = http
        self._url = url
        self._interval = timedelta(hours=interval_hours)
        self._clock = clock
        self._checked_at: datetime | None = None
        self.daily_share: int | None = None  # None = not read yet, use config.toml

    def due(self) -> bool:
        return self._checked_at is None or self._clock() - self._checked_at >= self._interval

    def check(self) -> int | None:
        """Read the file. Keeps the last good value if it can't be read or makes no sense."""
        self._checked_at = self._clock()
        try:
            resp = self._http.get(self._url, headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
            share = parse_daily_share(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("shared limits check failed", extra={"error": str(exc)})
            return self.daily_share
        if share is None:
            log.warning("shared limits file ignored: no valid shared_daily_budget")
            return self.daily_share
        if share != self.daily_share:
            log.info("shared daily share", extra={"units": share})
        self.daily_share = share
        return share
