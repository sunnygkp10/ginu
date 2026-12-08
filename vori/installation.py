"""The anonymous identifiers held in ``~/.vori/install.json``.

The file is deliberately minted only by an explicit call.  Importing this
module, and starting vori, create nothing; the statistics sender will call
``mint_installation`` on its first send.
"""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time

from .state.disk import write_json_atomic
from .storage import paths


_lock = threading.Lock()


def _random_id(prefix: str) -> str:
    encoded = base64.urlsafe_b64encode(secrets.token_bytes(16)).rstrip(b"=")
    return prefix + encoded.decode("ascii")


def mint_installation() -> None:
    """Mint both independent identifiers and write the owner-only record."""
    record = {
        "v": 1,
        "install_id": _random_id("i_"),
        "report_key": _random_id("r_"),
        "minted_at_ms": time.time_ns() // 1_000_000,
    }
    write_json_atomic(
        str(paths.home() / "install.json"), record, indent=None, mode=0o600
    )


def install_id() -> str:
    """Return the anonymous statistics id, minting the record on first send."""
    target = paths.home() / "install.json"
    with _lock:
        if not target.exists():
            mint_installation()
        record = json.loads(target.read_text(encoding="utf-8"))
    value = record.get("install_id")
    if not isinstance(value, str) or not value.startswith("i_"):
        raise ValueError("install.json has no valid install_id")
    return value


def reset_installation() -> None:
    """Forget the anonymous installation identity, if one exists."""
    (paths.home() / "install.json").unlink(missing_ok=True)
