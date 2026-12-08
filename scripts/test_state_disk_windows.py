"""state/1 — a durable write must complete on Windows.
On Windows `os.open(<directory>)` raises PermissionError, so the directory
fsync after `os.replace` made every durable write raise after the file had
already landed (field bug, Surface ARM64: "continuity: fresh
(error: [Errno 13] Permission denied: ...\\.vori\\state)"). This simulates that.

    python scripts/test_state_disk_windows.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state import disk  # noqa: E402

FAILS: list[str] = []
_real_open = os.open


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _win_open(path, flags, *a, **k):
    if os.path.isdir(path):
        raise PermissionError(13, "Permission denied", str(path))
    return _real_open(path, flags, *a, **k)


def main() -> int:
    print("\n\033[1mdurable write on simulated Windows\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "state", "ref.json")
        raised = None
        with patch("os.name", "nt"), patch("os.open", _win_open):
            try:
                disk.write_json_atomic(target, {"v": 1}, durable=True)
                disk.write_text_atomic(target + ".txt", "hi\n", durable=True)
            except BaseException as e:  # noqa: BLE001
                raised = e
        check(raised is None, f"durable write does not raise ({raised!r})")
        check(os.path.exists(target) and json.load(open(target)) == {"v": 1},
              "the json content is correct")
        check(open(target + ".txt").read() == "hi\n", "the text content is correct")
        check(not [p for p in os.listdir(os.path.dirname(target)) if ".tmp" in p],
              "no tmp litter")

        # POSIX still fsyncs the directory (the open must be attempted).
        opened = []
        def _spy(path, flags, *a, **k):
            if os.path.isdir(path):
                opened.append(path)
            return _real_open(path, flags, *a, **k)
        with patch("os.open", _spy):
            disk.write_text_atomic(target + ".p", "x", durable=True)
        check(len(opened) == 1, "on POSIX the directory is still fsynced")

    n = 5
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
