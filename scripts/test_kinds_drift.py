#!/usr/bin/env python3
"""Test the KIND_CHANNEL drift guard in vori-types/generate.py.

The drift guard fails the build when a kind is added to one side
(Python KIND_CHANNEL or TypeScript KIND_CHANNEL) without adding it to the other.

This test:
  1. Verifies that the drift guard passes with both sides matching A1
  2. Creates a deliberately mismatched fixture and verifies the drift guard fails
  3. Confirms the failure message names the missing kind correctly
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def test_kinds_match_baseline() -> None:
    """The drift guard passes with both sides matching A1."""
    print("\nbaseline: both sides match")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "vori-types" / "generate.py")],
        cwd=ROOT, capture_output=True, text=True
    )
    check("generate.py --check passes with matching kinds",
          proc.returncode == 0,
          f"stdout: {proc.stdout}, stderr: {proc.stderr}")
    # The count is read from the live table, not hard-coded: it grows every
    # time a kind is added and the guard's own job is sync, not a number.
    from vori.ui import KIND_CHANNEL
    want = f"{len(KIND_CHANNEL)} kinds"
    check(f"output reports {want}", want in proc.stdout, f"got: {proc.stdout}")


def test_missing_kind_in_typescript() -> None:
    """The drift guard fails when a kind is in Python but not in TypeScript."""
    print("\nmissing kind in TypeScript")

    # Read the original schema.ts
    schema_ts = ROOT / "vori-types" / "src" / "schema.ts"
    original = schema_ts.read_text()

    # Remove one kind constant and its entry from KIND_CHANNEL
    # We'll remove KIND_DIFF_REMOVE
    modified = re.sub(
        r"const KIND_DIFF_REMOVE = 'diff\.remove';\n",
        "",
        original,
        count=1
    )
    modified = re.sub(
        r"\s+\[KIND_DIFF_REMOVE\]: MACHINE,\n",
        "",
        modified,
        count=1
    )

    try:
        schema_ts.write_text(modified)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "vori-types" / "generate.py")],
            cwd=ROOT, capture_output=True, text=True
        )
        check("generate.py --check fails with missing kind",
              proc.returncode != 0,
              f"expected non-zero exit code, got {proc.returncode}")
        check("error message names the missing kind",
              "diff.remove" in proc.stderr,
              f"stderr: {proc.stderr}")
        check("error message clarifies which side is missing it",
              "TypeScript KIND_CHANNEL" in proc.stderr,
              f"stderr: {proc.stderr}")
    finally:
        schema_ts.write_text(original)


def test_extra_kind_in_typescript() -> None:
    """The drift guard fails when a kind is in TypeScript but not in Python."""
    print("\nextra kind in TypeScript")

    # Read the original schema.ts
    schema_ts = ROOT / "vori-types" / "src" / "schema.ts"
    original = schema_ts.read_text()

    # Add a new kind constant and entry to KIND_CHANNEL in TypeScript
    # Insert after KIND_ERROR
    modified = re.sub(
        r"(const KIND_ERROR = 'error';)",
        r"\1\nconst KIND_TESTONLY = 'testonly';",
        original,
        count=1
    )
    modified = re.sub(
        r"(\[KIND_ERROR\]: MACHINE,)",
        r"\1\n  [KIND_TESTONLY]: MACHINE,",
        modified,
        count=1
    )

    try:
        schema_ts.write_text(modified)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "vori-types" / "generate.py")],
            cwd=ROOT, capture_output=True, text=True
        )
        check("generate.py --check fails with extra kind",
              proc.returncode != 0,
              f"expected non-zero exit code, got {proc.returncode}")
        check("error message names the extra kind",
              "testonly" in proc.stderr,
              f"stderr: {proc.stderr}")
        check("error message clarifies which side has the extra kind",
              "TypeScript KIND_CHANNEL" in proc.stderr,
              f"stderr: {proc.stderr}")
    finally:
        schema_ts.write_text(original)


def test_missing_kind_in_python() -> None:
    """The drift guard fails when a kind is in TypeScript but not in Python."""
    print("\nmissing kind in Python")

    # Read the original ui.py
    ui_py = ROOT / "vori" / "ui.py"
    original = ui_py.read_text()

    # Remove one kind from the Python side
    # We'll remove KIND_GATE
    modified = re.sub(
        r"KIND_GATE = \"gate\"              # utterance-gate drops, diagnostics\n",
        "",
        original,
        count=1
    )
    modified = re.sub(
        r"    KIND_GATE: MACHINE,\n",
        "",
        modified,
        count=1
    )

    try:
        ui_py.write_text(modified)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "vori-types" / "generate.py")],
            cwd=ROOT, capture_output=True, text=True
        )
        check("generate.py --check fails with missing Python kind",
              proc.returncode != 0,
              f"expected non-zero exit code, got {proc.returncode}")
        check("error message names the missing kind",
              "gate" in proc.stderr,
              f"stderr: {proc.stderr}")
        check("error message clarifies which side is missing it",
              "Python KIND_CHANNEL" in proc.stderr,
              f"stderr: {proc.stderr}")
    finally:
        ui_py.write_text(original)


def main() -> int:
    print("\nKIND_CHANNEL drift guard tests")
    test_kinds_match_baseline()
    test_missing_kind_in_typescript()
    test_extra_kind_in_typescript()
    test_missing_kind_in_python()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
