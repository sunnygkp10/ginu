#!/usr/bin/env python3
"""`search.global`.

Guards (each one is red if the behaviour named is removed):
  - memory scope: literal, case-insensitive, AND over terms in any order,
    a quoted phrase must be contiguous; superseded and dead notes excluded
  - stage_files scope: reads projects/<slug>/<stage>.md; hit jumps to the
    project with ?open=<stage>; archived projects are included and marked
  - conversation_history: newest turns first, hit carries conv:seq as ref
  - task_history: closed task records, label/title/prompt/result
  - per-scope cap with the TRUE total; snippets <= 160 chars and every span
    is a real occurrence of a term in the snippet
  - a crafted query is never a path: every vault read is a rel this module
    built (no `..`), and a traversal-looking query finds nothing
  - budget: past the deadline a group says truncated and keeps its hits
  - the retrieval log is byte-identical before and after (a search is not a
    retrieval) and `recall()` is never called
  - unknown scope -> invalid; empty / one-char text -> empty groups, no error
  - one failing scope reports its own error and the others still answer
  - no network: socket connects fail the test

Run:  python scripts/test_search_global.py
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import zlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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


def raises(fn, code):
    from vori.state.registry import HandlerError
    try:
        fn()
        return False
    except HandlerError as e:
        return e.code == code


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import search as search_mod
        from vori import work as work_mod
        from vori.memory import handlers as h
        from vori.memory import retrieval_log
        from vori.memory import retrieve
        from vori.memory.system import MemorySystem
        from vori.state.registry import Registry
        from vori.storage import sessions as session_log

        script = {"verdict": "new"}
        system = MemorySystem.boot(model=lambda p: json.dumps(script), encoder=BagOfWords(),
                                   model_name="fake", skip_lock=True)
        system.store.ensure_current()
        reg = Registry()
        h.register(reg, system)

        def remember(scope, title, body):
            reg.run_command("memory.remember", {"scope": scope, "title": title, "body": body})

        print("seed")
        remember("about-me", "Lives in Valencia", "The user lives in Valencia, near the castle.")
        remember("decisions", "Use Postgres", "We chose Postgres over MySQL for the billing store.")
        remember("conventions", "Old rule", "Always deploy on Fridays.")
        remember("conventions", "Dead rule", "Never deploy on Fridays.")
        entries = {e["title"]: e for e in reg.run_query("memory.tree", {})["entries"]}
        for title, status in (("Old rule", "superseded"), ("Dead rule", "dead")):
            system.index.entries[entries[title]["path"]]["status"] = status

        work = work_mod.Work(vault=system.vault, writer=system.writer, index=system.index)
        ok, slug = work.project_create(name="Searchplan", product="", problem="Find things.")
        assert ok, slug
        ok, detail = work.section_write(scope=f"projects/{slug}", file="design.md",
                                        content="# Design\n\nThe index is built from a literal scan of every note.\n")
        assert ok, detail
        ok, slug2 = work.project_create(name="Old Effort", product="", problem="Done long ago.")
        assert ok, slug2
        work.section_write(scope=f"projects/{slug2}", file="research.md",
                           content="Research mentions a literal scan too.\n")
        ok, detail = work.project_status(slug=slug2, status="archived")
        assert ok, detail

        now = datetime.now(timezone.utc)
        for i, (who, text) in enumerate([
                ("user", "where is the billing migration"),
                ("vori", "The billing migration is half done; tokens next."),
                ("user", "thanks")]):
            session_log.record_turn(who, text, session="20261001-100000", conv="conv_abc", seq=i,
                                    when=now - timedelta(minutes=10 - i))
        session_log.record_turn("user", "an older billing question", session="20260920-090000",
                                conv="conv_old", seq=0, when=now - timedelta(days=11))

        rec = lambda **kw: SimpleNamespace(**{
            "label": "", "title": "", "prompt": "", "result": "", "run_id": "", "status": "finished",
            "terminal_at": 0, "done_at": 0, "spawned_at": 0, **kw})
        tasks = [rec(label="the auth one", title="Auth refactor", prompt="Move tokens to the new store",
                     result="tokens moved", run_id="auth@1", terminal_at=500),
                 rec(label="docs", prompt="Write the billing guide", run_id="docs@2", terminal_at=900)]
        pool = SimpleNamespace(store=SimpleNamespace(history_list=lambda: list(tasks)))
        search_mod.register(reg, system, work, pool=lambda: pool)

        def run(text, **kw):
            return reg.run_query("search.global", {"text": text, **kw})

        def group(res, scope):
            return next((g for g in res["groups"] if g["scope"] == scope), None)

        # ── no network, for the whole run ────────────────────────────────
        real_connect = socket.socket.connect
        def no_connect(self, *a, **k):
            raise AssertionError("search must not open a connection")
        socket.socket.connect = no_connect
        reads: list[str] = []
        real_read = system.vault.read
        system.vault.read = lambda rel: (reads.append(rel), real_read(rel))[1]
        recall_calls: list = []
        real_recall = retrieve.recall
        retrieve.recall = lambda *a, **k: (recall_calls.append(1), real_recall(*a, **k))[1]
        h.recall = retrieve.recall
        log_path = retrieval_log._path()
        before = log_path.read_bytes() if log_path.exists() else None

        try:
            print("memory")
            m = group(run("valencia"), "memory")
            check("a literal hit, case-insensitive", m["total"] == 1 and m["hits"][0]["title"] == "Lives in Valencia", str(m))
            check("hit jumps to the note by id", m["hits"][0]["jump"] == {"route": "/memory", "params": {"note": entries["Lives in Valencia"]["id"]}})
            check("AND over terms in any order", group(run("castle VALENCIA"), "memory")["total"] == 1)
            check("a missing term fails the AND", group(run("castle postgres"), "memory")["total"] == 0)
            check("a phrase must be contiguous", group(run('"near the castle"'), "memory")["total"] == 1
                  and group(run('"castle the near"'), "memory")["total"] == 0)
            check("a tag/title-only match still hits", group(run("postgres"), "memory")["total"] == 1)
            check("superseded and dead notes are excluded",
                  group(run("deploy fridays"), "memory")["total"] == 0)
            sn = m["hits"][0]
            check("spans point at the term in the snippet",
                  sn["spans"] and all(sn["snippet"][s:e].lower() == "valencia" for s, e in sn["spans"]), str(sn))

            print("stage files")
            s = group(run("literal scan"), "stage_files")
            refs = sorted(x["ref"] for x in s["hits"])
            check("both stage files found", refs == sorted([f"{slug}/design", f"{slug2}/research"]), str(refs))
            d = next(x for x in s["hits"] if x["ref"].endswith("/design"))
            o = next(x for x in s["hits"] if x["ref"].endswith("/research"))
            check("an archived project is included and marked", "archived" in o["detail"], str(o))
            check("jump opens the stage in its project",
                  d["jump"] == {"route": f"/work/projects/{slug}", "params": {"open": "design"}} and d["title"] == "Searchplan", str(d))

            print("conversation history")
            c = group(run("billing"), "conversation_history")
            check("every matching turn, newest first", c["total"] == 3 and c["hits"][0]["ref"] == "conv_abc:1", str([x["ref"] for x in c["hits"]]))
            check("who is named", c["hits"][0]["title"] == "Ginu" and c["hits"][1]["title"] == "you")
            check("an older conversation is reached (up to 30 days)", any(x["ref"] == "conv_old:0" for x in c["hits"]))
            check("jump carries session and seq", c["hits"][0]["jump"]["params"]["seq"] == "1"
                  and c["hits"][0]["jump"]["params"]["session"] == "20261001-100000", str(c["hits"][0]["jump"]))

            print("task history")
            t = group(run("tokens"), "task_history")
            check("a closed task matches on prompt/result", t["total"] == 1 and t["hits"][0]["title"] == "Auth refactor", str(t))
            check("label-only tasks title by label", group(run("billing guide"), "task_history")["hits"][0]["title"] == "docs")
            check("a run opens in the log overlay by its run id (one record, page-independent)",
                  t["hits"][0]["jump"] == {"route": "/agents", "params": {"log": "auth@1"}}, str(t["hits"][0]["jump"]))
            tasks.append(rec(label="remind me", prompt="call about billing", status="done", done_at=100))
            r2 = group(run("call about billing"), "task_history")
            check("a ticked reminder has no run: History by label",
                  r2["hits"][0]["jump"] == {"route": "/tasks", "params": {"tab": "history", "task": "remind me"}}, str(r2))
            tasks.pop()

            print("shape, caps and snippets")
            res = run("billing")
            check("groups come back in the fixed order",
                  [g["scope"] for g in res["groups"]] == ["conversation_history", "stage_files", "task_history", "memory"])
            capped = run("billing", per_scope=1, scopes=["conversation_history"])
            g = capped["groups"][0]
            check("cap keeps the true total", g["total"] == 3 and len(g["hits"]) == 1, str(g))
            remember("about-me", "Long one", ("padding " * 60) + "needle " + ("trailing " * 60))
            long_hit = group(run("needle"), "memory")["hits"][0]
            check("snippet is at most 160 chars", len(long_hit["snippet"]) <= 160, str(len(long_hit["snippet"])))
            check("snippet spans still land on the term",
                  long_hit["spans"] and all(long_hit["snippet"][s:e].lower() == "needle" for s, e in long_hit["spans"]), str(long_hit))
            check("only chosen scopes are searched", [g["scope"] for g in run("billing", scopes=["memory"])["groups"]] == ["memory"])

            print("refusals and degenerate input")
            check("unknown scope -> invalid", raises(lambda: run("x1", scopes=["nope"]), "invalid"))
            check("empty text -> no groups, no error", run("")["groups"] == [] and run("   ")["groups"] == [])
            check("one character -> no groups", run("a")["groups"] == [])

            print("a query is never a path")
            reads.clear()
            res = run("../../etc/passwd")
            check("traversal-looking text finds nothing", all(g["total"] == 0 for g in res["groups"]))
            res = run("..\\..\\windows")
            check("nor does a backslash form", all(g["total"] == 0 for g in res["groups"]))
            run("literal"); run("billing")
            check("every vault read is an index rel or a stage file", reads and all(".." not in r and not r.startswith("/") for r in reads), str(reads[:3]))

            print("budget")
            real_out = search_mod._Clock.out
            calls = {"n": 0}
            def out_after_two(self):
                calls["n"] += 1
                return calls["n"] > 2
            search_mod._Clock.out = out_after_two
            try:
                part = run("billing", scopes=["conversation_history"])["groups"][0]
            finally:
                search_mod._Clock.out = real_out
            check("past the deadline: truncated, partial hits kept", part["truncated"] is True and 0 < len(part["hits"]) < 3, str(part))
            check("budget 0 truncates immediately and does not raise", run("billing", budget_ms=0)["groups"][0]["truncated"] is True)
            check("within budget it is not truncated", run("billing")["groups"][0]["truncated"] is False)

            print("one failing scope does not take the others")
            tasks_before = pool.store.history_list
            pool.store.history_list = lambda: (_ for _ in ()).throw(RuntimeError("store down"))
            res = run("billing")
            pool.store.history_list = tasks_before
            check("the failing group carries its own error", "store down" in group(res, "task_history")["error"], str(group(res, "task_history")))
            check("the others still answer", group(res, "memory")["total"] >= 0 and group(res, "conversation_history")["total"] == 3)
            reg2 = Registry()
            search_mod.register(reg2, system, work, pool=lambda: None)
            g = reg2.run_query("search.global", {"text": "tokens", "scopes": ["task_history"]})["groups"][0]
            check("no pool yet: an error, not a crash", g["error"] and g["hits"] == [], str(g))
        finally:
            socket.socket.connect = real_connect
            retrieve.recall = real_recall
            h.recall = real_recall
            system.vault.read = real_read

        print("a search is not a retrieval")
        retrieval_log.flush()
        after = log_path.read_bytes() if log_path.exists() else None
        check("retrieval log byte-identical before and after", before == after)
        check("recall() was never called", not recall_calls)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
