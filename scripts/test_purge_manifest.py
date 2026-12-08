"""state/22 + R2 — the declared manifest, and pruning that archives.

    python scripts/test_purge_manifest.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori import janitor, purge, tasklog, tasks  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe manifest and the archive (state/22, R2)\033[0m\n")

    # every drifted path Phase 0 found is now declared
    declared = {p for p, _, _ in purge.manifest()}
    for needle in ("coupling.json", "drop-log", "primers", "worktrees",
                   "speech-rate.json", "volume.json", "secrets", "state",
                   "first-run.json", "logs", "install.json"):
        check(any(needle in p for p in declared),
              f"the manifest declares {needle}")

    # class discipline: grants and secrets are keep
    classes = {p: c for p, _, c in purge.manifest()}
    grants = os.path.expanduser(CFG.PERMISSIONS_GRANTS_PATH)
    check(classes.get(grants) == "keep", "standing grants are never purged")
    check(any("secrets" in p and c == "keep" for p, c in classes.items()),
          "the bearer secret is never purged")
    # ON-3/ON-33: the acceptance record outlives both purge levels. Deleting
    # the proof that you agreed, as a side effect of a privacy action, would
    # leave the app unable to say whether it ever had permission to run.
    check(any("first-run.json" in p and c == "keep" for p, c in classes.items()),
          "the first-run record is never purged")
    check(any("voiceprint" in w for p, w, c in purge.manifest()
              if c == "nuclear"),
          "the voiceprint needs --all")
    # per-mic plan T12: the v1 backup is the same embedding, same class
    owner_path = os.path.expanduser(CFG.OWNER_PRINT_PATH)
    check(classes.get(owner_path + ".v1") == classes.get(owner_path) == "nuclear",
          "owner.json.v1 is declared, the same class as owner.json")
    with tempfile.TemporaryDirectory() as td:
        rows = [r for r in purge.manifest()
                if r[0] in (owner_path, owner_path + ".v1")]
        fakes = {r[0]: os.path.join(td, os.path.basename(r[0])) for r in rows}
        for f in fakes.values():
            open(f, "w").write("{}")
        real_manifest = purge.manifest
        purge.manifest = lambda: [(fakes[p], w, c) for p, w, c in rows]
        try:
            purge.purge(everything=False)
            check(all(os.path.exists(f) for f in fakes.values()),
                  "plain purge keeps owner.json and owner.json.v1 alike")
            purge.purge(everything=True)
            check(not any(os.path.exists(f) for f in fakes.values()),
                  "purge --all removes owner.json and owner.json.v1 together")
        finally:
            purge.manifest = real_manifest

    # workspace-boundaries T20: the desk holds work the user made, so plain purge
    # leaves it and only --all removes it
    from vori.storage import paths as _paths
    desk_row = [(p, w, c) for p, w, c in purge.manifest()
                if p == str(_paths.desk())]
    check(len(desk_row) == 1 and desk_row[0][2] == "nuclear",
          "the desk is declared, class nuclear")
    with tempfile.TemporaryDirectory() as td:
        fake = os.path.join(td, "desk")
        os.makedirs(os.path.join(fake, "projects"))
        open(os.path.join(fake, "projects", "n.md"), "w").write("x")
        real_manifest = purge.manifest
        purge.manifest = lambda: [(fake, "the desk", "nuclear")]
        try:
            purge.purge(everything=False)
            check(os.path.exists(os.path.join(fake, "projects", "n.md")),
                  "plain purge leaves the desk")
            purge.purge(everything=True)
            check(not os.path.exists(fake), "nuclear purge removes the desk")
        finally:
            purge.manifest = real_manifest

    # scratchpad pages: a page and its recordings are what was said and
    # written down about the days, so plain purge removes them. Recordings
    # live inside each page's directory, so the one row covers both.
    pages_row = [(p, w, c) for p, w, c in purge.manifest()
                 if p == str(_paths.pages())]
    check(len(pages_row) == 1 and pages_row[0][2] == "purge",
          "the scratchpad pages are declared, class purge")
    with tempfile.TemporaryDirectory() as td:
        # a stored page with a fragment, manifest and recording
        page = os.path.join(td, "pages", "p-7f3a01bc")
        os.makedirs(page)
        for name in ("manifest.json", "v1.html", "audio.v1.flac",
                     "timeline.v1.json", "narration.v1.md"):
            open(os.path.join(page, name), "w").write("x")
        # a kept file beside it, and the desk (nuclear): plain purge leaves both
        first_run = os.path.join(td, "first-run.json")
        open(first_run, "w").write("{}")
        desk = os.path.join(td, "desk")
        os.makedirs(desk)
        open(os.path.join(desk, "n.md"), "w").write("x")
        fakes = [(os.path.join(td, "pages"), w, c) for _p, w, c in pages_row]
        fakes += [(first_run, "first-run record", "keep"),
                  (desk, "the desk", "nuclear")]
        real_manifest = purge.manifest
        purge.manifest = lambda: fakes
        try:
            purge.purge(everything=False)
            check(not os.path.exists(os.path.join(td, "pages")),
                  "plain purge removes the scratchpad pages and recordings")
            check(os.path.exists(first_run),
                  "plain purge keeps the first-run record beside them")
            check(os.path.exists(os.path.join(desk, "n.md")),
                  "plain purge still leaves the desk")
        finally:
            purge.manifest = real_manifest

    # R2: pruning archives instead of deleting
    with tempfile.TemporaryDirectory() as td:
        # TaskStore.save() appends to tasklog.PATH (default
        # ~/.vori/task-log.jsonl) on every status change — route it to
        # scratch so this doesn't leave fake rows in the user's real log.
        old_tasklog_path = tasklog.PATH
        tasklog.PATH = os.path.join(td, "task-log.jsonl")
        tasks.on_record_removed = None
        store = tasks.TaskStore(root=td)
        rec = tasks.TaskRecord(label="old-job", status=tasks.FINISHED,
                               summary="did the thing")
        store.save(rec)
        # age it past the prune window
        rec.updated_at = time.time() - (CFG.JANITOR_PRUNE_H + 1) * 3600
        # and close it: an unclosed FINISHED record stays in the attention
        # queue regardless of age, so
        # pruning it here requires closing it first, same as a reviewer would.
        rec.closed_at = rec.updated_at
        import json as _json
        from dataclasses import asdict
        with open(os.path.join(td, "old-job.json"), "w") as f:
            _json.dump(asdict(rec), f)
        n = janitor.clear_finished(store)
        check(n == 1 and store.load("old-job") is None,
              "the old record leaves the live registry")
        arch = store.archived()
        check(len(arch) == 1 and arch[0].summary == "did the thing",
              "…and lands in the archive, story intact")

        # the cap holds (global backstop; each j-label is distinct so the
        # per-label/per-agent caps never engage here — see
        # test_task_archive.py for those)
        old_global_cap = tasks._GLOBAL_CAP
        tasks._GLOBAL_CAP = 10
        try:
            for i in range(15):
                r = tasks.TaskRecord(label=f"j{i}", status=tasks.FINISHED)
                store.save(r)
                store.archive(f"j{i}")
        finally:
            tasks._GLOBAL_CAP = old_global_cap
        check(len(store.archived()) <= 11,
              f"the archive is capped ({len(store.archived())} kept)")
        tasklog.PATH = old_tasklog_path

    n = 17
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
