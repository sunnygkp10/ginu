"""0002 — write the declared settings defaults into an existing vault.

`vori/storage/defaults.py` says what the defaults are; a fresh vault gets
them in its skeleton. This brings an existing vault level, so the file on
disk shows the same answers the readers give.

Additive and idempotent by construction: `defaults.merged()` puts the
declared values under the document's own, so nothing already written is
touched and running it twice writes the same bytes.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .. import defaults

REL = "settings/settings.yaml"


def up(vault_path: Path) -> None:
    path = vault_path / REL
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    # A settings file that will not parse is left exactly as it is. A
    # migration's job is to change a shape, not to decide that someone's
    # unparseable YAML should be replaced by defaults — that would destroy
    # the only copy of whatever they were half-way through writing.
    except yaml.YAMLError:
        return
    if not isinstance(data, dict):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(defaults.merged(data), sort_keys=False),
                    encoding="utf-8")
