#!/usr/bin/env python3
"""extensions/35 — `task_finished` and `file_change` trigger sources
(`vori/extensions/trigger_sources.py`, Extensions design §3.4.3,
implementation task 35 `triggersources`).

Guards, the spec's own list first:
  - a `task_finished` trigger fires on the right branch (`finished`,
    `failed`, `cancelled`), filtered by `states`, `label` glob, `role` and
    `project`, and a disabled trigger never fires
  - a session with no `task_finished` triggers defined behaves identically
    to before — driven through `VoiceSession._on_worker_event` itself, the
    same funnel `session.py` names, with a fake outbound that records what
    would have been said
  - a `file_change` trigger on a repo fires when `HEAD` moves and not
    otherwise, including: the first poll never fires (baseline only), a
    poll before `poll_s` elapses is a no-op, and a glob target behaves the
    same way over mtime+size
  - the existing session/janitor tests still pass (run separately by the
    harness — this file only proves this module's own contract)

Run:  python scripts/test_extensions_trigger_sources.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


TASK_FINISHED_ACTION = {"kind": "task", "agent": "janitor", "brief": "do a thing"}


def _fixture_git(*argv: str, cwd: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout


def _fixture_repo() -> str:
    d = tempfile.mkdtemp()
    _fixture_git("init", "-q", "-b", "main", cwd=d)
    _fixture_git("config", "user.email", "test@example.com", cwd=d)
    _fixture_git("config", "user.name", "Test", cwd=d)
    with open(os.path.join(d, "README.md"), "w") as f:
        f.write("hello\n")
    _fixture_git("add", "README.md", cwd=d)
    _fixture_git("commit", "-q", "-m", "init", cwd=d)
    return d


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import tasks
        from vori.extensions import trigger_sources
        from vori.extensions import trigger_state
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        def make(name: str, states, *, label="", role="", project="",
                  enabled=True) -> str:
            trigger_source = {"kind": "task_finished", "states": states}
            if label:
                trigger_source["label"] = label
            if role:
                trigger_source["role"] = role
            if project:
                trigger_source["project"] = project
            row = triggers.create_trigger(
                {"name": name, "trigger_source": trigger_source,
                 "action": dict(TASK_FINISHED_ACTION), "enabled": enabled},
                writer=w, actor="test")
            return row["slug"]

        # ── task_finished: fires on the right branch ─────────────────────
        print("a task_finished trigger fires on the branch it names, not the others")
        slug = make("On finish", ["finished"])
        rec = tasks.TaskRecord(label="micswap", status=tasks.FINISHED)
        check("fires on finished",
              trigger_sources.check_task_finished("finished", rec, "") == [slug])
        check("does not fire on failed",
              trigger_sources.check_task_finished("failed", rec, "") == [])
        check("does not fire on cancelled",
              trigger_sources.check_task_finished("cancelled", rec, "") == [])
        check("last_fired_at was stamped in trigger_state",
              trigger_state.get(slug).get("last_fired_at", 0) > 0,
              trigger_state.get(slug))
        triggers.delete_trigger(slug, writer=w, actor="test")

        print("\nstates accepts more than one, and a disabled trigger never fires")
        slug2 = make("On end", ["failed", "cancelled"])
        check("fires on failed",
              trigger_sources.check_task_finished("failed", rec, "") == [slug2])
        check("fires on cancelled",
              trigger_sources.check_task_finished("cancelled", rec, "") == [slug2])
        check("does not fire on finished (not in states)",
              trigger_sources.check_task_finished("finished", rec, "") == [])
        triggers.update_trigger(slug2, {"enabled": False}, writer=w, actor="test")
        check("a disabled trigger never fires",
              trigger_sources.check_task_finished("failed", rec, "") == [])
        triggers.delete_trigger(slug2, writer=w, actor="test")

        # ── task_finished: label / role / project narrowing ──────────────
        print("\nlabel is a glob, role and project are exact")
        slug3 = make("Auth watcher", ["finished"], label="auth-*")
        auth_rec = tasks.TaskRecord(label="auth-fix", status=tasks.FINISHED)
        other_rec = tasks.TaskRecord(label="unrelated", status=tasks.FINISHED)
        check("a matching label fires",
              trigger_sources.check_task_finished("finished", auth_rec, "") == [slug3])
        check("a non-matching label does not fire",
              trigger_sources.check_task_finished("finished", other_rec, "") == [])
        triggers.delete_trigger(slug3, writer=w, actor="test")

        slug4 = make("Specialist watcher", ["finished"], role="specialist")
        spec_rec = tasks.TaskRecord(label="x", status=tasks.FINISHED, role="specialist")
        lead_rec = tasks.TaskRecord(label="y", status=tasks.FINISHED, role="lead")
        check("a matching role fires",
              trigger_sources.check_task_finished("finished", spec_rec, "") == [slug4])
        check("a non-matching role does not fire",
              trigger_sources.check_task_finished("finished", lead_rec, "") == [])
        triggers.delete_trigger(slug4, writer=w, actor="test")

        # The trigger's project filter matches through task_line_id now —
        # TaskRecord.project is gone (unified-state Phase 6) — so this
        # needs a Work handle to resolve against.
        from vori import work as work_mod

        class ProjectFakeWork:
            def __init__(self, by_id: dict[str, str]) -> None:
                self.by_id = by_id

            def project_of_line(self, task_line_id: str) -> str:
                return self.by_id.get(task_line_id, "")

        work_mod.set_current(ProjectFakeWork({
            "line-redesign": "extensions-redesign", "line-other": "something-else",
        }))
        try:
            slug5 = make("Project watcher", ["finished"], project="extensions-redesign")
            proj_rec = tasks.TaskRecord(label="z", status=tasks.FINISHED,
                                        task_line_id="line-redesign")
            other_proj_rec = tasks.TaskRecord(label="z2", status=tasks.FINISHED,
                                              task_line_id="line-other")
            check("a matching project fires",
                  trigger_sources.check_task_finished("finished", proj_rec, "") == [slug5])
            check("a non-matching project does not fire",
                  trigger_sources.check_task_finished("finished", other_proj_rec, "") == [])
            triggers.delete_trigger(slug5, writer=w, actor="test")
        finally:
            work_mod.set_current(None)

        # ── a session with none defined behaves identically to before ────
        print("\na session with no task_finished triggers behaves identically to before")

        class FakeOutbound:
            def __init__(self):
                self.pushed: list[str] = []

            def push(self, line, **kw):
                self.pushed.append(line)

            def drop_ref(self, *a, **kw):
                pass

            def drop_tag(self, *a, **kw):
                pass

        from vori.session import VoiceSession

        sstore = tasks.TaskStore(root=tempfile.mkdtemp())
        ob = FakeOutbound()
        fake_self = types.SimpleNamespace(
            _pool=types.SimpleNamespace(store=sstore), _outbound=ob, _work=None)
        # the finish handler now calls the real attention raise helper; it
        # swallows errors, so binding it to this bare fake is safe
        fake_self._raise_lane_action = (
            lambda rec, detail: VoiceSession._raise_lane_action(fake_self, rec, detail))

        finished_rec = tasks.TaskRecord(label="quiet-finish", status=tasks.FINISHED)
        sstore.save(finished_rec)
        VoiceSession._on_worker_event(fake_self, "finished", finished_rec, "done")
        check("finished still announces the completion",
              any("quiet-finish" in line and "finished" in line for line in ob.pushed),
              ob.pushed)

        ob.pushed.clear()
        failed_rec = tasks.TaskRecord(label="quiet-fail", status=tasks.FAILED)
        sstore.save(failed_rec)
        VoiceSession._on_worker_event(fake_self, "failed", failed_rec, "boom")
        check("failed still announces the failure",
              any("quiet-fail" in line for line in ob.pushed), ob.pushed)

        ob.pushed.clear()
        cancelled_rec = tasks.TaskRecord(label="quiet-cancel", status=tasks.CANCELLED)
        sstore.save(cancelled_rec)
        VoiceSession._on_worker_event(fake_self, "cancelled", cancelled_rec, "superseded")
        check("cancelled raises nothing and pushes no line",
              ob.pushed == [], ob.pushed)

        # ── L1: a tick attempt is always logged, matched or not ──────────
        # The tick moved off the `finished` EVENT and onto the registry's
        # save hook (task-core-design.md step 4), so it is driven here
        # through the session's listener rather than `_on_worker_event`.
        # L1's promise is unchanged and still checked: the attempt is never
        # silent. The tick's own behaviour is scripts/test_task_tick.py.
        print("\na tick attempt is always logged, matched or not")
        from vori import tasklog
        tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

        class FakeWork:
            # Match the current Work contract used by the save listener:
            # resolution is by task_line_id alone (unified-state Phase 1).
            def project_of_line(self, task_line_id):
                return "billing-core" if task_line_id else ""

            def tick_task(self, project, title, *, task_line_id="",
                          done=True, actor="vori"):
                return title == "Move retry ownership"

        # a real (unbooted) shell, not a namespace: the listener leans on
        # the session's own helpers to resolve the line
        fake_work_self = VoiceSession.__new__(VoiceSession)
        fake_work_self._work = FakeWork()
        fake_work_self._tick_misses = {}
        fake_work_self._state_projects = None    # the slice push no-ops

        matched_rec = tasks.TaskRecord(label="tick-match", status=tasks.FINISHED,
                                        task_line_id="line-billing-1",
                                        title="Move retry ownership")
        VoiceSession._on_task_record_saved(fake_work_self, matched_rec, tasks.RUNNING)
        rows = tasklog.read()
        check("the matched attempt is logged",
              any(r.get("kind") == "tick_task" and r.get("outcome") == "matched"
                  and r.get("project") == "billing-core"
                  and r.get("title") == "Move retry ownership" for r in rows), rows)

        missed_rec = tasks.TaskRecord(label="tick-miss", status=tasks.FINISHED,
                                       task_line_id="line-billing-2",
                                       title="Never written anywhere")
        VoiceSession._on_task_record_saved(fake_work_self, missed_rec, tasks.RUNNING)
        rows = tasklog.read()
        check("the missed attempt is logged too, not just discarded",
              any(r.get("kind") == "tick_task" and r.get("outcome") == "not-matched"
                  and r.get("title") == "Never written anywhere" for r in rows), rows)

        # ── file_change: fires when HEAD moves, not otherwise ────────────
        print("\na file_change trigger on a repo fires when HEAD moves and not otherwise")
        repo = _fixture_repo()
        fc_slug = triggers.create_trigger(
            {"name": "Repo watcher",
             "trigger_source": {"kind": "file_change", "target": repo, "poll_s": 60},
             "action": dict(TASK_FINISHED_ACTION)},
            writer=w, actor="test")["slug"]

        t0 = 1_000_000.0
        check("the first poll never fires — it only sets the baseline",
              trigger_sources.poll_file_change_triggers(now=t0) == [])
        check("polling again before poll_s elapses is a no-op",
              trigger_sources.poll_file_change_triggers(now=t0 + 1) == [])

        with open(os.path.join(repo, "README.md"), "a") as f:
            f.write("more\n")
        _fixture_git("commit", "-q", "-am", "second commit", cwd=repo)

        check("still a no-op before poll_s even though HEAD moved",
              trigger_sources.poll_file_change_triggers(now=t0 + 30) == [])
        check("fires once poll_s has elapsed and HEAD moved",
              trigger_sources.poll_file_change_triggers(now=t0 + 60) == [fc_slug])
        check("does not fire again with nothing new changed",
              trigger_sources.poll_file_change_triggers(now=t0 + 120) == [])
        triggers.delete_trigger(fc_slug, writer=w, actor="test")

        print("\na file_change trigger on a glob behaves the same way over mtime+size")
        glob_dir = tempfile.mkdtemp()
        watched = os.path.join(glob_dir, "watched.txt")
        with open(watched, "w") as f:
            f.write("v1\n")
        glob_slug = triggers.create_trigger(
            {"name": "Glob watcher",
             "trigger_source": {"kind": "file_change",
                                 "target": os.path.join(glob_dir, "*.txt"),
                                 "poll_s": 60},
             "action": dict(TASK_FINISHED_ACTION)},
            writer=w, actor="test")["slug"]

        check("the first poll never fires",
              trigger_sources.poll_file_change_triggers(now=t0) == [])
        check("no change, no fire",
              trigger_sources.poll_file_change_triggers(now=t0 + 60) == [])
        with open(watched, "w") as f:
            f.write("v2, a different size\n")
        check("a changed file fires once poll_s has elapsed",
              trigger_sources.poll_file_change_triggers(now=t0 + 120) == [glob_slug])
        triggers.delete_trigger(glob_slug, writer=w, actor="test")

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
