"""Cache areas (storage spec §5): re-derivable data, deletable at any time
with no loss of truth. Every area carries a `manifest.json` so staleness
is detectable without inspecting contents.
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from . import paths


def path(name: str) -> Path:
    p = paths.cache(name)
    p.mkdir(parents=True, exist_ok=True)
    return p


def manifest(name: str) -> dict[str, Any] | None:
    try:
        return json.loads((paths.cache(name) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_manifest(name: str, *, built_from_head: str,
                   producer_version: str, **extra: Any) -> None:
    p = path(name)
    (p / "manifest.json").write_text(json.dumps({
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "built_from_head": built_from_head,
        "producer_version": producer_version,
        **extra,
    }, indent=1), encoding="utf-8")


def stale(name: str, *, head: str, producer_version: str,
          **inputs: Any) -> bool:
    """True when the area must be rebuilt: no manifest, a different vault
    head, a different producer, or any named input (e.g. embedding model)
    differing from what the manifest recorded."""
    m = manifest(name)
    if m is None:
        return True
    if m.get("built_from_head") != head or m.get("producer_version") != producer_version:
        return True
    return any(m.get(k) != v for k, v in inputs.items())


def invalidate(name: str) -> None:
    shutil.rmtree(paths.cache(name), ignore_errors=True)
