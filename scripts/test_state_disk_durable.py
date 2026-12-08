"""state/1 T1 — durable atomic writes.

`durable=True` must fsync the temp file before the rename and fsync the
containing directory after it, so a durable write survives a crash at the
instant of the crash, not just a torn read. A non-durable write (the
default, and every existing caller) must cost no extra syscalls at all.

    python scripts/test_state_disk_durable.py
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


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mdurable atomic writes (state/1 T1)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "ref.json")

        # 1. default (non-durable) write: zero fsync calls, same as before
        with patch("os.fsync", wraps=os.fsync) as m:
            disk.write_text_atomic(target, "hello\n")
        check(m.call_count == 0, "a plain write calls os.fsync zero times")
        check(open(target).read() == "hello\n", "and still writes the content")

        # 2. durable=True: fsync the file, then fsync the directory — twice,
        # not once and not zero
        with patch("os.fsync", wraps=os.fsync) as m:
            disk.write_text_atomic(target, "world\n", durable=True)
        check(m.call_count == 2,
              f"a durable write calls os.fsync twice (got {m.call_count})")
        check(open(target).read() == "world\n",
              "and the durable write still lands the content")

        # 3. write_json_atomic passes durable through
        with patch("os.fsync", wraps=os.fsync) as m:
            disk.write_json_atomic(target, {"v": 2}, durable=True)
        check(m.call_count == 2,
              "write_json_atomic's durable= reaches the same two fsyncs")
        check(json.load(open(target)) == {"v": 2}, "and round-trips the json")

        # 4. no tmp litter either way
        litter = [p for p in os.listdir(td) if ".tmp" in p]
        check(not litter, f"no tmp litter after durable writes ({litter!r})")

    n = 5
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
