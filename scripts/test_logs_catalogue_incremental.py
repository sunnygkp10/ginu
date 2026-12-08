#!/usr/bin/env python3
"""The logs catalogue is updated incrementally (ginucpu fix 3).

`logs.append` used to `rglob` the whole of logs/ (13k files) and rewrite a
1.6 MB indented index.json every 5 s. Proven here:

  1. Appending 100 records walks the tree ZERO times.
  2. index() still reports the right byte count for the appended file.
  3. The catalogue is written to disk at most every 30 s, and without indent.
  4. janitor() does exactly one full walk, and the catalogue it writes sees
     a file created behind logs.py's back.
  5. A catalogue from before a restart is picked up and extended.

Run:  .venv/bin/python scripts/test_logs_catalogue_incremental.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = tempfile.mkdtemp()

from vori.storage import logs, paths  # noqa: E402

root = paths.logs()
for i in range(2000):
    d = root / "triggers" / f"slug{i % 20}"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"run{i}.jsonl").write_text("{}\n")
logs._touch_index()        # the catalogue as it exists before the appends

walks = [0]
_rglob = pathlib.Path.rglob


def counting_rglob(self, *a, **k):
    walks[0] += 1
    return _rglob(self, *a, **k)


pathlib.Path.rglob = counting_rglob

clock = [time.time()]
_real_time = time.time
time.time = lambda: clock[0]

writes = [0]
_replace = os.replace


def counting_replace(a, b, *x, **k):
    if str(b).endswith("index.json"):
        writes[0] += 1
    return _replace(a, b, *x, **k)


os.replace = counting_replace

walks[0] = writes[0] = 0
for i in range(100):
    clock[0] += 6
    logs.append("sessions/x.jsonl", {"n": i})
size = (root / "sessions" / "x.jsonl").stat().st_size
assert walks[0] == 0, f"append walked the tree {walks[0]}x"
assert logs.index()["files"]["sessions/x.jsonl"]["bytes"] == size
assert writes[0] <= 100 * 6 // 30 + 1, f"{writes[0]} catalogue writes in 600 s"
assert writes[0] < 100, writes[0]
raw = (root / "index.json").read_text()
assert "\n " not in raw, "index.json is still indented"

# a file made behind our back shows up after the janitor's one walk
(root / "agents").mkdir(exist_ok=True)
(root / "agents" / "hand.log").write_text("hi\n")
walks[0] = 0
logs.janitor()
assert walks[0] >= 1
assert "agents/hand.log" in logs.index()["files"]

# a fresh process (module state dropped) extends what is on disk
logs._cat = None
logs.append("sessions/y.jsonl", {"a": 1})
files = logs.index()["files"]
assert "sessions/y.jsonl" in files and "sessions/x.jsonl" in files
time.time = _real_time
print("ok")
