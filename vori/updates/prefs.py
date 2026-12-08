"""The one setting (updates-and-distribution §4.5, FR-9).

`settings.updates.auto_update`, boolean, **default false**, in the
vault's `settings/settings.yaml` — the same file and the same default as
`settings.extensions.auto_update` (`vori/extensions/update_apply.py:18-22`),
for the same reason: an update changes what the software does, and that is
not something to do to someone unasked.

The vault is outside the app bundle (§5.5), so an update cannot reset this
on its way in.

## The two states, so an implementer cannot soften them

- **on** — the update is fetched in the background and applied at the next
  restart of the app; the user is **informed after the fact, not asked**.
- **off** — the app asks. A yes fetches, installs and applies; a no, or no
  answer at all, fetches nothing and the indication stays where it is.

"No answer" is the default state of the chip: it sits there, nothing is
fetched, and that is the whole behaviour. **There is no timeout that turns
silence into consent** (FR-8).

## Why a module and not two lines in the act

The read has three callers (the act, the slice mirror at boot, and phase
4's idle-gated background fetch, which must not start a download the
person never asked for) and the write has one. Reading a YAML key in three
places is how a default drifts to `True` in one of them.
"""

from __future__ import annotations

from typing import Any, Mapping

import yaml

from ..storage import paths as storage_paths

#: Vault-relative, the one settings file every area's switches live in.
SETTINGS_PATH = "settings/settings.yaml"

#: The area key inside it. Sibling to `extensions`, not nested under it —
#: this is vori updating vori, not an extension moving.
AREA = "updates"

FIELD = "auto_update"


def _settings_path():
    return storage_paths.vault() / SETTINGS_PATH


def _read_settings() -> dict[str, Any]:
    try:
        data = yaml.safe_load(_settings_path().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def auto_update_enabled(settings: Mapping[str, Any] | None = None) -> bool:
    """`settings.updates.auto_update`, **default false**.

    A fresh vault writes `settings/settings.yaml` as `{}`
    (`vori/storage/vault.py:42`), so "absent" is the state a new install is
    in and it must read as off. Anything unreadable — a missing vault, a
    YAML syntax error someone introduced by hand — reads as off too: the
    failure mode of guessing wrong here is downloading and installing
    software nobody agreed to, so the guess is always no.

    `settings=` is a test seam, the same one `update_apply.global_auto_update`
    offers."""
    data = settings if settings is not None else _read_settings()
    area = data.get(AREA) if isinstance(data, Mapping) else None
    if not isinstance(area, Mapping):
        return False
    return bool(area.get(FIELD, False))


def set_auto_update(value: bool, *, writer, actor: str = "user") -> None:
    """Write the switch, through the vault writer and nothing else.

    Every vault edit goes through the writer so it is journalled and
    committed like any other; opening `settings.yaml` and rewriting it here
    would be the one edit the vault's history does not explain.

    Raises `RuntimeError` when there is no writer — a session whose vault
    never came up cannot persist a setting, and a switch that silently
    fails to stick is the same lie `send-to-finished-lies` records.
    """
    if writer is None:
        raise RuntimeError(
            "the setting cannot be written this session — the vault "
            "writer never came up")
    value = bool(value)
    data = _read_settings()
    area = dict(data.get(AREA) or {})
    area[FIELD] = value
    data[AREA] = area
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    writer.write_sync(
        [(SETTINGS_PATH, text)], actor=actor,
        reason=f"settings: {AREA}.{FIELD}",
        summary=f"settings: {AREA}.{FIELD} = {value!r}")


def mirror() -> bool:
    """Push the vault's answer onto the slice (§4.1's `auto_update`).

    Called once when the session wires the acts, and again after every
    write, so the switch the web layer renders is the file's value rather
    than the web layer's memory of its own last click. Returns what it
    mirrored."""
    from . import pen
    on = auto_update_enabled()
    pen.note_auto_update(on)
    return on
