#!/usr/bin/env python3
"""The leak gate refuses private history, and never repeats what it found.

Offline: temp repos only, plus one read of this repo's own tracked text.

    python scripts/test_leak_gate.py
"""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import leak_gate as lg  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILED.append(name)
        print(f"        {detail!r}")


def rules(path: str, text: str) -> list[str]:
    return [why.split("(")[1].rstrip(")") for _, _, why in lg.scan_text(path, text)]


def joined(*parts: str) -> str:
    """Build a sample at run time, so this file does not trip the gate."""
    return "".join(parts)


print("\ngeneric rules")
DAY = joined("20", "31-02-03")
check("a date in a Python comment", rules("a.py", f"x = 1  # broke on {DAY}\n") == ["date"])
check("a date in a docstring", rules("a.py", f'"""Broke on {DAY}."""\n') == ["date"])
check("the same date as data is fine", rules("a.py", f'x = "{DAY}"\n') == [])
check("a timestamp as data is fine", rules("a.ts", f"const x = '{DAY}T10:00:00Z';\n") == [])
check("a spelt-out day in TypeScript", rules("a.ts", joined("// since 3 ", "Feb\n")) == ["date"])
check("a trailing Swift comment", rules("a.swift", f"let x = 1 // {DAY}\n") == ["date"])
check("a block comment's middle line",
      rules("a.kt", f"/*\n * {DAY}\n */\nval x = 1\n") == ["date"])
check("a YAML comment", rules("a.yml", f"# {DAY}\nx: 1\n") == ["date"])
check("a pronoun", rules("a.py", joined("# what h", "e wanted\n")) == ["pronoun"])
check("...in capitals", rules("a.py", joined("# it is H", "IS turn\n")) == ["pronoun"])
check("a quoted person",
      rules("a.py", joined('# the user s', 'aid "paint the door"\n')) == ["quote"])
check("a notes pointer", rules("a.py", joined("# see no", "tes/door.md\n")) == ["notes"])
check("a memory id anywhere",
      rules("a.json", joined('{"id": "mem', '_01ABCDEFGHJKMNPQRSTVWXYZ"}')) == ["memory-id"])
check("a home path anywhere", rules("a.json", joined("/Us", "ers/quilp/code/")) == ["home-path"])
check("a placeholder home is fine", rules("a.json", "/Users/alex/code/") == [])
check("a personal mailbox", rules("a.ts", joined("x = 'quilp@gm", "ail.com'")) == ["mailbox"])
check("plain code is clean", rules("a.py", "# retries twice, then gives up\nx = 1\n") == [])
check("a licence keeps its dates", rules("LICENSE", f"# {DAY}\n") == [])
check("an allowed rule is skipped, the others are not",
      [w for _, _, w in lg.scan_text("a.py", joined(f"# {DAY} h", "e\n"),
                                     allow=[("a.py", "date")])]
      == ["private history (pronoun)"])

print("\nprivate terms")
with tempfile.TemporaryDirectory() as tmp:
    root, terms = Path(tmp) / "repo", Path(tmp) / "terms.txt"
    root.mkdir()

    def git(*a: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                       cwd=root, check=True, capture_output=True)

    git("init", "-q")
    (root / "LICENSE").write_text("by Quilp\n")
    (root / "ok.py").write_text("x = 1\n")
    (root / "blob.bin").write_bytes(b"\0\1Quilp\0")
    git("add", ".")
    git("commit", "-qm", "start for quilp")
    terms.write_text("# the list\n\n\\bquilp\\b\n")
    os.environ[lg.TERMS_ENV] = str(terms)

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lg.main(["--repo", str(root), "--range", "HEAD"])
    shown = out.getvalue()
    check("a listed term is refused", code == 1, shown)
    check("...in a file the generic rules skip", "LICENSE:1" in shown, shown)
    check("...inside a binary", "blob.bin" in shown, shown)
    check("...and in a commit message", "commit " in shown, shown)
    check("the term itself is never printed", "quilp" not in shown.lower(), shown)

    (root / "NOTICE").write_text("Copyright 2031 Ada Quilp\n")
    (root / "LICENSE").write_text("Copyright 2031 Ada Quilp\n")
    (root / "package.json").write_text('{"author": "Ada Quilp"}\n')
    (root / "ok.py").write_text("x = 1  # Ada Quilp\n")
    (root / "README.md").write_text("by Quilp\n")
    git("add", ".")
    found = {p for p, _, _ in lg.scan(root)}
    check("the copyright name may stand in the files that state it",
          not found & {"NOTICE", "LICENSE", "package.json"}, found)
    check("...but not elsewhere, nor any other form of it",
          {"ok.py", "README.md"} <= found, found)

    (root / "quilp.txt").write_text("x\n")
    git("add", ".")
    check("a file name counts",
          any(p == "quilp.txt" for p, _, _ in lg.scan(root)))

    terms.write_text("(\n")
    try:
        lg.private_terms()
        check("a broken regex is refused", False)
    except SystemExit as e:
        check("a broken regex is refused by line, not by content", "line 1" in str(e))

    os.environ[lg.TERMS_ENV] = str(Path(tmp) / "missing.txt")
    try:
        lg.private_terms()
        check("a named list that is missing is refused", False)
    except SystemExit:
        check("a named list that is missing is refused", True)

    del os.environ[lg.TERMS_ENV]
    default, lg.TERMS_DEFAULT = lg.TERMS_DEFAULT, Path(tmp) / "nowhere.txt"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        check("publishing without a list is refused",
              lg.main(["--repo", str(root), "--require-private"]) == 2)
    lg.TERMS_DEFAULT = default

print("\nthis repo")
_terms, lg.private_terms = lg.private_terms, lambda: None
hits = lg.scan(lg.REPO_ROOT)
lg.private_terms = _terms
check("the tracked text is clean under the generic rules", hits == [],
      [f"{p}:{n}: {w}" for p, n, w in hits[:10]])

print("\nFAILED" if FAILED else "\nall ok")
sys.exit(1 if FAILED else 0)
