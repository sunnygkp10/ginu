#!/usr/bin/env python3
"""mem/sessions-query — memory.sessions, the read half of session summaries.

`vori/session_summary.py` writes one line per session; nothing exposed it
to a caller until this query. Guards:

  - happy path: rows come back with a stable shape — session, text,
    started, at, turns, user_turns, project — regardless of which
    optional fields the source row carried
  - order matches `summaries()`: oldest first, `n` keeps the most recent
  - `n=0` is refused rather than forwarded — `summaries(n=0, ...)` treats
    a falsy `n` as "no limit", which is exactly the unbounded read the
    query must not allow through
  - a huge `n` and a huge `days` are refused, not silently clamped
  - `days` windows by day *file*, not by calendar gap: with few files a
    sparse old entry still shows through; once more day-files exist than
    the window, the default cuts it off, and widening `days` reaches it
  - no summaries at all → `{"sessions": [], "has_more": False}`, not an error

Run:  python scripts/test_memory_sessions_query.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import handlers as h
from vori.memory.system import MemorySystem
from vori.state.registry import HandlerError, Registry
from vori.storage import sessions as session_log

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 8))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, hash(tok) % 8] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def expect_error(fn, code):
    try:
        fn()
        return False
    except HandlerError as e:
        return e.code == code


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        script = {"verdict": "new"}
        sys_ = MemorySystem.boot(model=lambda p: json.dumps(script),
                                 encoder=BagOfWords(), model_name="fake",
                                 skip_lock=True)
        reg = Registry()
        h.register(reg, sys_)

        print("no summaries at all")
        empty = reg.run_query("memory.sessions", {})
        check("empty, not an error", empty == {"sessions": [], "has_more": False, "total": 0}, str(empty))

        print("the happy path")
        now = datetime.now(timezone.utc)
        session_log.record_summary(
            "s-full", "Sorted out the relay's credential handling.",
            started="2026-09-22T01:00:00Z", turns=8, user_turns=4,
            project="vori", when=now)
        out = reg.run_query("memory.sessions", {})
        check("one session back", len(out["sessions"]) == 1, str(out))
        row = out["sessions"][0]
        check("shape is exactly the wire contract",
              set(row) == {"session", "text", "started", "at",
                          "turns", "user_turns", "project",
                          "has_handover"}, str(row))
        check("no handover written -> has_handover is false",
              row["has_handover"] is False, str(row))
        check("session id", row["session"] == "s-full")
        check("summary text", "credential" in row["text"])
        check("started carries the explicit UTC offset",
              row["started"] == "2026-09-22T01:00:00Z")
        check("at carries the explicit UTC offset too",
              row["at"].endswith("Z") and row["at"] != "")
        check("counts", row["turns"] == 8 and row["user_turns"] == 4)
        check("project", row["project"] == "vori")

        print("optional fields are defaulted, not omitted")
        session_log.record_summary("s-bare", "Just said hello.", when=now)
        bare = next(r for r in reg.run_query("memory.sessions", {})["sessions"]
                    if r["session"] == "s-bare")
        check("missing started defaults to empty, not absent",
              "started" in bare and bare["started"] == "", str(bare))
        check("missing counts default to 0",
              bare["turns"] == 0 and bare["user_turns"] == 0, str(bare))
        check("missing project defaults to empty string",
              bare["project"] == "", str(bare))

        print("n=0 is refused, not forwarded as unlimited")
        check("n=0 -> invalid", expect_error(
            lambda: reg.run_query("memory.sessions", {"n": 0}), "invalid"))

        print("a huge n is refused")
        check("n=100000 -> invalid", expect_error(
            lambda: reg.run_query("memory.sessions", {"n": 100000}), "invalid"))

        print("days is bounded the same way")
        check("days=0 -> invalid", expect_error(
            lambda: reg.run_query("memory.sessions", {"days": 0}), "invalid"))
        check("days=10000 -> invalid", expect_error(
            lambda: reg.run_query("memory.sessions", {"days": 10000}), "invalid"))

        print("n keeps the most recent, oldest of those first")
        for sid in ("s-1", "s-2", "s-3"):
            session_log.record_summary(sid, f"about {sid}", when=now)
        got = [r["session"] for r in
              reg.run_query("memory.sessions", {"n": 2})["sessions"]]
        check("last two, in order", got[-2:] == got and got == ["s-2", "s-3"],
              str(got))

        print("days windows by day *file*, not by calendar gap")
        # `summaries()` takes the last `days` day-files that exist
        # (storage/sessions.py `_day_files()[-days:]`), not "written in
        # the last N calendar days". A lone file from 10 days ago, with
        # nothing in between, is still within the last two day-files that
        # exist — so it shows up even at days=7. Only once there are more
        # than 7 *distinct* day-files does the window actually cut one off.
        old = now - timedelta(days=10)
        session_log.record_summary("s-old", "ten days ago", when=old)
        sparse = [r["session"] for r in
                 reg.run_query("memory.sessions", {"n": 50})["sessions"]]
        check("a sparse 10-day-old file isn't cut by days=7 (only 2 files exist)",
              "s-old" in sparse, str(sparse))

        for k in range(1, 9):
            session_log.record_summary(f"s-fill-{k}", f"filler day {k}",
                                       when=now - timedelta(days=k))
        dense_default = [r["session"] for r in
                        reg.run_query("memory.sessions", {"n": 50})["sessions"]]
        check("once 10+ distinct day-files exist, default days=7 cuts off s-old",
              "s-old" not in dense_default, str(dense_default))
        dense_widened = [r["session"] for r in
                        reg.run_query("memory.sessions", {"n": 50, "days": 30})["sessions"]]
        check("days=30 reaches back in and includes it",
              "s-old" in dense_widened, str(dense_widened))

        print("handover notes (job 1)")
        session_log.record_summary("s-handover", "Rebuilt the process.", when=now)
        rich_note = "## Tier one\n\nVerbatim exchange.\n\n## Tier two\n\ncompressed."
        session_log.record_handover("s-handover", rich_note, when=now)
        rows = reg.run_query("memory.sessions", {})["sessions"]
        with_note = next(r for r in rows if r["session"] == "s-handover")
        without_note = next(r for r in rows if r["session"] == "s-bare")
        check("the session with a handover says so",
              with_note["has_handover"] is True, str(with_note))
        check("a session with no handover does not",
              without_note["has_handover"] is False, str(without_note))

        got = reg.run_query("memory.session.handover", {"session": "s-handover"})
        check("handover text is retrievable",
              got["text"] == rich_note, got["text"])
        check("internal structure (headings, blank lines) is NOT collapsed "
              "to one line — this is prose, not a turn",
              "\n\n" in got["text"] and "## Tier one" in got["text"],
              got["text"])

        print("a session with no handover -> not_found, not an empty string")
        check("no handover on s-bare -> not_found", expect_error(
            lambda: reg.run_query("memory.session.handover", {"session": "s-bare"}),
            "not_found"))
        check("an unknown session id -> not_found, not a crash", expect_error(
            lambda: reg.run_query("memory.session.handover", {"session": "nope"}),
            "not_found"))

        print("an oversized handover is actually clamped, not obeyed")
        huge = "x" * (session_log.MAX_HANDOVER_CHARS + 5000)
        session_log.record_handover("s-huge-handover", huge, when=now)
        clamped = session_log.handover_for("s-huge-handover")
        check("stored text never exceeds the cap",
              len(clamped["text"]) <= session_log.MAX_HANDOVER_CHARS,
              f"len={len(clamped['text'])}")
        check("the cap actually bit — this run's input was over it",
              len(clamped["text"]) < len(huge), f"len={len(clamped['text'])}")

        print("offset pages back through the window; only one page is returned")
        full = reg.run_query("memory.sessions", {"n": 100, "days": 30})
        everyone = [r["session"] for r in full["sessions"]]
        total = full["total"]
        check("total counts the whole window", total == len(everyone), f"{total} vs {len(everyone)}")
        p1 = reg.run_query("memory.sessions", {"n": 2, "offset": 0, "days": 30})
        p2 = reg.run_query("memory.sessions", {"n": 2, "offset": 2, "days": 30})
        check("page 1 is the newest two", [r["session"] for r in p1["sessions"]] == everyone[-2:])
        check("page 2 is the two before them, no overlap",
              [r["session"] for r in p2["sessions"]] == everyone[-4:-2])
        check("only the page leaves the server", len(p1["sessions"]) == 2 and len(p2["sessions"]) == 2)
        check("total is the same on every page", p1["total"] == p2["total"] == total)
        last = reg.run_query("memory.sessions", {"n": 2, "offset": total - 1, "days": 30})
        check("the last page is the oldest session and reports no more",
              [r["session"] for r in last["sessions"]] == everyone[:1] and last["has_more"] is False)
        past = reg.run_query("memory.sessions", {"n": 2, "offset": total + 10, "days": 30})
        check("an offset past the end is an empty page, not an error", past["sessions"] == [])
        check("a negative offset is refused", expect_error(
            lambda: reg.run_query("memory.sessions", {"offset": -1}), "invalid"))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
