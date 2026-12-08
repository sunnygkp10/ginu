#!/usr/bin/env python3
"""The attention model's mechanics, checked without audio or a model.
docs/attention-model.md in code: a user turn drains the queue instead of
competing with it (§3, the hana fix), narration is a per-task flag whose
pending lines die the moment silence is asked for (§7), the priority ladder
reads blocked → completions → narration (§8), spawn flags parse in either
position (the --model-after-label bug seen live), the per-turn
mode marker rides the suffix (§5), and every model is chosen, never
inherited (§6).

Run:  .venv/bin/python scripts/test_attention.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  a user turn drains the queue (§3)\n")

from vori import outbound, policy

q = outbound.OutboundQueue()
q.push("an old idea", source=outbound.BANKED)
q.push("adding the retry wrapper", source=outbound.NARRATION,
       priority=policy.NARRATION, tag="auth")
q.push("the 'auth' task hit a wall", source=outbound.TASK,
       priority=policy.ROUTINE, tag="auth")
time.sleep(0.01)
q.push("the 'auth' task finished: retry wrapper landed", source=outbound.TASK,
       priority=policy.ROUTINE, tag="auth")
q.push("a fact with no tag", source=outbound.REPORT)

q.user_turn()
check("banked ideas die", any("old idea" in i.text for i in q._items), False)
check("narration dies", any(i.source == outbound.NARRATION
                            for i in q._items), False)
auth = [i for i in q._items if i.tag == "auth"]
check("task facts collapse to the newest per tag", len(auth), 1)
check("...and it is the newest", "finished" in auth[0].text, True)
check("untagged facts survive", any("no tag" in i.text for i in q._items), True)

print("\n  narration off drops only narration (§7)\n")

q2 = outbound.OutboundQueue()
q2.push("about to refactor the gate", source=outbound.NARRATION,
        priority=policy.NARRATION, tag="barge")
q2.push("the 'barge' task finished", source=outbound.TASK,
        priority=policy.ROUTINE, tag="barge")
q2.drop_tag("barge", source=outbound.NARRATION)
check("narration for the tag is gone",
      any(i.source == outbound.NARRATION for i in q2._items), False)
check("the completion survives",
      any(i.source == outbound.TASK for i in q2._items), True)
q2.drop_tag("barge")
check("an untargeted drop clears the tag entirely", len(q2), 0)

print("\n  the ladder (§8)\n")

check("narration sits below completions",
      policy.NARRATION < policy.ROUTINE, True)
check("completions sit below blocked",
      policy.ROUTINE < policy.ATTENTION, True)
check("a blocked worker outranks a finished one",
      policy.priority(status="blocked") > policy.priority(status="finished"),
      True)

print("\n  spawn flags parse in either position\n")

from vori import taskctl

captured: list[dict] = []
# taskctl adds the caller's cwd to every spawn (placement); not what these assert
taskctl.request = lambda payload, **kw: (captured.append({k: x for k, x in payload.items() if k != "cwd"})
                                         or {"ok": True})

taskctl.main(["spawn", "--title", "Read the gate", "--model", "light",
              "echo", "read", "the", "gate"])
check("flags before the label", captured[-1],
      {"verb": "spawn", "title": "Read the gate", "model": "light",
       "label": "echo", "prompt": "read the gate"})

taskctl.main(["spawn", "echo2", "--title", "Read the gate", "--model",
              "light", "--narrate", "read", "the", "gate"])
check("flags after the label — the live bug", captured[-1],
      {"verb": "spawn", "title": "Read the gate", "model": "light",
       "narrate": True, "label": "echo2", "prompt": "read the gate"})

taskctl.main(["spawn", "echo3", "--title", "Explain flags", "explain",
              "--model", "flags", "in", "prose"])
check("flags inside the prompt stay prose", captured[-1]["prompt"],
      "explain --model flags in prose")

taskctl.main(["narrate", "echo", "off"])
check("the narrate verb", captured[-1],
      {"verb": "narrate", "label": "echo", "state": "off"})

print("\n  the mode marker rides the suffix (§5)\n")

from vori.prompts import MODES, mode_marker

check("a plain turn is tagged", mode_marker("voice"), "[mode: voice]")
check("the switch turn says so", mode_marker("text", switched_from="voice"),
      "[mode: text — just switched from voice]")
check("both rule sets are in the cached prompt",
      "VOICE mode" in MODES and "TEXT mode" in MODES, True)
check("the marker is explained up front", "[mode:" in MODES, True)

print("\n  every model is chosen (§6)\n")

from vori import models
from vori.config import CFG

_saved = CFG.MODEL, CFG.WORKER_MODEL
CFG.MODEL = CFG.WORKER_MODEL = ""
check("main resolves to the adapter's pick, not the CLI default",
      models.resolve(models.MAIN), "opus")
check("worker resolves to the adapter's pick",
      models.resolve(models.WORKER), "sonnet")
check("a tier maps through the adapter", models.for_worker("light"), "haiku")
check("an adapter alias passes through", models.for_worker("fable"), "fable")
check("empty spec means the worker default", models.for_worker(""), "sonnet")
CFG.MODEL = "deep"
check("user override may speak in tiers", models.resolve(models.MAIN), "opus")
CFG.MODEL, CFG.WORKER_MODEL = _saved

print("\n  the janitor clears only finished history (§10)\n")

from vori import janitor, tasklog, tasks

with tempfile.TemporaryDirectory() as tmp:
    # TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
    # on every status change; route it to scratch so this doesn't leave fake
    # rows in the user's real task log.
    old_tasklog_path = tasklog.PATH
    tasklog.PATH = os.path.join(tmp, "task-log.jsonl")
    store = tasks.TaskStore(root=tmp)
    old = tasks.TaskRecord(label="done-long-ago", status=tasks.FINISHED)
    store.save(old)
    rec = store.load("done-long-ago")
    rec.updated_at = time.time() - (CFG.JANITOR_PRUNE_H + 1) * 3600
    # closed_at is the human "I've seen this" door out of the attention
    # queue — an old FINISHED record that
    # nobody has closed stays live no matter its age, so pruning it here
    # requires closing it first, same as a real reviewer would.
    rec.closed_at = rec.updated_at
    import json as _json
    from dataclasses import asdict
    with open(os.path.join(tmp, "done-long-ago.json"), "w") as f:
        _json.dump(asdict(rec), f)
    store.save(tasks.TaskRecord(label="fresh", status=tasks.FINISHED))
    store.save(tasks.TaskRecord(label="open-one", status=tasks.RUNNING))
    janitor.clear_finished(store)
    left = {r.label for r in store.all()}
    check("stale finished record pruned", "done-long-ago" in left, False)
    check("fresh finished record kept", "fresh" in left, True)
    check("open record untouched", "open-one" in left, True)
    tasklog.PATH = old_tasklog_path

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
