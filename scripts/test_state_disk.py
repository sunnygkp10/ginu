"""state/1 — the atomic-write helper.

Concurrent writers must never produce a torn file, a failed write must leave
the old contents intact, and no tmp litter may survive either way.

    python scripts/test_state_disk.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state import disk  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1matomic writes (state/1)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        target = os.path.join(td, "slice.json")

        # 1. plain write round-trips
        disk.write_json_atomic(target, {"v": 1})
        check(json.load(open(target)) == {"v": 1}, "a write round-trips")
        check(oct(os.stat(target).st_mode & 0o777) == "0o600", "mode is 0600")

        # 2. forty concurrent writers, distinct payloads — the survivor is
        # one complete payload, never a splice of two
        def w(i: int) -> None:
            disk.write_json_atomic(target, {"writer": i, "pad": "x" * 4096})
        threads = [threading.Thread(target=w, args=(i,)) for i in range(40)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        final = json.load(open(target))
        check(final["writer"] in range(40) and len(final["pad"]) == 4096,
              "40 concurrent writers leave one complete payload, never a torn file")
        litter = [p for p in os.listdir(td) if ".tmp" in p]
        check(not litter, f"no tmp litter after the storm ({litter!r})")

        # 3. a write that dies mid-serialise leaves the old file intact
        class Bomb:
            pass
        try:
            disk.write_json_atomic(target, {"bad": Bomb()})
            check(False, "unserialisable payload raised")
        except TypeError:
            check(True, "unserialisable payload raised")
        check(json.load(open(target)) == final,
              "the failed write left the previous contents untouched")
        litter = [p for p in os.listdir(td) if ".tmp" in p]
        check(not litter, "and cleaned up its tmp file")

        # 4. text writer + nested dirs + expanduser path shape
        nested = os.path.join(td, "a", "b", "note.md")
        disk.write_text_atomic(nested, "hello\n")
        check(open(nested).read() == "hello\n", "text writer creates parent dirs")

    n = 8
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
