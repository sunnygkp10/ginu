"""T19 — runtime files leave `notes/` for `state/runtime/` (design §7.1).

    python scripts/test_runtime_files_move.py
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'✓' if ok else '✗'} {what}")
    if not ok:
        FAILS.append(what)


CHILD = r"""
import json, sys
sys.path.insert(0, %r)
from vori import janitor, tasks, purge
print(json.dumps({"c": janitor.CONTINUITY, "s": tasks._NOTE,
                  "m": [p for p, _, c in purge.manifest()]}))
"""


def boot(home: str) -> dict:
    import json
    out = subprocess.run([sys.executable, "-c", CHILD % str(ROOT)],
                         env={**os.environ, "VORI_HOME": home},
                         capture_output=True, text=True, timeout=120)
    if out.returncode:
        print(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


def main() -> int:
    print("\nruntime files leave notes (T19)\n")
    with tempfile.TemporaryDirectory() as home:
        notes = pathlib.Path(home, "notes")
        notes.mkdir()
        for n in ("continuity.md", "session.md"):
            (notes / n).write_text(f"old {n}")
        (notes / "session.md.1.tmp").write_text("x")
        (notes / "session.md.2.tmp").write_text("x")
        (notes / "research.md").write_text("deliverable")
        rt = pathlib.Path(home, "state", "runtime")

        r = boot(home)
        check(r["c"] == str(rt / "continuity.md"), "CONTINUITY resolves to state/runtime")
        check(r["s"] == str(rt / "session.md"), "session note resolves to state/runtime")
        check(str(rt) in r["m"], "the purge manifest declares state/runtime")
        for n in ("continuity.md", "session.md"):
            check((rt / n).read_text() == f"old {n}" and not (notes / n).exists(),
                  f"{n} moved")
        check(not list(notes.glob("session.md.*.tmp")), "stray tmp files deleted")
        check((notes / "research.md").exists(), "deliverables in notes untouched")

        # a destination that exists wins; the old file is left
        (notes / "continuity.md").write_text("stale")
        (rt / "continuity.md").write_text("current")
        boot(home)
        check((rt / "continuity.md").read_text() == "current"
              and (notes / "continuity.md").exists(),
              "existing destination is skipped, old file left")

    hits = subprocess.run(
        ["grep", "-rnE", r"notes/(continuity|greeting|session)\.", "vori"],
        cwd=ROOT, capture_output=True, text=True).stdout
    check(not hits.strip(), "no code references notes/(continuity|greeting|session)")
    print()
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
