"""The theme choice — one setting on the install, not one per screen.

`settings.appearance.theme` in the vault's `settings/settings.yaml`, so it
survives restarts, app updates and renames (the vault sits outside the
bundle). The value is the id of a palette (`vori-light`), `system`, or
`system:<family>`: follow the device's own light/dark, in that theme
family. The ids belong to the web catalog, which this module does not
know; it refuses only what could not be an id at all.

The vault is the record and the `settings.appearance` slice field is the
mirror, so a change from any screen reaches every open one through the
ordinary slice push. Nothing stored reads as `None` — a first connection
keeps whatever default the screen already had.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from .storage import paths as storage_paths

SETTINGS_PATH = "settings/settings.yaml"
AREA = "appearance"
FIELD = "theme"

_ID = re.compile(r"^(system(:[a-z0-9][a-z0-9-]{0,63})?|[a-z0-9][a-z0-9-]{0,63})$")

_writer_get = None


def valid(theme: Any) -> bool:
    return isinstance(theme, str) and bool(_ID.match(theme))


def _read_settings() -> dict[str, Any]:
    try:
        data = yaml.safe_load(
            (storage_paths.vault() / SETTINGS_PATH).read_text(encoding="utf-8"))
    except Exception:       # noqa: BLE001 — a missing vault reads as nothing stored
        return {}
    return data if isinstance(data, dict) else {}


def stored_theme() -> str | None:
    area = _read_settings().get(AREA)
    theme = area.get(FIELD) if isinstance(area, dict) else None
    return theme if valid(theme) else None


def view() -> dict:
    return {"theme": stored_theme()}


def mirror() -> None:
    from .state import settingspen
    settingspen.note_appearance(view())


def set_theme(theme: str, *, writer) -> None:
    if writer is None:
        raise RuntimeError("the setting cannot be written this session — "
                           "the vault writer never came up")
    data = _read_settings()
    area = dict(data.get(AREA) or {})
    area[FIELD] = theme
    data[AREA] = area
    writer.write_sync(
        [(SETTINGS_PATH, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))],
        actor="user", reason=f"settings: {AREA}.{FIELD}",
        summary=f"settings: {AREA}.{FIELD} = {theme!r}")


def appearance_set_theme(params: dict | None = None) -> tuple[bool, str]:
    """`server.register_act`'s handler. Takes `theme`; refuses in words
    anything that could not be a palette id rather than storing it."""
    theme = (params or {}).get("theme")
    if not valid(theme):
        return False, "no valid theme — appearance_set_theme takes a palette id or 'system'"
    writer = _writer_get() if _writer_get is not None else None
    try:
        set_theme(theme, writer=writer)
    except Exception as e:  # noqa: BLE001 — stated, never swallowed
        mirror()
        return False, f"could not write the setting: {e}"
    mirror()
    return True, f"theme set to {theme}"


def register(server, *, writer_get=None) -> None:
    global _writer_get
    _writer_get = writer_get
    server.register_act("appearance_set_theme", appearance_set_theme)
    try:
        mirror()
    except Exception:       # noqa: BLE001 — no vault is still a session
        pass
