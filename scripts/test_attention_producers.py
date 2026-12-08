#!/usr/bin/env python3
"""Attention producers (phase 2).

Run:  python scripts/test_attention_producers.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tempfile  # noqa: E402

from vori import attention, workers  # noqa: E402
from vori.summarize import action_line, follow_up_line  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  2.1 the ACTION line\n")

check("an ACTION line is parsed out, same shape as NEWS",
      action_line("Did it.\nNEWS: done\nACTION: Review the engine-switching research"),
      "Review the engine-switching research")
check("absent when the worker wrote none, with no fallback guess",
      action_line("Did it.\nNEWS: done\nFOLLOW-UP: merge task/x"), None)
check("case and list markers are tolerated",
      action_line("- action: Approve the credit spend"),
      "Approve the credit spend")
check("the LAST action line wins over a quoted instruction",
      action_line("The brief says ACTION: is optional.\nACTION: Sign in to the portal"),
      "Sign in to the portal")
check("a rambling action paragraph is distrusted",
      action_line("ACTION: " + "word " * 80), None)
check("ACTION and FOLLOW-UP are independent lines",
      (action_line("FOLLOW-UP: rebase it\nACTION: Review the mockups"),
       follow_up_line("FOLLOW-UP: rebase it\nACTION: Review the mockups")),
      ("Review the mockups", "rebase it"))
check("the worker prompt asks for ACTION and re-addresses FOLLOW-UP",
      ("\"ACTION: \"" in workers.WORKER_PROMPT
       and "whoever is running the work" in workers.WORKER_PROMPT), True)



def store() -> attention.AttentionStore:
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


RES = attention.Resolver(goal=lambda s: {"scratchpad": "stream"}.get(s, ""),
                         lane=lambda r: r.startswith("run"))

print("\n  2.2 the finish handler raises from an ACTION line\n")

s = store()
for n in range(20):
    attention.from_lane(s, handover=f"Did thing {n}.\nNEWS: it is done\n"
                        "FOLLOW-UP: merge the branch", run_id=f"run{n}",
                        slot="standard", resolver=RES)
check("20 finished lanes with NEWS and no ACTION line leave 0 items (R2)",
      len(s.list()), 0)

s = store()
o = attention.from_lane(s, handover="NEWS: x\nACTION: Review the mockups",
                        run_id="run1", slot="writeup", resolver=RES)
check("a writing lane's ACTION line raises one review item",
      (o.raised is not None, o.raised.kind, o.raised.source_id, len(s.list())),
      (True, "review", "run1", 1))

for slot, mandate in (("mechanical", "code"), ("verify", "tests"),
                      ("", "tests")):
    s = store()
    o = attention.from_lane(s, handover="NEWS: x\nACTION: Review the mockups",
                            run_id="run1", slot=slot, mandate=mandate,
                            resolver=RES)
    check(f"a {slot or mandate} lane's ACTION line raises nothing and is handed up",
          (len(s.list()), o.handed), (0, "Review the mockups"))

s = store()
o = attention.from_lane(s, handover="NEWS: x\nACTION: Review the mockups",
                        run_id="run1", slot="standard", origin="lane:run0",
                        resolver=RES)
check("a lane spawned by another lane raises nothing and is handed up",
      (len(s.list()), o.handed), (0, "Review the mockups"))

s = store()
o = attention.from_lane(s, handover="NEWS: x\nACTION: recwire finished",
                        run_id="run1", slot="standard", resolver=RES)
check("an ACTION line the door refuses is handed up, not lost",
      (len(s.list()), o.handed, bool(o.reason)), (0, "recwire finished", True))

s = store()
o = attention.from_lane(s, handover="NEWS: x\nACTION: Review the mockups",
                        run_id="ghost", slot="standard", resolver=RES)
check("a run id that resolves to no lane is refused, not raised",
      (len(s.list()), o.handed), (0, "Review the mockups"))

s = store()
check("a source kind the door does not know is refused, not raised",
      (attention.raise_item(s, action="Review x", source_kind="bogus").ok,
       len(s.list())), (False, 0))

print("\n  2.3 goal from an explicit stream or project line; lane origin\n")

from types import SimpleNamespace as NS  # noqa: E402

from vori import origin, taskctl  # noqa: E402

RES3 = attention.Resolver(
    goal=lambda s: {"scratchpad": "stream", "site": "project"}.get(s, ""),
    lane=lambda r: r.startswith("run"))
WORK = NS(project_of_line=lambda line: {"line1": "site"}.get(line, ""))

check("goal: an explicit stream is the goal",
      attention.goal_for(NS(stream="scratchpad", stream_source="explicit",
                            task_line_id="")), "scratchpad")
check("goal: a default stream is ignored",
      attention.goal_for(NS(stream="scratchpad", stream_source="default",
                            task_line_id="")), "")
check("goal: a task line resolves to its project",
      attention.goal_for(NS(stream="", stream_source="", task_line_id="line1"),
                         WORK), "site")
check("goal: an unresolved task line is no goal, never a name fallback",
      attention.goal_for(NS(stream="x", stream_source="default",
                            task_line_id="gone"), WORK), "")

s = store()
rec = NS(stream="scratchpad", stream_source="default", task_line_id="")
o = attention.from_lane(s, handover="ACTION: Review the mockups", run_id="run1",
                        slot="writeup", goal=attention.goal_for(rec),
                        resolver=RES3)
check("a default-stream lane raises with no goal",
      (o.raised.goal_id, o.raised.goal_kind), ("", ""))

s = store()
for n in range(3):
    rec = NS(stream="scratchpad", stream_source="explicit", task_line_id="")
    attention.from_lane(s, handover=f"ACTION: Review mockup {n}", run_id=f"run{n}",
                        slot="writeup", goal=attention.goal_for(rec),
                        resolver=RES3)
items = s.list()
check("three explicit-stream lanes fold into one item with three parts",
      (len(items), len(items[0].parts), items[0].goal_id), (1, 3, "scratchpad"))

check("origin: lane:<run id> round-trips and is not an ide tab",
      (origin.lane_parent(origin.lane_origin("a@1")),
       origin.lane_parent("ide:tab"), origin.ide_tab("lane:a@1")),
      ("a@1", "", ""))

check("a worker lane's process carries its run id in VORI_LANE",
      workers.Worker._extra_env(NS(rec=NS(run_id="a@1"))), {"VORI_LANE": "a@1"})

_sent = {}
_orig_request = taskctl.request
taskctl.request = lambda payload, *a, **k: (_sent.update(payload) or {"ok": True})
try:
    for env, want in (({"VORI_LANE": "a@1"}, "a@1"), ({}, None)):
        _sent.clear()
        for k in ("VORI_LANE", "VORI_IDE"):
            os.environ.pop(k, None)
        os.environ.update(env)
        taskctl.main(["spawn", "--title", "T", "lbl", "do", "it"])
        check(f"taskctl spawn passes parent_lane from VORI_LANE ({env or 'unset'})",
              _sent.get("parent_lane"), want)
finally:
    taskctl.request = _orig_request
    os.environ.pop("VORI_LANE", None)

print("\n  2.4 reminders: --due sets not_before (R10, fake clock)\n")

T0 = 1_800_000_000.0
DAY = 86400.0
from datetime import datetime  # noqa: E402
due_iso = datetime.fromtimestamp(T0 + DAY).isoformat()

s = store()
r = attention.handle({"action": "raise", "text": "Book the piano tuner",
                      "due": due_iso}, s, RES3, now=T0)
check("a dated reminder is accepted as a reminder-sourced item",
      (r["ok"], s.list()[0].source_kind, s.list()[0].kind), (True, "reminder", "do"))
check("the visible count is unchanged now",
      len(attention.ranked(s.list(), now=T0)), 0)
check("still hidden an hour before it is due",
      len(attention.ranked(s.list(), now=T0 + DAY - 3600)), 0)
check("one higher once the clock passes the due time, no restart",
      [i.action for i in attention.ranked(s.list(), now=T0 + DAY + 1)],
      ["Book the piano tuner"])

s = store()
attention.handle({"action": "raise", "text": "Review the spec"}, s, RES3, now=T0)
check("an undated raise is visible at once and is not a reminder",
      (len(attention.ranked(s.list(), now=T0)), s.list()[0].source_kind),
      (1, "conversation"))

s = store()
attention.handle({"action": "raise", "text": "Book the piano tuner",
                  "due": datetime.fromtimestamp(T0 - 60).isoformat()},
                 s, RES3, now=T0)
check("a due time already past is visible at once",
      len(attention.ranked(s.list(), now=T0)), 1)

from vori import prompts  # noqa: E402
_ptxt = open(prompts.__file__, encoding="utf-8").read()
check("the conversation prompt tells it to pass --stream for multi-lane asks",
      "pass `--stream` with the work stream they all serve" in _ptxt, True)

check("the conversation prompt covers 'remind me' with --due",
      "remind me to book the piano tuner tomorrow" in _ptxt, True)

print("\n  2.7 held-back reviews while the goal's lanes run (D3)\n")

H0 = 1_800_000_000.0
rv = attention.new_item(action="Review x", kind="review", goal_kind="stream",
                        goal_id="scratchpad", raised_at=H0)
ap = attention.new_item(action="Approve y", kind="approve", goal_kind="stream",
                        goal_id="scratchpad", raised_at=H0)
nog = attention.new_item(action="Review z", kind="review", raised_at=H0)
check("a review waits while its goal has a lane running",
      [i.action for i in attention.visible([rv, ap, nog], running_goals={"scratchpad"},
                                          now=H0 + 60)],
      ["Approve y", "Review z"])
check("it appears once the lanes have stopped",
      [i.action for i in attention.visible([rv], running_goals=set(), now=H0 + 60)],
      ["Review x"])
check("the hold is capped at 4 hours",
      [i.action for i in attention.visible(
          [rv], running_goals={"scratchpad"}, now=H0 + attention.HOLD_S + 1)],
      ["Review x"])

print("\n  the session helper itself (it swallows errors, so exercise it for real)\n")

from vori.session import VoiceSession  # noqa: E402

_lane_store = store()
_rec_ok = NS(label="recwire", run_id="run1", role="", origin="",
             stream="scratchpad", stream_source="explicit", task_line_id="",
             follow_up="")
_self = NS(_pool=NS(attention_store=lambda: _lane_store,
                    store=NS(all=lambda: [_rec_ok], find_closed=lambda r: None)))
_orig_default = attention.default_resolver
attention.default_resolver = lambda task_store=None: attention.Resolver(
    goal=lambda s: "stream" if s == "scratchpad" else "",
    lane=lambda r: r == "run1")
try:
    VoiceSession._raise_lane_action(_self, _rec_ok, "NEWS: x\nACTION: Review the mockups")
    check("the session helper raises through the door onto the lane's goal",
          [(i.action, i.goal_id, i.source_id) for i in _lane_store.list()],
          [("Review the mockups", "scratchpad", "run1")])
    _rec_bad = NS(**{**vars(_rec_ok), "origin": "lane:run0"})
    VoiceSession._raise_lane_action(_self, _rec_bad, "ACTION: Review the spec")
    check("a lane-spawned lane's line lands on follow_up, not in the store",
          (len(_lane_store.list()), "Review the spec" in _rec_bad.follow_up),
          (1, True))
finally:
    attention.default_resolver = _orig_default

print("\n  2.9 the must / must-not raise rule, and the context it runs on (§4.3.1)\n")

from vori import roles  # noqa: E402
_rendered = prompts.workers_prompt("python", roles.default_vocabulary())
for phrase in ("When you MUST raise an item", "a result I asked to see has landed",
               'I say "later", "tomorrow" or "remind me"',
               "no ACTION line is raised by you on the same turn",
               "When you MUST NOT: plain news, a failure you can retry yourself",
               "a merge or rebuild you can do yourself",
               "A failed lane is raised only when the retry needs me",
               "pass `--goal` with the goal the lane worked under"):
    check(f"the rendered conversation prompt says: {phrase[:48]}",
          phrase in _rendered, True)

_goal = "scratchpad"
_ctx_none = attention.finish_context("", None)
check("a NEWS-only lane with no goal adds no context for the conversation to act on",
      _ctx_none, "")
check("a lane that raised tells the conversation so (it must not raise it again)",
      attention.finish_context(_goal, attention.LaneOutcome(
          raised=attention.new_item(action="Review the mockups"))),
      " Goal: scratchpad. It already raised this for the user: Review the mockups.")
check("a lane whose line could not be raised hands the line and the reason over",
      attention.finish_context(_goal, attention.LaneOutcome(
          handed="Review the spec", reason="a verify lane cannot raise to the user")),
      " Goal: scratchpad. Its ACTION line was not raised (a verify lane cannot "
      "raise to the user): Review the spec.")
check("a goal alone is still passed, so a conversation raise can fold onto it",
      attention.finish_context(_goal, attention.LaneOutcome()), " Goal: scratchpad.")

s = store()
for run_id in ("run1", "run2"):
    attention.handle({"action": "raise", "text": "Review the mockups",
                      "goal": _goal, "why": f"from {run_id}"}, s, RES3)
check("two conversation raises for the same goal and kind fold into one review item",
      (len(s.list()), len(s.list()[0].parts), s.list()[0].kind), (1, 2, "review"))
check("a conversation raise with a goal that does not resolve is refused",
      attention.handle({"action": "raise", "text": "Review the mockups",
                        "goal": "nosuch"}, store(), RES3)["ok"], False)

_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "vori", "session.py"), encoding="utf-8").read()
check("both finish sites (app lane and tab lane) call the raise helper",
      _src.count("self._raise_lane_action(rec, detail)"), 2)

print()
sys.exit(0 if all(_results) else 1)
