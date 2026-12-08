#!/usr/bin/env python3
"""extensions/36 — trigger action execution, chain depth
(`vori/extensions/trigger_action.py`, Extensions design §3.4.2,
implementation task 36 `triggeraction`). Builds on task 33's
`vori/extensions/triggers.py` and `trigger_state.py`.

Guards, the task's own list:
  - a `task` action files with `source = "trigger:<slug>"` and respects
    `act_now` (queue-and-tell by default; only `act_now: true` spawns)
  - a `call` action only ever reaches the `ext` verb dispatcher, never a
    shell — a malformed verb is refused rather than guessed at
  - a `workflow` action starts a workflow via the runner, named by the
    trigger's slug as the 'by' field, and respects chain depth
  - a chain of 4 trigger-fired workflows is suppressed at depth 3
    (`CFG.TRIGGER_CHAIN_MAX`)

`FakePool` stands in for `vori.workers.WorkerPool`: this module's job is
what `trigger_action.py` does with the queue interface, not whether
`WorkerPool` itself queues correctly (a different area's tests already
cover that) — a fake keeps this test from needing real roles, worktrees or
processes.

Run:  python scripts/test_extensions_trigger_action.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


class FakePool:
    """Records every call rather than doing any of it — no process, no
    worktree, no real role lookup. `queue_task` mirrors
    `WorkerPool.queue_task`'s signature and return shape closely enough
    for `trigger_action.py` to not know the difference."""

    def __init__(self) -> None:
        self.queued: list[dict] = []
        self.spawned: list[str] = []
        self._labels: set[str] = set()

    def queue_task(self, label, prompt, *, title, executor="assistant",
                   priority="normal", source="", due="", role="",
                   project="", chain_depth=0):
        base = label
        n = 2
        while label in self._labels:
            label = f"{base}-{n}"
            n += 1
        self._labels.add(label)
        self.queued.append({
            "label": label, "prompt": prompt, "title": title,
            "executor": executor, "source": source, "chain_depth": chain_depth,
        })
        return True, label

    def run_queued(self, label, model=""):
        if label not in self._labels:
            return False, f"no task {label!r}"
        self.spawned.append(label)
        return True, "spawned"


SCHEDULE_SOURCE = {"kind": "schedule", "interval_s": 300}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import tasks
        from vori.config import CFG
        from vori.extensions import trigger_action
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # ── task action: source, and act_now ─────────────────────────────
        print("a `task` action files with source=trigger:<slug>, queue-and-tell by default")
        queue_and_tell = triggers.create_trigger(
            {"name": "Nightly digest", "trigger_source": SCHEDULE_SOURCE,
             "action": {"kind": "task", "agent": "janitor",
                        "brief": "write the nightly digest"}},
            writer=w, actor="test")

        pool = FakePool()
        result = trigger_action.run_action(
            queue_and_tell["action"], trigger_slug=queue_and_tell["slug"],
            depth=0, pool=pool)
        check("ok", result.get("ok") is True, result)
        check("nothing was spawned — queue-and-tell by default",
              result.get("spawned") is False and pool.spawned == [], result)
        check("exactly one task was queued", len(pool.queued) == 1, pool.queued)
        check("source is trigger:<slug>",
              pool.queued[0]["source"] == f"trigger:{queue_and_tell['slug']}",
              pool.queued[0])
        check("executor is the action's agent",
              pool.queued[0]["executor"] == "janitor", pool.queued[0])
        check("chain_depth is the depth it was filed at",
              pool.queued[0]["chain_depth"] == 0, pool.queued[0])

        print("\n`act_now: true` spawns without the user")
        act_now = triggers.create_trigger(
            {"name": "Urgent thing", "trigger_source": SCHEDULE_SOURCE,
             "action": {"kind": "task", "agent": "janitor",
                        "brief": "do it now", "act_now": True}},
            writer=w, actor="test")
        pool2 = FakePool()
        result2 = trigger_action.run_action(
            act_now["action"], trigger_slug=act_now["slug"], depth=0, pool=pool2)
        check("ok", result2.get("ok") is True, result2)
        check("it was spawned", result2.get("spawned") is True, result2)
        check("run_queued was actually called on the filed label",
              pool2.spawned == [result2["label"]], (pool2.spawned, result2))

        print("\na `task` action missing agent/brief is refused, not filed")
        pool3 = FakePool()
        no_brief = trigger_action.run_task_action(
            {"kind": "task", "agent": "janitor"}, trigger_slug="x", depth=0,
            pool=pool3)
        check("no brief: refused", no_brief.get("ok") is False, no_brief)
        check("nothing queued", pool3.queued == [], pool3.queued)

        # ── call action: bounded to the ext verb dispatcher ──────────────
        print("\na `call` action only ever reaches the ext verb dispatcher")
        seen_reqs: list[dict] = []

        def fake_on_ext(req):
            seen_reqs.append(req)
            return {"ok": True, "items": []}

        call_row = triggers.create_trigger(
            {"name": "List everything", "trigger_source": SCHEDULE_SOURCE,
             "action": {"kind": "call", "verb": "ext list"}},
            writer=w, actor="test")
        result3 = trigger_action.run_action(
            call_row["action"], trigger_slug=call_row["slug"], depth=0,
            on_ext=fake_on_ext)
        check("ok", result3.get("ok") is True, result3)
        check("the dispatcher was reached exactly once", len(seen_reqs) == 1, seen_reqs)
        check("the action code is the verb's tail",
              seen_reqs[0].get("action") == "list", seen_reqs[0])

        print("\nextra fields on the action ride along into the request")
        seen_reqs.clear()
        call_row2 = triggers.create_trigger(
            {"name": "Enable a surface", "trigger_source": SCHEDULE_SOURCE,
             "action": {"kind": "call", "verb": "ext surface enable",
                        "slug": "my-surface"}},
            writer=w, actor="test")
        trigger_action.run_action(
            call_row2["action"], trigger_slug=call_row2["slug"], depth=0,
            on_ext=fake_on_ext)
        check("action code joins the words after ext with hyphens",
              seen_reqs[0].get("action") == "surface-enable", seen_reqs)
        check("the slug field rode along",
              seen_reqs[0].get("slug") == "my-surface", seen_reqs)

        print("\na malformed verb is refused rather than guessed at — never a shell")
        real_calls: list = []
        import subprocess
        orig_popen = subprocess.Popen
        subprocess.Popen = lambda *a, **k: real_calls.append((a, k)) or (_ for _ in ()).throw(
            AssertionError("subprocess.Popen must never be called from a call action"))
        try:
            broken = trigger_action.run_call_action(
                {"kind": "call", "verb": "rm -rf /"}, on_ext=fake_on_ext)
            check("refused", broken.get("ok") is False, broken)
            check("no shell call was ever attempted", real_calls == [], real_calls)
            check("the dispatcher was never reached for a bad verb",
                  len(seen_reqs) == 1, seen_reqs)  # unchanged from the prior check
        finally:
            subprocess.Popen = orig_popen

        # ── workflow action: starts via the runner ─────────────────────────
        print("\na `workflow` action starts a workflow with the trigger as the 'by'")
        workflow_trigger = triggers.create_trigger(
            {"name": "Nightly workflow", "trigger_source": SCHEDULE_SOURCE,
             "action": {"kind": "workflow", "workflow": "some-workflow"}},
            writer=w, actor="test")
        check("trigger created", workflow_trigger is not None, workflow_trigger)

        class FakeRunner:
            def __init__(self):
                self.started = []

            def begin(self, slug, *, inputs=None, by="voice", actor=""):
                self.started.append({"slug": slug, "inputs": inputs, "by": by, "actor": actor})
                from vori.extensions import workflow_runner
                run_id = f"{slug}@123456"
                return workflow_runner.Run(run_id=run_id, workflow=slug, by=by)

        fake_runner = FakeRunner()
        result = trigger_action.run_action(
            workflow_trigger["action"], trigger_slug=workflow_trigger["slug"],
            depth=0, runner=fake_runner)
        check("ok", result.get("ok") is True, result)
        check("workflow was started", len(fake_runner.started) == 1, fake_runner.started)
        check("the trigger is named as the 'by'",
              fake_runner.started[0]["by"] == f"trigger:{workflow_trigger['slug']}",
              fake_runner.started[0])
        check("run_id is in the result", result.get("run_id") is not None, result)

        print("\nworkflow actions chain at the same depth as tasks")
        fake_runner2 = FakeRunner()
        result2 = trigger_action.run_action(
            workflow_trigger["action"], trigger_slug=workflow_trigger["slug"],
            depth=CFG.TRIGGER_CHAIN_MAX, runner=fake_runner2)
        check("depth 3 is suppressed",
              result2.get("ok") is False
              and result2.get("code") == "chain_depth", result2)
        check("nothing was started", len(fake_runner2.started) == 0, fake_runner2.started)

        # ── chain depth ────────────────────────────────────────────────
        print(f"\na chain of 4 trigger-fired tasks is suppressed at depth "
              f"{CFG.TRIGGER_CHAIN_MAX} (CFG.TRIGGER_CHAIN_MAX={CFG.TRIGGER_CHAIN_MAX})")
        chain_pool = FakePool()
        chain_action = {"kind": "task", "agent": "janitor", "brief": "hop"}
        last_result = None
        for depth in range(CFG.TRIGGER_CHAIN_MAX + 1):
            last_result = trigger_action.run_task_action(
                chain_action, trigger_slug="chain", depth=depth, pool=chain_pool)
            if depth < CFG.TRIGGER_CHAIN_MAX:
                check(f"depth {depth} files fine", last_result.get("ok") is True, last_result)
            else:
                check(f"depth {depth} is suppressed",
                      last_result.get("ok") is False
                      and last_result.get("code") == "chain_depth", last_result)
        check("exactly TRIGGER_CHAIN_MAX tasks were actually filed",
              len(chain_pool.queued) == CFG.TRIGGER_CHAIN_MAX, chain_pool.queued)

        note_tail = tasks.note_tail(20)
        check("the suppression was logged",
              any("suppressed: chain depth" in line for line in note_tail), note_tail)

        print("\n`depth_after` reads a task's own chain_depth back for the next hop")
        rec = tasks.TaskRecord(label="x", chain_depth=2)
        check("one more than the finished task's own depth",
              trigger_action.depth_after(rec) == 3, trigger_action.depth_after(rec))
        plain = tasks.TaskRecord(label="y")
        check("an ordinary (non-trigger) task starts the next hop at 1",
              trigger_action.depth_after(plain) == 1, trigger_action.depth_after(plain))

        print("\nan `attention` action raises one item for the user, through the door")
        from vori import attention
        from vori.extensions import triggers as trig_mod
        att_store = attention.AttentionStore(
            root=os.path.join(tempfile.mkdtemp(), "attention"))
        res = trigger_action.run_attention_action(
            {"kind": "attention", "action": "Review the weekly digest",
             "why": "it lands on Mondays"},
            trigger_slug="weekly-digest", store=att_store)
        items = att_store.list()
        check("a good action raises exactly one item sourced to the trigger",
              res.get("ok") is True and len(items) == 1
              and items[0].source_kind == "trigger"
              and items[0].source_id == "weekly-digest"
              and items[0].kind == "review", (res, items))
        res = trigger_action.run_attention_action(
            {"kind": "attention", "action": "The digest finished"},
            trigger_slug="weekly-digest", store=att_store)
        check("a report-shaped sentence is refused at fire time, not raised",
              res.get("ok") is False and res.get("code") == "invalid"
              and len(att_store.list()) == 1, res)
        class _PoolWithStore:
            def attention_store(self_inner):
                return att_store
        res = trigger_action.run_action(
            {"kind": "attention", "action": "Approve the credit spend"},
            trigger_slug="spend", pool=_PoolWithStore())
        check("run_action dispatches the attention kind to the pool's store",
              res.get("ok") is True and len(att_store.list()) == 2, res)

        problems, _w = trig_mod._validate_action(
            {"kind": "attention", "action": "Review the weekly digest"})
        check("save accepts a well-formed attention action", problems == [], problems)
        problems, _w = trig_mod._validate_action(
            {"kind": "attention", "action": "The digest finished"})
        check("save refuses an action sentence that reports", len(problems) == 1
              and "action.action" in problems[0], problems)
        problems, _w = trig_mod._validate_action({"kind": "attention"})
        check("save refuses an attention action with no sentence",
              len(problems) == 1 and "required" in problems[0], problems)
        problems, _w = trig_mod._validate_action(
            {"kind": "attention", "action": "Review the digest",
             "goal": "no-such-stream-anywhere"})
        check("save refuses a goal that does not resolve",
              len(problems) == 1 and "action.goal" in problems[0], problems)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
