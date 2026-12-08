#!/usr/bin/env python3
"""A native crash leaves its Python traceback on disk, not only in a terminal.
SIGSEGV in `Pa_OpenStream`; `faulthandler` wrote to stderr and the
frame was lost with the scrollback. Hermetic: each case is a child Python with
a scratch `VORI_HOME` that imports `vori.__main__` and then deliberately
segfaults itself (`faulthandler._sigsegv()`). No device is touched; every
child is capped at 60 s.

  1. The crash writes `Segmentation fault` and a thread block to
     `$VORI_HOME/logs/faulthandler.log`.
  2. The next start echoes that to stderr and moves it aside.
  3. If the log cannot be opened, the trace still goes to stderr.

Run:  uv run scripts/test_faulthandler_file.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong or good)
        print(f"  {RED}✗{OFF} {wrong or good}")
    return bool(cond)


def child(home: str, code: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, VORI_HOME=home)
    return subprocess.run(
        [sys.executable, "-c",
         "import faulthandler, vori.__main__\n" + code],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def main() -> int:
    home = tempfile.mkdtemp(prefix="vori-fh-")
    log = Path(home) / "logs" / "faulthandler.log"

    print("1. a crash is written to the log file")
    r = child(home, "faulthandler._sigsegv()")
    check(r.returncode != 0, "the child died on the signal",
          f"child exited {r.returncode}")
    body = log.read_text() if log.exists() else ""
    check("Segmentation fault" in body, "the file says 'Segmentation fault'",
          f"file was {body[:200]!r}; stderr {r.stderr[-200:]!r}")
    check("thread" in body.lower() and "File " in body,
          "…and carries a thread block with Python frames", body[:300])

    print("2. the next start surfaces it and moves it aside")
    r = child(home, "print('alive')")
    check("alive" in r.stdout, "the second run started")
    check("Segmentation fault" in r.stderr,
          "the previous crash was echoed to stderr", r.stderr[-300:])
    prev = Path(home) / "logs" / "faulthandler.previous.log"
    check(prev.exists() and "Segmentation fault" in prev.read_text(),
          "…and kept as faulthandler.previous.log")
    check(not log.exists() or log.stat().st_size == 0,
          "…leaving the live log empty")

    print("3. an unopenable log falls back to stderr")
    home2 = tempfile.mkdtemp(prefix="vori-fh-")
    (Path(home2) / "logs").write_text("not a directory")   # mkdir will fail
    r = child(home2, "faulthandler._sigsegv()")
    check("Segmentation fault" in r.stderr,
          "the trace went to stderr", r.stderr[-300:])

    print()
    if _fails:
        print(f"{RED}FAILED{OFF}: {len(_fails)}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
