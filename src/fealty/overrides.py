"""Settings changed from the app's Settings page.

``config.toml`` keeps the defaults (and stays in git). Changes made on the page are saved to
``settings.json`` next to the database and applied on top of it, at startup and live.
Only the fields listed in ``EDITABLE`` can be changed this way.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from fealty.config import Settings

log = logging.getLogger(__name__)

OVERRIDES_FILE = "settings.json"


@dataclass(frozen=True)
class EditableField:
    section: str  # attribute of Settings: "feed", "guests", "player"
    key: str
    label: str
    help: str
    # Shown as a percentage on the page (stored as a 0-1 fraction).
    percent: bool = False
    integer: bool = False
    # A checkbox (on/off).
    boolean: bool = False


EDITABLE: tuple[EditableField, ...] = (
    EditableField("feed", "size", "Videos per feed", "How many cards a feed has.", integer=True),
    EditableField(
        "feed", "fresh_share", "New uploads", "Share of the feed for recent uploads.", percent=True
    ),
    EditableField(
        "feed", "fresh_days", "“Recent” means the last … days", "Window for new uploads."
    ),
    EditableField(
        "feed",
        "boost_weight",
        "Boost strength",
        "How much more a starred channel's new uploads weigh (1 = like the rest).",
    ),
    EditableField(
        "feed",
        "half_life_uploads",
        "Older videos fade after … uploads",
        "Within a channel, a video weighs half for every this many newer uploads. "
        "Lower = more recent videos.",
    ),
    EditableField(
        "feed",
        "explore_share",
        "Old gems",
        "Chance of picking any video of the channel, ignoring age.",
        percent=True,
    ),
    EditableField(
        "guests",
        "share",
        "Guest channels",
        "Share of the feed for channels you don't follow (0 = none).",
        percent=True,
    ),
    EditableField(
        "guests",
        "min_signals",
        "Recommendations needed",
        "How many creators you follow must recommend a guest.",
    ),
    EditableField(
        "player",
        "watched_threshold",
        "Watched after",
        "Share of a video you must play for it to count as watched.",
        percent=True,
    ),
    EditableField(
        "quota",
        "always_show",
        "Always show the quota",
        "Show YouTube's daily quota in the sidebar all the time, not only near the limit.",
        boolean=True,
    ),
    EditableField(
        "updates",
        "check",
        "Check for updates",
        "Once a day, ask GitHub whether a newer Fealty release exists. No personal data is sent.",
        boolean=True,
    ),
)


class OverrideError(ValueError):
    """Invalid values: ``errors`` maps "section.key" to a message."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(", ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def overrides_path(settings: Settings) -> Path:
    return settings.database.path.parent / OVERRIDES_FILE


def _section(settings: Settings, name: str) -> BaseModel:
    section = getattr(settings, name)
    assert isinstance(section, BaseModel)
    return section


def _validated(settings: Settings, changes: dict[str, dict[str, Any]]) -> dict[str, BaseModel]:
    """New section objects with ``changes`` applied, or OverrideError."""
    allowed = {(f.section, f.key) for f in EDITABLE}
    errors: dict[str, str] = {}
    result: dict[str, BaseModel] = {}
    for name, values in changes.items():
        unknown = [k for k in values if (name, k) not in allowed]
        for key in unknown:
            errors[f"{name}.{key}"] = "not editable"
        current = _section(settings, name)
        try:
            result[name] = type(current).model_validate({**current.model_dump(), **values})
        except ValidationError as exc:
            for err in exc.errors():
                key = ".".join(str(p) for p in err["loc"])
                errors[f"{name}.{key}"] = err["msg"]
    if errors:
        raise OverrideError(errors)
    return result


def _apply_live(settings: Settings, sections: dict[str, BaseModel]) -> None:
    """Copy new values into the existing section objects: services holding a reference to
    them see the change on their next feed, without a restart."""
    for name, new in sections.items():
        current = _section(settings, name)
        for key in type(new).model_fields:
            setattr(current, key, getattr(new, key))


def read_overrides(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        log.exception("could not read settings overrides; ignoring them", extra={"path": str(path)})
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


def apply_saved(settings: Settings) -> None:
    """At startup: apply the saved overrides. Invalid ones are logged and skipped."""
    saved = read_overrides(overrides_path(settings))
    try:
        _apply_live(settings, _validated(settings, saved))
    except OverrideError as exc:
        log.error("invalid saved settings ignored", extra={"errors": exc.errors})
        return
    if saved:
        log.info("settings overrides applied", extra={"overrides": saved})


def save(settings: Settings, defaults: Settings, changes: dict[str, dict[str, Any]]) -> None:
    """Validate, apply live and save. Values equal to the defaults are not stored, so a
    later change in config.toml still takes effect for them."""
    sections = _validated(settings, changes)
    _apply_live(settings, sections)
    stored: dict[str, dict[str, Any]] = {}
    for f in EDITABLE:
        value = getattr(_section(settings, f.section), f.key)
        if value != getattr(_section(defaults, f.section), f.key):
            stored.setdefault(f.section, {})[f.key] = value
    path = overrides_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(stored, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    log.info("settings saved", extra={"overrides": stored})


def reset(settings: Settings, defaults: Settings) -> None:
    """Back to config.toml: forget every override."""
    _apply_live(
        settings,
        {name: _section(defaults, name).model_copy() for name in {f.section for f in EDITABLE}},
    )
    overrides_path(settings).unlink(missing_ok=True)
    log.info("settings reset to config.toml")


def form_values(settings: Settings) -> list[tuple[EditableField, float | int | bool]]:
    """Current values as the page shows them (percentages as 0-100)."""
    rows: list[tuple[EditableField, float | int | bool]] = []
    for f in EDITABLE:
        value = getattr(_section(settings, f.section), f.key)
        rows.append((f, round(value * 100, 1) if f.percent else value))
    return rows


def parse_form(form: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Form fields named "section.key" -> changes. Bad numbers raise OverrideError."""
    changes: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for f in EDITABLE:
        raw = form.get(f"{f.section}.{f.key}")
        if f.boolean:
            # An unticked checkbox is simply missing from the form.
            changes.setdefault(f.section, {})[f.key] = raw is not None
            continue
        if raw is None or raw.strip() == "":
            continue
        try:
            number = float(raw.replace(",", "."))
        except ValueError:
            errors[f"{f.section}.{f.key}"] = "not a number"
            continue
        if f.percent:
            number /= 100
        value: float | int = int(number) if f.integer and number.is_integer() else number
        changes.setdefault(f.section, {})[f.key] = value
    if errors:
        raise OverrideError(errors)
    return changes
