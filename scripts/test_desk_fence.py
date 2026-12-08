#!/usr/bin/env python3
"""workspace-boundaries T2 — the desk writer and the memory/desk fence.

Guards: the vault writer refuses `../desk/x`; the desk writer refuses `..`,
`.git`, absolute paths, a vault path, and a symlink into the vault (all
WriteRefused-shaped); a good write lands as one commit; and no module
outside the three git wrapper modules gains a literal `subprocess.run(["git"`.

Run:  python scripts/test_desk_fence.py
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(ROOT))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, exc) -> bool:
    try:
        fn()
    except exc:
        return True
    except Exception as e:
        print("    got", type(e).__name__, e)
    return False


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    t = Path(tmp.name)
    for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        os.environ[k] = os.devnull
    os.environ["HOME"] = str(t)
    os.environ["VORI_HOME"] = str(t / "vori")

    from vori import desk
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter, WriteRefused

    report = bootstrap.start(skip_lock=True, seed=False)
    writer = VaultWriter(report.vault)

    print("vault writer → desk")
    for rel in ("../desk/x.md", "../../desk/x.md", "/tmp/x.md"):
        check(f"vault writer refuses {rel}",
              refused(lambda r=rel: asyncio.run(writer.write([(r, "x")], actor="t")),
                      WriteRefused))

    print("desk writer → vault")
    vfile = paths.vault() / "memory" / "x.md"
    for rel in ("../vault/memory/x.md", str(vfile), ".git/config", "a/.git/x",
                "a/../../x", ""):
        check(f"desk writer refuses {rel!r}",
              refused(lambda r=rel: desk.write(r, "x", actor="t", subject="s"),
                      WriteRefused))
    check("desk refusal is a DeskWriteRefused",
          refused(lambda: desk.write("../x", "x", actor="t", subject="s"),
                  desk.DeskWriteRefused))
    link = paths.desk() / "sneak"
    try:
        os.symlink(paths.vault(), link)
        check("desk writer refuses a symlink into the vault",
              refused(lambda: desk.write("sneak/memory/x.md", "x", actor="t", subject="s"),
                      WriteRefused))
    except OSError:
        print("  skip  symlinks unavailable")
    check("nothing leaked into the vault", not vfile.exists())

    print("desk writer happy path")
    h = desk.write("projects/p/notes/a.md", "hello\n", actor="test", subject="notes: a")
    root = paths.desk()
    check("file written", (root / "projects/p/notes/a.md").read_text() == "hello\n")
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    check("returns HEAD", h == head)
    msg = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%B"],
                         capture_output=True, text=True).stdout
    check("commit carries subject and actor",
          msg.startswith("notes: a") and "Vori-Actor: test" in msg)

    print("no new raw git subprocess")
    pat = re.compile(r'subprocess\.run\(\s*\["git"')
    # the three wrapper modules, plus the call sites that already existed
    # before the desk; the desk's own modules must be clean
    for rel in ("vori/desk.py", "vori/storage/writer.py"):
        check(f"{rel} has no raw git subprocess",
              not pat.search((ROOT / rel).read_text(encoding="utf-8")))
    base = subprocess.run(["git", "-C", str(ROOT), "merge-base", "HEAD", "main"],
                          capture_output=True, text=True).stdout.strip()
    if base:
        diff = subprocess.run(["git", "-C", str(ROOT), "diff", base, "--", "vori"],
                              capture_output=True, text=True).stdout
        added = [l for l in diff.splitlines() if l.startswith("+") and pat.search(l)]
        check("branch adds no raw git subprocess call", not added, "; ".join(added))

    print(f"\n{'FAILED' if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
