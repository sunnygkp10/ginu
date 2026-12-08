#!/usr/bin/env python3
"""Workflow redesign X4: every payload the New-trigger form can send passes
the server's own validator, and the old blank stub is refused.

`vori-web/src/extensions/triggers/createPayloads.json` is shared with
`createPayload.test.ts`, which proves the web builder produces each `fields`
entry from its `form`. This test feeds the same `fields` to
`triggers._validate_area_fields` — the function `create_trigger` runs — so
"the form cannot send something the server refuses" is checked from both ends.

Guards:
  1. Every `valid` entry yields no problems (warnings, e.g. an unknown
     workflow reference, are allowed: they never refuse a save).
  2. Every `invalid` entry is refused, and each named problem appears.
  3. The old stub specifically is refused for the interval (the error the
     user saw) and for the missing task brief.
  4. A `valid` entry made invalid by dropping its interval is refused
     (red-proof: the test can fail).

Run:  python scripts/test_trigger_create_payloads.py
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile

os.environ["VORI_HOME"] = tempfile.mkdtemp()
os.environ["VORI_VERIFY"] = "0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from datetime import datetime, timedelta  # noqa: E402

from vori.extensions import triggers  # noqa: E402

FIXTURE = os.path.join(ROOT, "vori-web", "src", "extensions", "triggers", "createPayloads.json")
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def future() -> str:
    when = datetime.now().astimezone().replace(microsecond=0) + timedelta(days=2)
    return when.isoformat()


def realise(fields: dict) -> dict:
    out = copy.deepcopy(fields)
    src = out.get("trigger_source") or {}
    if src.get("at") == "__FUTURE__":
        src["at"] = future()
    return out


def validate(fields: dict) -> tuple[list[str], list[str]]:
    env = {
        "kind": triggers.KIND,
        "name": fields.get("name"),
        "trigger_source": fields.get("trigger_source"),
        "action": fields.get("action"),
    }
    if fields.get("condition") is not None:
        env["condition"] = fields["condition"]
    return triggers._validate_area_fields(env)


with open(FIXTURE) as fh:
    DATA = json.load(fh)

print("valid payloads")
check("the fixture has at least one entry per 'when' and per 'do'",
      {c["form"]["when"]["kind"] for c in DATA["valid"]}
      >= {"every", "at", "task_finished", "startup", "file_change"}
      and {c["form"]["do"]["kind"] for c in DATA["valid"]} >= {"workflow", "task", "attention"})
for case in DATA["valid"]:
    problems, _warnings = validate(realise(case["fields"]))
    check(case["label"], not problems, "; ".join(problems))

print("invalid payloads")
for case in DATA["invalid"]:
    problems, _ = validate(realise(case["fields"]))
    joined = " | ".join(problems)
    check(f"{case['label']}: refused", bool(problems))
    for needle in case["problems"]:
        check(f"  names {needle}", needle in joined, joined)

print("the old stub")
stub = DATA["invalid"][0]["fields"]
problems, _ = validate(stub)
check("refused with the interval message the user saw",
      any("interval_s: required" in p for p in problems), "; ".join(problems))

print("red-proof: a valid payload with its interval removed is refused")
broken = realise(DATA["valid"][0]["fields"])
del broken["trigger_source"]["interval_s"]
problems, _ = validate(broken)
check("refused", any("interval_s" in p for p in problems), "; ".join(problems))

print("FAILED" if FAILED else "all ok", FAILED or "")
sys.exit(1 if FAILED else 0)
