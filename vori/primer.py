"""Where the janitor's per-workspace primer lives on disk.

Storage only — no detection, no generation. docs/worker-primer.md owns the
primer's shape (module map, boundaries, conventions) and the janitor owns
writing it. This is the shared contract both sides read and write through,
so the pieces that don't exist yet sit in one file from the start rather
than needing a migration when the janitor lands.
**The `vocabulary` key is gone** (Extensions decision 6): role
names live in the vault's six system agents, one source of truth, and
nothing reads a vocabulary from here any more. What `vori.roles` still
reads is `kind` — the janitor's classification of the workspace
("software", "content") — and only once, to choose the words a brand-new
vault's agents are created with.

Not in the vori source tree, per the design doc: it describes whatever
workspace vori happens to be pointed at, keyed by that workspace, and
rebuilds if deleted.
"""

from __future__ import annotations

import json
import os
import re

from .storage import paths

_DIR = str(paths.home() / "primers")


def _slug(workspace: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (workspace or "").lower()).strip("-")
    return s or "default"


def path_for(workspace: str) -> str:
    return os.path.join(_DIR, f"{_slug(workspace)}.json")


def load(workspace: str) -> dict | None:
    """The primer's raw data for this workspace, or None if the janitor
    hasn't touched it yet. A missing or unreadable file is treated the same
    as no primer at all — quiet."""
    try:
        with open(path_for(workspace), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save(workspace: str, data: dict) -> None:
    """Not called by anything yet — the janitor doesn't exist in code. Here
    so the write side of the contract is defined next to the read side."""
    os.makedirs(_DIR, exist_ok=True)
    path = path_for(workspace)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
