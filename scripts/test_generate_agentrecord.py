#!/usr/bin/env python3
"""Test the TaskRecord <-> AgentRecord drift guard in vori-types/generate.py (G1).

The drift guard fails the build when vori/tasks.py's TaskRecord gains a field
that isn't mirrored in vori-types/src/schema.ts's AgentRecord (or vice versa,
outside the documented task/result/tail/schema_version exceptions).

This test:
  1. Verifies the drift guard passes against the real tree (TaskRecord and
     AgentRecord already agree).
  2. Adds a field to TaskRecord that is deliberately NOT mirrored into
     AgentRecord and verifies the drift guard fails, naming that field.
  3. Adds a field to AgentRecord that is deliberately NOT mirrored into
     TaskRecord and verifies the drift guard fails, naming that field.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def run_generate() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "vori-types" / "generate.py")],
        cwd=ROOT, capture_output=True, text=True
    )


def test_baseline_matches() -> None:
    """The drift guard passes with TaskRecord and AgentRecord agreeing."""
    print("\nbaseline: TaskRecord and AgentRecord agree")
    proc = run_generate()
    check("generate.py passes with matching TaskRecord/AgentRecord fields",
          proc.returncode == 0,
          f"stdout: {proc.stdout}, stderr: {proc.stderr}")


def test_missing_field_in_agentrecord() -> None:
    """The drift guard fails when TaskRecord gains a field AgentRecord lacks."""
    print("\nTaskRecord field missing from AgentRecord")

    tasks_py = ROOT / "vori" / "tasks.py"
    original = tasks_py.read_text()

    # Add a field to TaskRecord that schema.ts's AgentRecord will not have.
    modified = re.sub(
        r"(class TaskRecord:\n)",
        "\\1    only_on_task_record: str = ''\n",
        original,
        count=1,
    )
    check("fixture actually adds the field", modified != original)

    try:
        tasks_py.write_text(modified)
        proc = run_generate()
        check("generate.py fails when TaskRecord outruns AgentRecord",
              proc.returncode != 0,
              f"expected non-zero exit code, got {proc.returncode}")
        check("error message names the missing field",
              "only_on_task_record" in proc.stderr,
              f"stderr: {proc.stderr}")
        check("error message clarifies which side is missing it",
              "AgentRecord is missing field" in proc.stderr,
              f"stderr: {proc.stderr}")
    finally:
        tasks_py.write_text(original)


def test_extra_field_in_agentrecord() -> None:
    """The drift guard fails when AgentRecord gains a field TaskRecord lacks."""
    print("\nAgentRecord field missing from TaskRecord")

    schema_ts = ROOT / "vori-types" / "src" / "schema.ts"
    original = schema_ts.read_text()

    modified = re.sub(
        r"(export interface AgentRecord \{\n)",
        r"\1  only_on_agent_record: string;\n",
        original,
        count=1,
    )
    check("fixture actually adds the field", modified != original)

    try:
        schema_ts.write_text(modified)
        proc = run_generate()
        check("generate.py fails when AgentRecord outruns TaskRecord",
              proc.returncode != 0,
              f"expected non-zero exit code, got {proc.returncode}")
        check("error message names the extra field",
              "only_on_agent_record" in proc.stderr,
              f"stderr: {proc.stderr}")
        check("error message clarifies which side has the extra field",
              "does not exist in TaskRecord" in proc.stderr,
              f"stderr: {proc.stderr}")
    finally:
        schema_ts.write_text(original)


def main() -> int:
    print("\nTaskRecord <-> AgentRecord drift guard tests (G1)")
    test_baseline_matches()
    test_missing_field_in_agentrecord()
    test_extra_field_in_agentrecord()
    print(f"\n{FAILED} FAILURES" if FAILED else "\nALL PASS")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
