#!/usr/bin/env python3
"""Desk pointers are point-in-time, linked, and resolve when the gap ships.

Guards (dreamer/desk_source.py):
  - a pointer never carries the note's body — only path, date and links
  - it is an `assumption` titled `As of <date>: …`, its thread open, its
    links in tags; a note naming no task/branch/box is flagged `unlinked`
  - an unresolved pointer recalls with its date; an unlinked one ages out
  - each resolution trigger, on its own, retires the pointer as an edit
    (status dead, thread closed, RESOLVED line with the evidence, reason
    `desk-pointer-resolved`) and never deletes it:
      merge  — a merge commit on main names the task branch
      fixed  — the note gained a `> **FIXED …` banner
      later  — a later note in the project supersedes it
      ticked — the linked task box is ticked (by line id, never by title)
  - and the refusal side of each: a branch merely cut from main, a box
    with the same title but another id, a note in another project naming
    it, a FIXED word in the body — none of them resolve anything

Run:  python scripts/test_dreamer_desk_pointers.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(ROOT))

FAILED = 0
SECRET = "the quokka cache evicts every 40 seconds under load"
LINE = "0123456789ab"
OTHER_LINE = "ba9876543210"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 512))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 512] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True,
                          env={**os.environ, **(env or {})}).stdout


def note(title: str, body: str, **fm: str) -> str:
    head = ""
    if fm:
        head = "---\n" + "".join(f"{k}: {v}\n" for k, v in fm.items()) + "---\n"
    return f"{head}# {title}\n\n{body}\n"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        os.environ["VORI_HOME"] = str(root / "vori")
        from vori import desk, tasks
        from vori.memory.dreamer import Dreamer
        from vori.memory.embeddings import EmbeddingStore
        from vori.memory.retrieve import recall, render_context
        from vori.storage import bootstrap, git as vgit
        from vori.storage.index import Index
        from vori.storage.schema import parse_frontmatter
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        d = Dreamer(vault=v, index=idx, writer=w, store=store,
                    model=lambda p: json.dumps({"verdict": "new", "reason": "x"}),
                    extractor=lambda records: [])

        def pointer(rel: str, *, status: str | None = None):
            rows = [(p, e) for p, e in idx.list(kind="memory",
                                                source_ref=f"desk:{rel}")
                    if status is None or e.get("status") == status]
            return rows[-1] if rows else (None, None)

        def resolved(rel: str) -> tuple[bool, str]:
            p, e = pointer(rel)
            if p is None:
                return False, "no pointer"
            meta, body = parse_frontmatter(v.read(p))
            hist = vgit._run(v.path, "log", "--format=%B", "--", p)
            ok = (meta["status"] == "dead" and meta.get("thread") == "closed"
                  and bool(meta.get("closed_at")) and "**RESOLVED " in body
                  and "Vori-Reason: desk-pointer-resolved" in hist)
            return ok, body

        def still_open(rel: str) -> bool:
            p, e = pointer(rel)
            return p is not None and e.get("status") == "active" \
                and e.get("thread") == "open"

        # a project repo and a task record pointing at it
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        git(repo, "commit", "-q", "--allow-empty", "-m", "base")
        for label in ("quokkafix", "freshcut"):
            tasks.TaskStore().save(tasks.TaskRecord(
                label=label, branch=f"task/{label}", repo=str(repo),
                status=tasks.FINISHED))
        git(repo, "branch", "task/freshcut")       # cut from main, nothing on it

        tasks_md = "projects/quokka/tasks.md"
        w.write_sync([(tasks_md,
                       f"# Tasks\n\n- [ ] fix the cache ^{LINE}\n"
                       f"- [ ] fix the cache ^{OTHER_LINE}\n")],
                     actor="user", reason="test", summary="tasks")

        print("pointers, not copies")
        desk.write("projects/quokka/cache.md",
                   note("Quokka cache evicts early", SECRET, task="quokkafix"),
                   actor="lane", subject="cache")
        desk.write("projects/quokka/banner.md",
                   note("Beta is down", f"{SECRET}\n\nThe word FIXED in prose "
                        "is not a banner.", branch="task/bannerfix"),
                   actor="lane", subject="banner")
        desk.write("projects/quokka/old.md",
                   note("Old theory of the outage", SECRET, task="oldtheory"),
                   actor="lane", subject="old")
        desk.write("projects/quokka/boxed.md",
                   note("Cache box", SECRET, task_line=LINE), actor="lane",
                   subject="boxed")
        desk.write("projects/quokka/fresh.md",
                   note("Fresh branch gap", SECRET, task="freshcut"),
                   actor="lane", subject="fresh")
        desk.write("projects/quokka/loose.md", note("Loose idea", SECRET),
                   actor="lane", subject="loose")
        desk.write("projects/other/elsewhere.md",
                   note("Elsewhere", "x", supersedes="old.md"),
                   actor="lane", subject="elsewhere")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        d.run()
        rec = d.recent(1)[0]
        check("pass ok", rec["status"] == "ok", repr(rec))
        p, e = pointer("projects/quokka/cache.md")
        meta, body = parse_frontmatter(v.read(p)) if p else ({}, "")
        check("a pointer never contains the note body",
              p is not None and SECRET not in v.read(p)
              and not any(SECRET in v.read(r) for r, _ in idx.list(kind="memory")),
              body)
        check("it is an assumption, titled As of <date>",
              meta.get("kind") == "assumption"
              and meta.get("title") == f"As of {today}: Quokka cache evicts early",
              repr(meta))
        check("its body says it is a snapshot and links the note",
              "snapshot" in body and "desk/projects/quokka/cache.md" in body)
        check("it carries its links",
              {"task:quokkafix", "branch:task/quokkafix", "project:quokka",
               "pointer"} <= set(meta.get("tags") or [])
              and "unlinked" not in meta.get("tags", []), repr(meta.get("tags")))
        check("its thread is open", meta.get("thread") == "open")
        _, le = pointer("projects/quokka/loose.md")
        check("no task, branch or box: flagged unlinked",
              le is not None and "unlinked" in (le.get("tags") or []),
              repr(le))
        check("the refusal sides leave everything open",
              all(still_open(f"projects/quokka/{n}.md")
                  for n in ("cache", "banner", "old", "boxed", "fresh")))

        print("an unresolved pointer recalls with its date")
        hits = recall(idx, store, text="quokka cache evicts early",
                      scopes=["projects/quokka"])
        block = render_context(v, hits)
        check("recall finds it", any(h.path == p for h in hits),
              repr([h.path for h in hits]))
        check("the line carries its date and age",
              f"(assumed) As of {today}: Quokka cache evicts early "
              "(snapshot taken today)" in block, block)
        later = time.time() + 30 * 86400
        aged = recall(idx, store, text="loose idea", scopes=["projects/quokka"],
                      now=later)
        check("an unlinked pointer ages out of recall",
              not any("Loose idea" in str(h.entry.get("title")) for h in aged)
              and any("Loose idea" in str(h.entry.get("title")) for h in
                      recall(idx, store, text="loose idea",
                             scopes=["projects/quokka"])),
              repr([h.entry.get("title") for h in aged]))
        check("a linked one does not",
              any(h.path == p for h in recall(
                  idx, store, text="quokka cache evicts early",
                  scopes=["projects/quokka"], now=later)))

        print("trigger: the task branch merged to main")
        git(repo, "checkout", "-q", "-b", "task/quokkafix")
        git(repo, "commit", "-q", "--allow-empty", "-m", "the fix")
        git(repo, "checkout", "-q", "main")
        future = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 60))
        git(repo, "merge", "-q", "--no-ff", "-m",
            "merge task/quokkafix: the fix", "task/quokkafix",
            env={"GIT_COMMITTER_DATE": future, "GIT_AUTHOR_DATE": future})
        d.run()
        ok, body = resolved("projects/quokka/cache.md")
        check("merged → resolved", ok and "merged to main" in body, body)
        check("a branch merely cut from main is not a merge",
              still_open("projects/quokka/fresh.md"))
        check("resolved is an edit: the file is still there",
              p is not None and (v.path / p).exists())
        check("and it leaves recall",
              not any(h.path == p for h in recall(
                  idx, store, text="quokka cache evicts early",
                  scopes=["projects/quokka"])))

        print("trigger: a FIXED banner")
        desk.write("projects/quokka/banner.md",
                   "---\nbranch: task/bannerfix\n---\n# Beta is down\n\n"
                   "> **FIXED 2026-10-02, `task/bannerfix`.** Back up.\n\n"
                   f"{SECRET}\n", actor="lane", subject="fixed")
        d.run()
        ok, body = resolved("projects/quokka/banner.md")
        check("FIXED banner → resolved", ok and "FIXED banner" in body, body)
        check("no fresh snapshot of a fixed note",
              len([1 for _, e in idx.list(kind="memory",
                                          source_ref="desk:projects/quokka/banner.md")
                   if e.get("status") == "active"]) == 0)

        print("trigger: a later note supersedes it")
        check("a note in another project naming it does not",
              still_open("projects/quokka/old.md"))
        desk.write("projects/quokka/new.md",
                   note("New theory of the outage", "y", supersedes="old.md",
                        task="newtheory"),
                   actor="lane", subject="new")
        d.run()
        ok, body = resolved("projects/quokka/old.md")
        check("superseded → resolved",
              ok and "desk/projects/quokka/new.md" in body, body)
        check("the superseding note is open", still_open("projects/quokka/new.md"))

        print("trigger: the task box ticked")
        w.write_sync([(tasks_md,
                       f"# Tasks\n\n- [ ] fix the cache ^{LINE}\n"
                       f"- [x] fix the cache ^{OTHER_LINE}\n")],
                     actor="user", reason="test", summary="tick the other")
        d.run()
        check("the same title under another id does not",
              still_open("projects/quokka/boxed.md"))
        w.write_sync([(tasks_md,
                       f"# Tasks\n\n- [x] fix the cache ^{LINE}\n"
                       f"- [x] fix the cache ^{OTHER_LINE}\n")],
                     actor="user", reason="test", summary="tick it")
        d.run()
        ok, body = resolved("projects/quokka/boxed.md")
        check("ticked → resolved", ok and f"^{LINE}" in body, body)

        print("an edited note supersedes its own pointer")
        before, _ = pointer("projects/quokka/fresh.md", status="active")
        desk.write("projects/quokka/fresh.md",
                   note("Fresh branch gap, narrowed", SECRET, task="freshcut"),
                   actor="lane", subject="fresh2")
        d.run()
        rows = idx.list(kind="memory", source_ref="desk:projects/quokka/fresh.md")
        active = [(r, e) for r, e in rows if e.get("status") == "active"]
        check("one open pointer per note",
              len(active) == 1 and "narrowed" in str(active[0][1].get("title")),
              repr(rows))
        check("the old snapshot is superseded, not deleted",
              before is not None and (v.path / before).exists()
              and idx.get(before).get("status") == "superseded")
        lp, le = pointer("projects/quokka/loose.md", status="active")
        desk.write("projects/quokka/loose.md", note("Loose idea", "reworded"),
                   actor="lane", subject="loose2")
        d.run()
        rows = idx.list(kind="memory", source_ref="desk:projects/quokka/loose.md")
        check("a same-day re-snapshot rewrites its pointer in place",
              len(rows) == 1 and rows[0][0] == lp
              and rows[0][1].get("id") == (le or {}).get("id")
              and rows[0][1]["source"]["sha256"] != (le or {})["source"]["sha256"],
              repr(rows))
        check("still no body anywhere",
              not any(SECRET in v.read(r) for r, _ in idx.list(kind="memory")))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
