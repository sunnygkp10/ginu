#!/usr/bin/env python3
"""mem/7 — the §9.6 queries/commands and the memory-meta payload.

Guards:
  - memory.tree lists frontmatter-only entries, scoped on request
  - memory.remember reconciles (duplicate touches, not a second file)
  - memory.note returns body + history with actor/reason from trailers
  - memory.confirm flips an assumption to fact (confirm-assumption)
  - memory.edit with a stale expected_hash → conflict (§12 test 10)
  - memory.forget removes and shields; unknown ids → not_found
  - memory.note.history walks the supersede chain both directions
  - dreamer.run acks running when a pass is live; dreamer.passes
    paginates; dreamer.pass carries readable changes, not raw diffs
  - build_meta: bounded counts, assumptions/unreconciled tallies,
    dreamer.recent ≤ 20, embedding status present
  - build_meta's dreamer.recent carries status/error (requirement 11):
    a failed pass reads as failed, not as nothing to do

Run:  .venv/bin/python scripts/test_memory_handlers.py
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

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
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
        # Hermetic: never read the machine's real ~/.claude.json (or other
        # vendors' configs) — boot reconciles MCP servers from them.
        _empty = os.path.join(tmp, "empty-claude.json")
        with open(_empty, "w") as _f:
            _f.write("{}")
        os.environ["VORI_CLAUDE_JSON"] = _empty
        for _k in ("VORI_CLAUDE_DESKTOP_CONFIG", "VORI_CURSOR_MCP_CONFIG",
                   "VORI_WINDSURF_MCP_CONFIG", "VORI_WORKDIR_MCP_JSON"):
            os.environ[_k] = _empty
        script = {"verdict": "new"}
        sys_ = MemorySystem.boot(model=lambda p: json.dumps(script),
                                 encoder=BagOfWords(), model_name="fake",
                                 skip_lock=True)
        sys_.store.ensure_current()
        reg = Registry()
        h.register(reg, sys_)

        print("remember + tree")
        r1 = reg.run_command("memory.remember", {
            "scope": "about-me", "title": "Lives in Valencia",
            "body": "The user lives in Valencia."})
        check("new lands", r1["verdict"] == "new")
        tree = reg.run_query("memory.tree", {})
        check("tree lists", len(tree["entries"]) == 1
              and tree["entries"][0]["title"] == "Lives in Valencia"
              and "body" not in tree["entries"][0])
        nid = tree["entries"][0]["id"]

        script = {"verdict": "duplicate", "target": nid}
        r2 = reg.run_command("memory.remember", {
            "scope": "about-me", "title": "User is in Valencia",
            "body": "Valencia resident."})
        check("duplicate touches", r2["verdict"] == "duplicate"
              and len(reg.run_query("memory.tree", {})["entries"]) == 1)

        print("note + history")
        note = reg.run_query("memory.note", {"id": nid})
        check("note body", "lives in Valencia" in note["body"])
        check("history has trailers", len(note["history"]) >= 2
              and any(x["reason"] == "memory-confirm" for x in note["history"])
              and all(x["actor"] for x in note["history"]), str(note["history"]))

        print("confirm an assumption")
        script = {"verdict": "new"}
        reg.run_command("memory.remember", {
            "scope": "about-me", "kind": "assumption",
            "title": "Probably a night owl", "body": "Inferred."})
        aid = next(e["id"] for e in reg.run_query("memory.tree", {})["entries"]
                   if e["note_kind"] == "assumption")
        rc = reg.run_command("memory.confirm", {"id": aid})
        check("assumption → fact", rc["kind"] == "fact")

        print("edit + conflict")
        note = reg.run_query("memory.note", {"id": nid})
        re1 = reg.run_command("memory.edit", {
            "id": nid, "body": "Edited body.\n",
            "expected_hash": note["content_hash"]})
        check("edit lands", "Edited body" in
              reg.run_query("memory.note", {"id": nid})["body"])
        check("stale hash → conflict", expect_error(
            lambda: reg.run_command("memory.edit", {
                "id": nid, "body": "clobber\n",
                "expected_hash": note["content_hash"]}), "conflict"))

        print("supersede chain")
        meta_id = nid
        script = {"verdict": "contradiction", "target": meta_id}
        r3 = reg.run_command("memory.remember", {
            "scope": "about-me", "title": "Moved to Malaga",
            "body": "Malaga now."})
        new_id = next(e["id"] for e in reg.run_query("memory.tree", {})["entries"]
                      if e["title"] == "Moved to Malaga")
        chain = reg.run_query("memory.note.history", {"id": new_id})["chain"]
        check("chain both directions", [c["id"] for c in chain] == [meta_id, new_id],
              str([c["id"] for c in chain]))

        print("forget")
        check("forget", "commit" in reg.run_command("memory.forget", {"id": new_id}))
        check("unknown → not_found", expect_error(
            lambda: reg.run_command("memory.forget", {"id": "mem_NOPE"}), "not_found"))

        print("dreamer")
        script = {"verdict": "new"}
        out = reg.run_command("dreamer.run", {})
        check("run starts or acks", out["status"] in ("started", "running"))
        import time
        for _ in range(50):
            if sys_.dreamer.status != "running":
                break
            time.sleep(0.1)
        passes = reg.run_query("dreamer.passes", {"limit": 5})["passes"]
        check("passes listed", len(passes) >= 1)
        detail = reg.run_query("dreamer.pass", {"id": passes[0]["id"]})
        check("pass detail has changes, not diffs",
              "changes" in detail and "diffs" not in detail and "proposals" in detail)
        if detail["changes"]:
            files = detail["changes"][0]["files"]
            check("a changed file carries readable prose, not a patch",
                  not files or ("@@" not in files[0]["body"] and "action" in files[0]))

        print("meta payload")
        meta = h.build_meta(sys_)
        check("counts bounded", isinstance(meta["counts"]["about-me"], int)
              and isinstance(meta["counts"]["projects"], dict))
        check("embedding present", meta["embedding"]["model"] == "fake"
              and meta["embedding"]["count"] >= 1)
        check("embedding.stale is a settled count",
              meta["embedding"]["stale"] == 0, str(meta["embedding"]))
        check("dreamer recent ≤ 20", len(meta["dreamer"]["recent"]) <= 20
              and meta["dreamer"]["status"] in ("idle", "running", "failed"))
        check("last_write shaped", set(meta["last_write"]) >= {"actor", "reason"},
              str(meta["last_write"]))

        print("memory.reindex (§8 step 5)")
        out = reg.run_command("memory.reindex", {})
        check("reindex acks immediately", out == {"status": "started"})
        check("idempotent — a second call is just as free", "started" ==
              reg.run_command("memory.reindex", {})["status"])
        for _ in range(50):
            if not sys_.store._lock.locked():
                break
            time.sleep(0.05)
        check("the background sweep leaves nothing stale",
              h.build_meta(sys_)["embedding"]["stale"] == 0)
        print("failed pass surfaces in recent (requirement 11)")
        from vori.memory.dreamer.scope import PASS_LOG
        from vori.storage import logs
        logs.append(PASS_LOG, {
            "id": "pass_deadbeef", "started": "2026-01-01T00:00:00Z",
            "finished": "2026-01-01T00:00:01Z", "verdict": "routine",
            "counts": {}, "attention_items": [], "status": "failed",
            "error": "RuntimeError: model timed out"})
        meta = h.build_meta(sys_)
        failed = meta["dreamer"]["recent"][0]
        check("failed pass keeps status", failed["status"] == "failed", str(failed))
        check("failed pass keeps error", failed["error"] == "RuntimeError: model timed out",
              str(failed))
        ok_row = next(p for p in meta["dreamer"]["recent"] if p["status"] == "ok")
        check("ok pass has no error", ok_row["error"] == "", str(ok_row))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
