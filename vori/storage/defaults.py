"""Declared defaults for the vault's settings documents (ON-29, design §10.1).

Until now a fresh vault's `settings/settings.yaml` was the two characters
`{}` and every default lived in a `.get(key, fallback)` somewhere in the
reader. That is a default you cannot read, cannot audit, and cannot tell
apart from a value someone deliberately set. This module is the one place
the answer is written down.

Two rules keep it honest:

- **A declared default is the real default, never a new opinion.** Every
  value here is the value the existing reader already falls back to. The
  migration writes them into an existing vault, so a value that disagreed
  with its reader would silently change that vault's behaviour — which is
  the opposite of what declaring defaults is for.
- **`merged()` puts defaults *under* the data.** Anything the file says
  wins; the defaults only fill holes. A user who wrote `auto_update: true`
  keeps it.
"""
from __future__ import annotations

from typing import Any

import yaml

#: `vault/settings/settings.yaml`.
#:
#: `engine.platform` mirrors `vori/models.py`'s `DEFAULT_PLATFORM` (the
#: registry's first entry, which an absent or unknown id resolves to);
#: `engine.platforms` is the per-platform table `models.py` builds on
#: demand. `engine.worker` (dualstack) mirrors `models._worker_data`'s own
#: fallback — `override: False` is what makes inheriting the CLI platform
#: the real default, not a UI label over a copy of it. The `extensions`
#: block mirrors, in order:
#: `update_apply.global_auto_update` (off), `settings_updates
#: .auto_migrate_enabled` (**on** — the one place the two extension
#: switches deliberately differ), `update_check.DEFAULT_INTERVAL_S`, and
#: `update_check.SEEDED_KEY`, whose `False` is the marker's own starting
#: value and therefore changes nothing.
SETTINGS_DEFAULTS: dict[str, Any] = {
    "engine": {"platform": "claude", "platforms": {},
              "worker": {"override": False, "tiers": {}}},
    "extensions": {"auto_update": False, "auto_migrate": True,
                   "check_interval_s": 86400, "update_check_seeded": False},
    # `memory.dreamer_triggers_seeded` is the same shape as
    # `update_check_seeded` and for the same reason: the two dreamer
    # triggers are deletable, so their own files' presence cannot be the
    # "have we seeded" test. `False` is the marker's starting value and
    # therefore changes nothing (`vori/memory/dreamer/triggers.py`).
    #
    # `memory.cli_sources` is read by `vori/memory/dreamer/cli_sources.py`,
    # whose own fallback is exactly this: nothing allow-listed (so nothing
    # read), nothing walled off, and only Claude's model may see what the
    # other CLIs' files say. `memory.desk_source` is read by `desk_source.py`
    # and is on: the desk is vori's own store.
    "memory": {"dreamer_triggers_seeded": False,
               "cli_sources": {"allow": [], "never": [],
                               "providers": ["claude"]},
               "desk_source": {"enabled": True}},
}

#: `vault/permissions/baseline.yaml`. `PermissionsBaseline` is
#: `extra="allow"` with no required keys (`schema.py`), so `{}` *is* the
#: declared default — an empty baseline grants nothing, which is the
#: correct starting posture. Named here rather than left implicit so the
#: file's emptiness reads as a decision instead of an omission.
BASELINE_DEFAULTS: dict[str, Any] = {}


def settings_document() -> str:
    """The text a fresh vault's `settings/settings.yaml` is created with."""
    body = yaml.safe_dump(SETTINGS_DEFAULTS, sort_keys=False)
    return ("# Ginu settings — the declared defaults "
            "(vori/storage/defaults.py).\n"
            "# Edit freely: anything written here wins over the default.\n"
            f"{body}")


def merged(data: dict[str, Any] | None) -> dict[str, Any]:
    """`data` with `SETTINGS_DEFAULTS` filling every hole, recursively.

    Non-dict input reads as an empty document — the same shrug every
    reader already makes for a settings file that is a list or a string.
    """
    if not isinstance(data, dict):
        data = {}
    return _deep_merge(SETTINGS_DEFAULTS, data)


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out
