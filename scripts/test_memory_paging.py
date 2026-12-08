#!/usr/bin/env python3
"""memory screen scale fix — server-side paging for a vault with 1000+
notes (task: memorypage).

Guards:
  - memory.tree with `topic` filters to that topic (prefix match, active
    notes only), pages with `limit`/`cursor`, and reports `has_more`
    honestly at the boundary
  - memory.tree with `topic` unset stays the old unbounded shape (no
    `has_more`) — Data.tsx's revert-size count and the older scripts
    depend on that
  - an unknown topic refuses rather than silently returning nothing
  - memory.topics counts only active notes, per topic, and answers the
    liveness line's two aggregates without a full-tree read
  - memory.recent is the default view's own small, bounded query
  - memory.note carries import_peers so the note pane never needs a
    full-tree fetch to size a revert
  - memory.sessions and dreamer.passes report has_more honestly too

Run:  .venv/bin/python scripts/test_memory_paging.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zlib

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


def expect_error(fn, code):
    try:
        fn()
        return False
    except HandlerError as e:
        return e.code == code


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        script = {"verdict": "new"}
        sys_ = MemorySystem.boot(model=lambda p: json.dumps(script),
                                 encoder=BagOfWords(), model_name="fake",
                                 skip_lock=True)
        reg = Registry()
        h.register(reg, sys_)

        print("seed 25 decisions + 3 about-me")
        for i in range(25):
            reg.run_command("memory.remember", {
                "scope": "decisions", "title": f"Decision {i:02d}",
                "body": f"Decision body {i}."})
        for i in range(3):
            reg.run_command("memory.remember", {
                "scope": "about-me", "title": f"About {i}",
                "body": f"Fact {i}."})

        print("memory.tree — topic paging")
        page1 = reg.run_query("memory.tree", {"topic": "decisions", "limit": 10})
        check("page 1 has 10", len(page1["entries"]) == 10, str(len(page1["entries"])))
        check("page 1 has_more", page1["has_more"] is True)
        check("page 1 carries a cursor", bool(page1["cursor"]))
        check("only decisions came back", all(e["scope"] == "decisions" for e in page1["entries"]))

        page2 = reg.run_query("memory.tree", {
            "topic": "decisions", "limit": 10, "cursor": page1["cursor"]})
        check("page 2 has 10", len(page2["entries"]) == 10, str(len(page2["entries"])))
        check("page 2 has_more", page2["has_more"] is True)
        ids1 = {e["id"] for e in page1["entries"]}
        ids2 = {e["id"] for e in page2["entries"]}
        check("no overlap between pages", not (ids1 & ids2), str(ids1 & ids2))

        page3 = reg.run_query("memory.tree", {
            "topic": "decisions", "limit": 10, "cursor": page2["cursor"]})
        check("page 3 has the remaining 5", len(page3["entries"]) == 5, str(len(page3["entries"])))
        check("page 3 is the end", page3["has_more"] is False)
        check("page 3 carries no cursor", page3["cursor"] is None)

        check("about-me topic is untouched by the decisions pages",
              len(reg.run_query("memory.tree", {"topic": "about-me", "limit": 20})["entries"]) == 3)

        print("memory.tree — unknown topic refuses")
        check("unknown topic → invalid", expect_error(
            lambda: reg.run_query("memory.tree", {"topic": "nonsense"}), "invalid"))

        print("memory.tree — topic omitted keeps the old unbounded shape")
        full = reg.run_query("memory.tree", {})
        check("no topic → every note, no has_more",
              len(full["entries"]) == 28 and "has_more" not in full, str(full.keys()))

        print("memory.topics")
        topics = reg.run_query("memory.topics", {})
        by_topic = {t["topic"]: t["count"] for t in topics["topics"]}
        check("decisions counted", by_topic.get("decisions") == 25, str(by_topic))
        check("about-me counted", by_topic.get("about-me") == 3, str(by_topic))
        check("empty topics still present at zero",
              by_topic.get("conventions") == 0 and by_topic.get("products") == 0
              and by_topic.get("projects") == 0, str(by_topic))
        check("added this week counts everything just written",
              topics["added_this_week"] == 28, str(topics["added_this_week"]))
        check("last_confirmed is set", bool(topics["last_confirmed"]))

        forgotten_id = reg.run_query("memory.tree", {"topic": "about-me"})["entries"][0]["id"]
        reg.run_command("memory.forget", {"id": forgotten_id})
        topics_after = reg.run_query("memory.topics", {})
        after_by_topic = {t["topic"]: t["count"] for t in topics_after["topics"]}
        check("forgotten note drops off the count", after_by_topic["about-me"] == 2,
              str(after_by_topic))

        print("memory.tree — a cursor that no longer resolves refuses")
        gone = reg.run_query("memory.tree", {"topic": "about-me", "limit": 1})["cursor"]
        check("about-me page 1 carries a cursor to forget", bool(gone))
        reg.run_command("memory.forget", {"id": gone})
        check("cursor of a forgotten note refuses, never restarts at the top",
              expect_error(lambda: reg.run_query("memory.tree", {
                  "topic": "about-me", "limit": 1, "cursor": gone}), "invalid"))
        check("a made-up cursor refuses too",
              expect_error(lambda: reg.run_query("memory.tree", {
                  "topic": "about-me", "limit": 1, "cursor": "nope"}), "invalid"))

        print("memory.tree topic — total")
        check("a topic page reports the topic's whole count",
              reg.run_query("memory.tree", {"topic": "decisions", "limit": 2})["total"]
              == reg.run_query("memory.topics", {})["topics"][2]["count"])

        print("memory.recent")
        recent = reg.run_query("memory.recent", {"limit": 5})
        check("recent is bounded", len(recent["entries"]) == 5, str(len(recent["entries"])))
        stamps = [e["last_confirmed"] or e["created"] for e in recent["entries"]]
        check("recent is newest first", stamps == sorted(stamps, reverse=True), str(stamps))

        print("memory.recent — offset pages, total counts")
        r_all = reg.run_query("memory.recent", {"limit": 100})
        r_total = r_all["total"]
        check("total counts every active note", r_total == len(r_all["entries"]), str(r_total))
        pg1 = reg.run_query("memory.recent", {"limit": 3, "offset": 0})
        pg2 = reg.run_query("memory.recent", {"limit": 3, "offset": 3})
        ids_all = [e["id"] for e in r_all["entries"]]
        check("page 1 is the newest three", [e["id"] for e in pg1["entries"]] == ids_all[:3])
        check("page 2 follows with no overlap or gap", [e["id"] for e in pg2["entries"]] == ids_all[3:6])
        check("total rides every page", pg1["total"] == pg2["total"] == r_total)
        check("offset past the end is an empty page",
              reg.run_query("memory.recent", {"limit": 3, "offset": r_total + 5})["entries"] == [])
        check("a negative offset refuses", expect_error(
            lambda: reg.run_query("memory.recent", {"offset": -1}), "invalid"))

        print("memory.note — import_peers")
        any_id = reg.run_query("memory.tree", {"topic": "decisions", "limit": 1})["entries"][0]["id"]
        note = reg.run_query("memory.note", {"id": any_id})
        check("a plain note has no import peers", note["import_peers"] == 0, str(note))

        print("memory.sessions — has_more")
        for i in range(5):
            session_log.record_summary(f"s{i}", f"session {i} summary",
                                       started=f"2026-09-2{i}T00:00:00Z")
        few = reg.run_query("memory.sessions", {"n": 3, "days": 7})
        check("n=3 of 5 reports has_more", few["has_more"] is True, str(few))
        check("n=3 returns exactly 3", len(few["sessions"]) == 3, str(len(few["sessions"])))
        all_of_them = reg.run_query("memory.sessions", {"n": 10, "days": 7})
        check("n=10 of 5 reports no more", all_of_them["has_more"] is False, str(all_of_them))

        print("dreamer.passes — has_more")
        from vori.memory.dreamer.scope import PASS_LOG
        from vori.storage import logs
        for i in range(3):
            logs.append(PASS_LOG, {
                "id": f"pass_page_{i}", "started": "2026-01-01T00:00:00Z",
                "finished": "2026-01-01T00:00:01Z", "verdict": "routine",
                "counts": {}, "attention_items": [], "status": "ok"})
        passes = reg.run_query("dreamer.passes", {"limit": 2})
        check("limit=2 of 3+ reports has_more", passes["has_more"] is True, str(passes))
        check("cursor is the last row's id",
              passes["cursor"] == passes["passes"][-1]["id"], str(passes))
        check("passes report the whole log's total on every page",
              passes["total"] >= 3 and reg.run_query("dreamer.passes", {
                  "limit": 2, "before": passes["cursor"]})["total"] == passes["total"], str(passes))
        check("an unknown dreamer cursor refuses",
              expect_error(lambda: reg.run_query("dreamer.passes", {
                  "limit": 2, "before": "pass_gone"}), "invalid"))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
