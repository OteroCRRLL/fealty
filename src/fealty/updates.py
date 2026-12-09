"""Update notices: is there a newer release on GitHub? And the "Update" button.

Only *releases* count (git tags like ``v0.2.0`` published on GitHub), not every change pushed
to the repository, so users only get versions the owner marked as ready.

The check is one anonymous request to GitHub's public API (no personal data; GitHub sees the IP
address, like any website). It can be turned off on the Settings page.

Updating runs the installer (``docs/install.ps1``) in its own window: it waits for Fealty to
close, downloads the release, keeps ``.env``, ``data`` and ``logs``, and starts Fealty again.
Only for copies installed with the installer, on Windows: a Git copy is updated with
``git pull``.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from fealty.clock import Clock

log = logging.getLogger(__name__)

RELEASES_API = "https://api.github.com/repos/{repo}/releases/latest"
# Generic client name: no personal details in requests (see the privacy policy).
USER_AGENT = "fealty-update-check"
INSTALLER = Path("docs") / "install.ps1"
# Seconds between answering the "Update" request and closing the app (lets the page load).
EXIT_DELAY_SECONDS = 1.5

KIND_INSTALLER = "installer"  # can update itself
KIND_GIT = "git"  # a Git clone: "git pull"
KIND_DOCKER = "docker"  # a container: pull or rebuild the image
KIND_OTHER = "other"  # not Windows, or files missing: download it again

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``"v1.2.3"`` or ``"1.2.3"`` -> (1, 2, 3). Anything else (pre-releases too) -> None."""
    match = _VERSION_RE.match(text.strip())
    if match is None:
        return None
    major, minor, patch = (int(g) for g in match.groups())
    return major, minor, patch


@dataclass(frozen=True)
class Release:
    tag: str
    url: str


@dataclass(frozen=True)
class UpdateStatus:
    current: str
    latest: Release | None
    checked_at: datetime | None
    error: str | None = None

    @property
    def available(self) -> bool:
        if self.latest is None:
            return False
        new, old = parse_version(self.latest.tag), parse_version(self.current)
        return new is not None and old is not None and new > old


def fetch_latest_release(http: httpx.Client, repo: str) -> Release | None:
    """The newest published release, or None if the repository has none yet."""
    resp = http.get(
        RELEASES_API.format(repo=repo),
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    if resp.status_code == httpx.codes.NOT_FOUND:
        return None
    resp.raise_for_status()
    body = resp.json()
    url = str(body["html_url"])
    if not url.startswith(f"https://github.com/{repo}/"):
        url = f"https://github.com/{repo}/releases"  # only ever link to the real release page
    return Release(tag=str(body["tag_name"]), url=url)


class UpdateChecker:
    """Remembers the last check (in memory: one request per start and per interval is fine)."""

    def __init__(
        self, http: httpx.Client, repo: str, current: str, interval: timedelta, clock: Clock
    ) -> None:
        self._http = http
        self._repo = repo
        self._interval = interval
        self._clock = clock
        self._lock = threading.Lock()
        self.status = UpdateStatus(current=current, latest=None, checked_at=None)

    def due(self) -> bool:
        checked = self.status.checked_at
        return checked is None or self._clock() - checked >= self._interval

    def check(self) -> UpdateStatus:
        with self._lock:
            now = self._clock()
            try:
                latest = fetch_latest_release(self._http, self._repo)
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                log.warning("update check failed", extra={"error": f"{type(exc).__name__}"})
                self.status = UpdateStatus(
                    self.status.current, self.status.latest, now, "GitHub could not be reached."
                )
                return self.status
            self.status = UpdateStatus(self.status.current, latest, now)
            log.info(
                "update check",
                extra={
                    "current": self.status.current,
                    "latest": latest.tag if latest else None,
                    "available": self.status.available,
                },
            )
            return self.status


# Set by the Dockerfile.
DOCKER_ENV = "FEALTY_IN_DOCKER"


def install_kind(root: Path) -> str:
    if os.environ.get(DOCKER_ENV):
        return KIND_DOCKER
    if (root / ".git").exists():
        return KIND_GIT
    if os.name == "nt" and (root / INSTALLER).is_file():
        return KIND_INSTALLER
    return KIND_OTHER


def launch_installer(root: Path, tag: str) -> None:
    """Run the installer in its own window. It waits until this app has closed."""
    env = {
        **os.environ,
        "FEALTY_INSTALL_DIR": str(root),
        "FEALTY_INSTALL_REF": tag,
        "FEALTY_INSTALL_WAIT": "1",
    }
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / INSTALLER),
        ],
        cwd=str(Path.home()),
        env=env,
        creationflags=flags,
        close_fds=True,
    )
    log.info("update started", extra={"tag": tag})


def exit_soon(delay: float = EXIT_DELAY_SECONDS) -> None:
    """Close the app shortly (after the current response), so the installer can replace it."""

    def _exit() -> None:
        log.info("app closing for update")
        logging.shutdown()
        os._exit(0)

    threading.Timer(delay, _exit).start()


UpdateLauncher = Callable[[Path, str], None]
