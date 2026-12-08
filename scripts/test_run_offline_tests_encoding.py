#!/usr/bin/env python3
"""The offline runner hands its children a UTF-8 stdio.

platform-ci's Windows job ran every test with a cp1252 stdout, so the first
`print("✓")` in nearly every test raised UnicodeEncodeError. This drives
the runner's own environment builder against a child whose parent env asks
for cp1252 (what a Windows pipe defaults to) and checks the child can print
and the parent can read it back.

Run:  python scripts/test_run_offline_tests_encoding.py
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import run_offline_tests as runner  # noqa: E402

bad = 0


def check(name, ok, detail=""):
    global bad
    print(("  ok  " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    bad += not ok


code = "print('\\u2713 \\u2192 \\u2248')"
windows_like = dict(os.environ, PYTHONIOENCODING="cp1252")
windows_like.pop("PYTHONUTF8", None)

before = subprocess.run([sys.executable, "-c", code], env=windows_like,
                        capture_output=True, text=True)
check("premise: a cp1252 child cannot print a check mark",
      before.returncode != 0 and "UnicodeEncodeError" in before.stderr,
      before.stderr[-200:])

after = subprocess.run([sys.executable, "-c", code],
                       env=runner.utf8_env(windows_like),
                       capture_output=True, encoding="utf-8", errors="replace")
check("through utf8_env the same child prints it", after.returncode == 0,
      after.stderr[-200:])
check("...and the parent reads it back intact",
      after.stdout.strip() == "✓ → ≈", repr(after.stdout))
check("utf8_env does not mutate the env it is given",
      "PYTHONUTF8" not in windows_like)

sys.exit(1 if bad else 0)
