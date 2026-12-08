"""state/31 — the memory index: provenance, search, delete/add as events.

    python scripts/test_state_memmeta.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import memmeta, runtime  # noqa: E402
from vori.state.bus import MILESTONE  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe memory index (state/31)\033[0m\n")
    runtime.reset()
    memmeta.reset_for_tests()
    rt = runtime.get()
    events = []
    sub = rt.bus.subscribe("t", {MILESTONE}, events.append)

    with tempfile.TemporaryDirectory() as td:
        notes = os.path.join(td, "notes")
        primers = os.path.join(td, "primers")
        os.makedirs(notes)
        os.makedirs(primers)
        memmeta.NOTES_DIR = notes
        memmeta.PRIMERS_DIR = primers
        with open(os.path.join(notes, "session.md"), "w") as f:
            f.write("- 2026-08-21 00:27 — worker 'mobileui' blocked on: "
                    "Should I use the existing socket?\n"
                    "- 2026-08-20 23:41 — spawned worker 'backchannel'\n")
        with open(os.path.join(notes, "continuity.md"), "w") as f:
            f.write("You were mid-way through the auth refactor.\n")

        memmeta.reindex()
        sub.drain()
        data, _ = rt.snapshot("memory_meta")
        names = {f["name"]: f for f in data["files"]}
        check(set(names) == {"session.md", "continuity.md"},
              "the index enumerates the memory files")
        check(names["session.md"]["kind"] == "session note"
              and "one line per event" in names["session.md"]["provenance"]
              and names["session.md"]["lines"] == 2,
              "each entry carries kind, provenance, and line count")

        hits = memmeta.search("mobileui")
        check(len(hits) == 1 and hits[0]["line"] == 1
              and "blocked" in hits[0]["text"],
              "search finds the planted line with its position")
        check(memmeta.search("") == [], "an empty query returns nothing")

        ok, why = memmeta.delete_line("session.md", 1)
        sub.drain()
        check(ok and "mobileui" in why,
              "delete removes the line and says what it removed")
        check(any(e.kind == "memory_deleted" for e in events),
              "…and publishes the change as an event")
        check(memmeta.search("mobileui") == [],
              "the deleted line is gone from search")

        ok, _ = memmeta.add_line("session.md",
                                 "the user prefers diffs read hunk-by-hunk")
        sub.drain()
        check(ok and any(e.kind == "memory_added" for e in events)
              and memmeta.search("hunk-by-hunk"),
              "edit's second half (add) lands and publishes")

        ok, why = memmeta.delete_line("../../../etc/hosts", 1)
        check(not ok, "path traversal in a name is refused")
        ok, why = memmeta.delete_line("session.md", 99)
        check(not ok and "out of range" in why,
              "an out-of-range line fails honestly")

        # Two PNGs in the notes folder made `reindex` raise
        # UnicodeDecodeError at boot, which took down every browser act
        # wired after it — sign-in included, and so remote pairing.
        with open(os.path.join(notes, "shot.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe")
        try:
            memmeta.reindex()
            raised = None
        except Exception as e:      # noqa: BLE001 — the regression itself
            raised = e
        data, _ = rt.snapshot("memory_meta")
        check(raised is None
              and "shot.png" not in {f["name"] for f in data["files"]}
              and "session.md" in {f["name"] for f in data["files"]},
              "a binary file in the notes folder is skipped, not fatal")
        check(memmeta.search("hunk-by-hunk")
              and memmeta.read_file("shot.png") is None
              and not memmeta.delete_line("shot.png", 1)[0]
              and not memmeta.add_line("shot.png", "x")[0],
              "search, read, delete and add all step around a binary file")

    CFG.STATE_STORE = False
    runtime.reset()
    memmeta.reset_for_tests()
    n = 12
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
