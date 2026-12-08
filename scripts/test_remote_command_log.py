#!/usr/bin/env python3
"""Every remote command leaves a `command` row, whichever door it came by.
A Disconnect pressed on the Mac
never reached the controller and the log could not say so, because nothing
recorded which commands arrived. Each of open / extend / off / disconnect
now writes one `command` row: what, ok or not, the answer, how long.

Run:  uv run scripts/test_remote_command_log.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_remote_server import FakeServer  # noqa: E402
from test_remote_controller import _write_secret  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote import log as remote_log  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + (good if cond else wrong))
    if not cond:
        fails.append(wrong)


def rows(path: str, cmd: str) -> list[dict]:
    return [r for r in remote_log.read(path)
            if r.get("event") == "command" and r.get("cmd") == cmd]


def main() -> int:
    with tempfile.TemporaryDirectory() as td, FakeServer(secret="s").start() as srv:
        path = os.path.join(td, "remote-log.jsonl")
        was = CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG
        CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = path, True
        os.environ["VORI_REMOTE_LOG_PATH"] = path
        try:
            c = RemoteController(base_url=srv.base_url,
                                 secret_path=_write_secret(td, "s"))
            check(not rows(path, "extend"), "no rows yet", "rows before any command")
            c.extend(600)                       # nothing open: refused
            r = rows(path, "extend")
            check(len(r) == 1 and r[0]["ok"] is False,
                  "a refused extend is logged as ok=false", f"extend rows: {r}")
            c.open(2700)
            r = rows(path, "open")
            check(len(r) == 1 and r[0]["ok"] is True and r[0]["seconds"] == 2700
                  and "ms" in r[0], "open logged with outcome and duration",
                  f"open rows: {r}")
            c.extend(600)
            r = rows(path, "extend")
            check(len(r) == 2 and r[1]["ok"] is True,
                  "a good extend is logged as ok=true", f"extend rows: {r}")
            c.phone_disconnect()
            r = rows(path, "disconnect")
            check(len(r) == 1 and r[0]["ok"] is True and r[0]["message"] == "queued",
                  "disconnect logged as queued", f"disconnect rows: {r}")
            c.off()
            r = rows(path, "off")
            check(len(r) == 1 and "ms" in r[0], "off logged with outcome",
                  f"off rows: {r}")
            c.stop()
            c.wait_stopped()
        finally:
            CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = was
            os.environ.pop("VORI_REMOTE_LOG_PATH", None)
    print("\nFAILED" if fails else "\nall ok")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
