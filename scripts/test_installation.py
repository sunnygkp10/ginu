#!/usr/bin/env python3
"""The anonymous installation identifiers (backend identity design §4.1).

    python scripts/test_installation.py
"""
from __future__ import annotations

import base64
import inspect
import json
import os
import pathlib
import stat
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import installation  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def _encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def main() -> int:
    print("\n\033[1mthe installation identifiers\033[0m\n")

    check(not inspect.signature(installation.mint_installation).parameters,
          "the minting function takes no arguments")

    install_bytes = bytes(range(16))
    report_bytes = bytes(range(16, 32))
    draws: list[int] = []
    values = iter((install_bytes, report_bytes))

    def token_bytes(size: int) -> bytes:
        draws.append(size)
        return next(values)

    old_token_bytes = installation.secrets.token_bytes
    old_time_ns = installation.time.time_ns
    prior_home = os.environ.get("VORI_HOME")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            installation.secrets.token_bytes = token_bytes
            installation.time.time_ns = lambda: 1_757_900_000_123_456_789

            installation.mint_installation()

            target = pathlib.Path(tmp) / "install.json"
            check(target.exists(), "the record is written under the vori home")
            check(stat.S_IMODE(target.stat().st_mode) == 0o600,
                  "the record is owner-only",
                  oct(stat.S_IMODE(target.stat().st_mode)))
            record = json.loads(target.read_text())
            check(set(record) == {"v", "install_id", "report_key", "minted_at_ms"},
                  "the record contains only the four designed fields", str(record))
            check(record.get("v") == 1, "the schema version is 1")
            check(record.get("minted_at_ms") == 1_757_900_000_123,
                  "minted_at_ms is an integer Unix millisecond timestamp")
            check(record.get("install_id") == "i_" + _encoded(install_bytes),
                  "install_id comes from the first random draw")
            check(record.get("report_key") == "r_" + _encoded(report_bytes),
                  "report_key comes from a separate random draw")
            check(draws == [16, 16],
                  "exactly two independent 16-byte draws are made", str(draws))
            check("=" not in record.get("install_id", "")
                  and "=" not in record.get("report_key", ""),
                  "both identifiers use unpadded base64url")
    finally:
        installation.secrets.token_bytes = old_token_bytes
        installation.time.time_ns = old_time_ns
        if prior_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = prior_home

    total = 10
    print(f"\n  {total - len(FAILS)}/{total} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
