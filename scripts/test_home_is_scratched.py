#!/usr/bin/env python3
"""Every script that builds a real `VoiceSession` scratches `VORI_HOME` first.

91eb2f5 is the whole reason this exists: `test_dropped_turns.py` built a real
session against this machine's actual `~/.vori` for two days, and its
`pause.json` happened to hold `{"paused": true}` from a genuine paused
session — not a fixture. `VoiceSession.__init__` reads that sentinel (and
the owner print, and whatever else `paths.home()` resolves to) at
construction, so every session the fixture built came up paused and swallowed
the utterance at the fully-deaf gate two lines before the thing the test
actually meant to exercise. The failure had nothing to do with wake words;
it had everything to do with reading real machine state nobody intended the
test to see.

The fix was one line — `os.environ["VORI_HOME"] = <scratch>` before the
first `vori` import or `VoiceSession(...)` call — and sixteen sibling scripts
needed the exact same line. This is the regression guard: a script that
constructs a real `VoiceSession` and never sets `VORI_HOME` will read (and
in the right circumstances, write) this machine's durable state, and will
pass or fail for reasons that have nothing to do with what it claims to
test.

This checks presence, not ordering: whether `VORI_HOME` is set BEFORE the
first import or construction that could read it is a runtime fact (a
helper function defined above `main()` but only ever called from below the
`os.environ` assignment is still correct, even though its call appears at
an earlier line number) that a static, textual pass over the file cannot
see. Getting the order right in a new script is still the author's job —
see 91eb2f5 or any of the sixteen for the pattern.

Run:  python3 scripts/test_home_is_scratched.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent

#: Files that construct a real `VoiceSession` against the real `~/.vori` on
#: purpose, with a one-line reason each. Not a silent skip — every entry
#: here is a script this audit actually looked at and judged legitimate.
ALLOWLIST: dict[str, str] = {
    # (empty) — every script in this repo that builds a real VoiceSession
    # scratches VORI_HOME first; none of the sixteen this guard was written
    # for turned out to need the real home on purpose.
}

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _is_os_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ"
           and isinstance(node.value, ast.Name) and node.value.id == "os")


def _voice_session_call_lines(tree: ast.AST) -> list[int]:
    return sorted(
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "VoiceSession")


def _vori_home_set_lines(tree: ast.AST) -> list[int]:
    """Every line that writes `VORI_HOME` into `os.environ`, however it's spelled.

    Covers `os.environ["VORI_HOME"] = ...` (the pattern every script here
    actually uses), `os.environ.setdefault("VORI_HOME", ...)`, and
    `patch.dict(os.environ, VORI_HOME=...)` — three ways to write the same
    fact, and a false negative on any of them is exactly the bug this file
    exists to catch. Also the two shared helpers that do it on a script's
    behalf: `scratch_home.make(...)` and `import _owner_fakes`.
    """
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (isinstance(target, ast.Subscript) and _is_os_environ(target.value)
                       and isinstance(target.slice, ast.Constant)
                       and target.slice.value == "VORI_HOME"):
                    lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Attribute) and node.func.attr == "setdefault"
                   and _is_os_environ(node.func.value) and node.args
                   and isinstance(node.args[0], ast.Constant)
                   and node.args[0].value == "VORI_HOME"):
                lines.append(node.lineno)
            elif any(kw.arg == "VORI_HOME" for kw in node.keywords):
                lines.append(node.lineno)
            elif (isinstance(node.func, ast.Attribute) and node.func.attr == "make"
                   and isinstance(node.func.value, ast.Name)
                   and node.func.value.id == "scratch_home"):
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            # `_owner_fakes` points VORI_HOME at a temp dir as an import side
            # effect (its docstring says to import it first).
            if any(a.name == "_owner_fakes" for a in node.names):
                lines.append(node.lineno)
    return sorted(lines)


def main() -> int:
    print("every script that builds a real VoiceSession scratches VORI_HOME first")
    checked = 0
    for path in sorted(SCRIPTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        session_lines = _voice_session_call_lines(tree)
        if not session_lines:
            continue
        checked += 1
        if path.name in ALLOWLIST:
            continue
        home_lines = _vori_home_set_lines(tree)
        # Presence, not textual order: a helper function defined ahead of
        # `main()` (test_fresh_home_boot.py's `boot()` is the example) can
        # construct a VoiceSession at an earlier LINE NUMBER than the
        # os.environ assignment that, at RUNTIME, always runs first because
        # the function is only ever called from below it. Ordering is a
        # dynamic property this file cannot see; the static fact it can
        # check for is that the script sets VORI_HOME somewhere at all.
        check(f"{path.name} sets VORI_HOME somewhere before it can read the "
              "real ~/.vori",
              bool(home_lines),
              f"VoiceSession at line {session_lines[0]}: VORI_HOME is never "
              "set anywhere in this file — it reads and can write this "
              "machine's real ~/.vori, and will pass or fail for reasons "
              "that have nothing to do with what the test claims to check")
    check(f"...and {checked} scripts actually build a VoiceSession "
          "(a vacuous pass proves nothing)", checked > 0)
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
