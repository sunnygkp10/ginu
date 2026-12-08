#!/usr/bin/env python3
"""`work.streams()` rows and the `WorkStream` interface, kept in step.

`vori-types/generate.py` compares top-level dataclass fields per slice
against their TS interfaces; `streams` rows are built as plain dicts inside
`Work.streams()`, so a field added on one side and forgotten on the other
passes that check and reaches a client as `undefined`. Decision 0035 step 4
asks for the two to be updated together — this is the check that notices
when they were not.

Run:  python scripts/test_stream_slice.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-stream-slice-")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


ROOT = pathlib.Path(__file__).resolve().parent.parent
TS = (ROOT / "vori-types" / "src" / "schema.ts").read_text()

block = TS[TS.index("export interface WorkStream {"):]
block = block[:block.index("\n}")]
ts_fields = set(re.findall(r"^\s{2}(\w+)\??:", block, re.M))

# The Python side, read from the source rather than run: building a real
# `Work` needs a vault, and what is being compared is the row's SHAPE.
work_src = (ROOT / "vori" / "work.py").read_text()
fn = work_src[work_src.index("    def streams(self)"):]
fn = fn[:fn.index("\n    def ")]
py_fields = set(re.findall(r'"(\w+)":', fn))

print("\n\033[1mthe row and the interface carry the same fields\033[0m")
check("nothing in the row is missing from WorkStream",
      sorted(py_fields - ts_fields), [])
check("nothing in WorkStream is missing from the row",
      sorted(ts_fields - py_fields), [])

print("\n\033[1mthe three register fields are on both sides\033[0m")
for f in ("done_when", "touched_at", "done_at"):
    check(f"  {f} in the python row", f in py_fields)
    check(f"  {f} in WorkStream", f in ts_fields)

print("\n\033[1m`done` is a real state on the wire too\033[0m")
check("the TS state union admits it", "'done'" in block)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
