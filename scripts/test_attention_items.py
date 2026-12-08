#!/usr/bin/env python3
"""Attention items: the store.

Run:  python scripts/test_attention_items.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def store() -> attention.AttentionStore:
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


# -- round trip ---------------------------------------------------------------
s = store()
it = attention.new_item(action="Review the scan results", kind="review",
                        why="the scan landed", goal_kind="stream", goal_id="scan",
                        source_kind="lane", source_id="run_1",
                        parts=[{"source_id": "run_1", "action": "x", "why": "", "ref": "", "at": 1.0}],
                        facts={"blocking": 2})
s.save(it)
back = s.load(it.id)
check("round trip equals the saved item", back, it)
check("file is named by id", os.path.exists(os.path.join(s.root, it.id + ".json")), True)
check("id shape", attention.is_id(it.id), True)
check("a different shape is not an id", attention.is_id("scan"), False)
check("default state is open", it.state, "open")
check("raised_at stamped", it.raised_at > 0, True)

# -- ids ----------------------------------------------------------------------
ids = {attention.new_item(action="Do x").id for _ in range(500)}
check("500 minted ids are all unique", len(ids), 500)
check("a caller cannot supply an id", attention.new_item(id="att_000000000000", action="x").id != "att_000000000000", True)

# -- tolerance ----------------------------------------------------------------
path = os.path.join(s.root, it.id + ".json")
data = json.load(open(path))
data["from_the_future"] = {"a": 1}
json.dump(data, open(path, "w"))
check("unknown keys are tolerated", s.load(it.id).action, "Review the scan results")
old = {"id": "att_aaaaaaaaaaaa", "action": "Call them"}
json.dump(old, open(os.path.join(s.root, "att_aaaaaaaaaaaa.json"), "w"))
o = s.load("att_aaaaaaaaaaaa")
check("a record missing newer fields takes defaults", (o.kind, o.state, o.parts), ("do", "open", []))

# -- refusal side ---------------------------------------------------------------
check("a malformed id loads as None", s.load("../etc/passwd"), None)
check("an unknown but well-formed id loads as None", s.load("att_bbbbbbbbbbbb"), None)
try:
    s.save(attention.Item(id="../escape"))
    escaped = True
except ValueError:
    escaped = False
check("saving an item whose id is not an att_ id raises", escaped, False)
open(os.path.join(s.root, "att_cccccccccccc.json"), "w").write("{not json")
check("a corrupt file loads as None", s.load("att_cccccccccccc"), None)

# -- list -----------------------------------------------------------------------
s2 = store()
a = attention.new_item(action="Call a", raised_at=10.0)
b = attention.new_item(action="Call b", raised_at=5.0)
c = attention.new_item(action="Call c", raised_at=7.0, state="done")
for x in (a, b, c):
    s2.save(x)
open(os.path.join(s2.root, "att_dddddddddddd.json"), "w").write("garbage")
open(os.path.join(s2.root, "notes.txt"), "w").write("x")
check("list skips corrupt and foreign files, oldest first",
      [i.action for i in s2.list()], ["Call b", "Call c", "Call a"])
check("list filters by state", [i.action for i in s2.list(state="open")], ["Call b", "Call a"])

# -- home -----------------------------------------------------------------------
home = tempfile.mkdtemp()
os.environ["VORI_HOME"] = home
check("default root follows VORI_HOME set after import",
      attention.AttentionStore().root, os.path.join(home, "attention"))

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
