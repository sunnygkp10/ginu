#!/usr/bin/env python3
"""dreamer_smoke — a REAL dreamer pass, end to end, on a throwaway vault
(memory design §7.1).

Nothing in the memory screen can be looked at until a pass has actually
written a note. Every other test in this project can stub the model; this
one can't — it is the single proof that `vori/oneshot.py` +
`vori/memory/model.py` + the boot wiring in `session._work_start` add up
to a working seam, by making real `claude -p` subprocess calls against
fixture session logs (`scripts/fixtures/dreamer-logs/`) carrying three
plantable facts: a convention (pnpm, never npm), a second convention
(port 8765 serves a stale bundle, 5173 is the dev server), and a decision
(the TTS stays Kokoro).

Runs against a fresh `mktemp` `VORI_HOME`, never the real vault — cheap to
rerun, impossible to dirty real memory with. Costs a handful of real model
calls (one extraction call, plus a classify call per candidate that lands
in a non-empty scope); on an empty tree the first pass is exactly one
model call (design §1.5), so this is cheap.

Prints every note the pass wrote, as markdown, so a human can read the
actual result rather than trust a checkmark.

Run:  .venv/bin/python scripts/dreamer_smoke.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FIXTURES = Path(__file__).parent / "fixtures" / "dreamer-logs"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}" + (f" — {detail}" if detail and not ok else ""))


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="vori-dreamer-smoke-")
    os.environ["VORI_HOME"] = tmp
    print(f"throwaway VORI_HOME: {tmp}\n")

    from vori.memory import handlers as mem_handlers
    from vori.memory import model as mem_model
    from vori.memory.retrieve import recall
    from vori.memory.system import MemorySystem
    from vori.state.registry import Registry
    from vori.storage import git, logs, paths

    print("boot a fresh vault")
    system = MemorySystem.boot(model=mem_model.classifier(),
                               extractor=mem_model.extractor())
    check("memory tree starts empty", list(system.index.list(kind="memory")) == [])
    check("no passes yet", system.dreamer.recent(1) == [])

    print("\nplant the fixture logs")
    sessions_dir = paths.logs() / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    n_files = 0
    for f in sorted(FIXTURES.glob("*.log")):
        # write, don't copy2: a fresh mtime matters — scope.compute treats
        # a first pass's files older than 7 days as already-seen and skips
        # their content, and a straight metadata-preserving copy would
        # carry the fixture's on-disk (git checkout) mtime instead
        (sessions_dir / f.name).write_text(f.read_text())
        n_files += 1
    check("fixture logs planted", n_files > 0, f"{n_files} files")

    print("\nwarm the embedding index (mirrors the session's boot-time sweep — "
          "without it, reembed()'s post-commit hook is a no-op all pass)")
    system.store.ensure_current()

    print("\nrunning the pass — real model calls, this takes a while")
    pass_id = system.dreamer.run(block=True)
    recent = system.dreamer.recent(1)
    rec = recent[0] if recent else {}

    check("pass ran and was recorded", pass_id is not None and rec.get("id") == pass_id,
          str(rec))
    check("status ok", rec.get("status") == "ok", str(rec))
    check("no error recorded", "error" not in rec, str(rec.get("error")))
    check("at least one candidate extracted",
          rec.get("counts", {}).get("extracted", 0) >= 1, str(rec.get("counts")))

    print("\nthe vault actually changed")
    log_out = git.log(system.vault.path, "memory/")
    check("git log -- memory/ is non-empty", bool(log_out.strip()))

    print("\nthe embedding index")
    check("store.ids is non-empty", len(system.store.ids) > 0, str(system.store.ids))
    active = {rel: e for rel, e in system.index.list(kind="memory")
             if e.get("status") == "active"}
    stored_hashes = dict(zip(system.store.paths_, system.store.hashes))
    stale = [rel for rel, e in active.items()
            if stored_hashes.get(rel) != e.get("content_hash")]
    # EmbeddingStore.stale_count() is design step 5, not built yet — this
    # is its logic inlined so the smoke test doesn't wait on that step
    check("no stale vectors (stale_count()'s check, inlined — step 5 lands "
          "the real method)", stale == [], str(stale))

    print("\nmemory.tree")
    reg = Registry()
    mem_handlers.register(reg, system)
    tree = reg.run_query("memory.tree", {})
    check("memory.tree returns entries", len(tree.get("entries", [])) > 0,
          str(tree.get("entries")))

    print("\nretrieve.recall surfaces the pnpm convention")
    # every scope actually in the tree, not just the two global ones — a
    # real pass reasonably scopes project-specific facts under
    # projects/<slug> rather than the global conventions/decisions bucket
    all_scopes = sorted({str(e.get("scope")) for _, e in
                         system.index.list(kind="memory")})
    hits = recall(system.index, system.store, text="which package manager to use",
                  scopes=all_scopes)
    top_title = hits[0].entry.get("title", "").lower() if hits else ""
    check("pnpm convention ranks first for 'package manager'",
          "pnpm" in top_title or "npm" in top_title,
          f"top hit: {top_title!r}" if hits else "no hits at all")

    print("\nlogs/dreamer/extract.jsonl")
    extract_rows = [json.loads(ln) for ln in logs.tail("dreamer/extract.jsonl", 10)]
    check("exactly one extract.jsonl row for the pass", len(extract_rows) == 1,
          str(extract_rows))
    check("that row parsed the model's reply",
          bool(extract_rows) and extract_rows[-1].get("parse_ok") is True,
          str(extract_rows[-1] if extract_rows else None))

    print("\n" + "=" * 72)
    print("every note the pass wrote:\n")
    wrote_any = False
    for rel, _e in sorted(system.index.list(kind="memory")):
        wrote_any = True
        print(f"--- {rel} ---")
        print(system.vault.read(rel))
        print()
    if not wrote_any:
        print("(nothing — the extractor produced zero usable candidates)")
    print("=" * 72)

    passed, total = sum(_results), len(_results)
    print(f"\n{passed}/{total} checks passed")
    if not wrote_any:
        print("\nTHE PART THAT MATTERS FAILED: the tree is still empty. Every "
              "other check is plumbing around a model that wrote nothing.")
    return 0 if passed == total and wrote_any else 1


if __name__ == "__main__":
    sys.exit(main())
