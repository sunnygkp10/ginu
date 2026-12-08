#!/usr/bin/env python3
"""mem/retrieval-log — which notes memory actually used, and when.

`recall()` returned hits and nobody wrote
down that it happened, and that history cannot be backfilled. Two fields
per note, machine-local, keyed by id.

Guards:
  - a retrieval counts, and counts again
  - the stamp and the count are per note, keyed by id and not by path —
    a note that is renamed keeps its history
  - a hit with no id is skipped, not keyed by something else
  - writes are throttled, and `flush()` is what makes the last one land
  - a broken store costs the turn nothing (never raises)

That the turn context calls this at all — and that `recall()` on its own
does not, so a page search never inflates the counts — is guarded in
scripts/test_memory_turn_context.py, where a real vault already exists.

Run:  python scripts/test_memory_retrieval_log.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import retrieval_log
from vori.memory.retrieve import Hit
from vori.storage import paths

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def hit(note_id: str, path: str = "memory/about-me/x.md") -> Hit:
    return Hit(path, {"id": note_id, "title": "x"}, 0.5)


def on_disk() -> dict:
    p = paths.memory_retrieval_json()
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        retrieval_log.reset_cache()

        print("counting")
        n = retrieval_log.record([hit("mem_A"), hit("mem_B")],
                                 at="2026-09-22T01:00:00Z", now=1000.0)
        check("both notes counted", n == 2, str(n))
        check("count is one", retrieval_log.get("mem_A")["retrievals"] == 1)
        check("stamp recorded",
              retrieval_log.get("mem_A")["last_retrieved"] == "2026-09-22T01:00:00Z")
        check("a note never retrieved reads as zero",
              retrieval_log.get("mem_ZZZ") ==
              {"last_retrieved": "", "retrievals": 0})

        retrieval_log.record([hit("mem_A")], at="2026-09-22T02:00:00Z",
                             now=1000.0 + retrieval_log.FLUSH_S * 2)
        check("counting again increments", retrieval_log.get("mem_A")["retrievals"] == 2)
        check("…and moves the stamp",
              retrieval_log.get("mem_A")["last_retrieved"] == "2026-09-22T02:00:00Z")
        check("the other note is untouched",
              retrieval_log.get("mem_B")["retrievals"] == 1)

        print("identity")
        # the same note, renamed: new path, same id
        retrieval_log.record([hit("mem_A", "memory/about-me/renamed.md")],
                             now=1e9)
        check("a rename does not split the history",
              retrieval_log.get("mem_A")["retrievals"] == 3)
        check("nothing is keyed by path",
              all(k.startswith("mem_") for k in on_disk()), str(on_disk().keys()))
        before = dict(retrieval_log.all_stats())
        check("a hit with no id is skipped",
              retrieval_log.record([Hit("memory/x.md", {"title": "no id"}, 0.1)]) == 0
              and retrieval_log.all_stats() == before)

        print("the throttle")
        retrieval_log.reset_cache()
        os.remove(paths.memory_retrieval_json())
        retrieval_log.record([hit("mem_C")], now=0.0)      # first write lands
        check("the first record is written", "mem_C" in on_disk(), str(on_disk()))
        retrieval_log.record([hit("mem_C")], now=0.1)      # inside the window
        check("a second inside the window is held",
              on_disk()["mem_C"]["retrievals"] == 1,
              str(on_disk()))
        check("…but is already true in memory",
              retrieval_log.get("mem_C")["retrievals"] == 2)
        retrieval_log.flush()
        check("flush lands it", on_disk()["mem_C"]["retrievals"] == 2,
              str(on_disk()))

        print("it survives a restart")
        retrieval_log.reset_cache()
        check("the count is read back",
              retrieval_log.get("mem_C")["retrievals"] == 2)

        print("never costs the turn")
        check("a garbage argument is silently zero",
              retrieval_log.record([object()]) == 0)
        check("an unwritable store does not raise",
              retrieval_log.record([hit("mem_D")], now=1e12) >= 0)

        os.environ.pop("VORI_HOME", None)
        retrieval_log.reset_cache()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
