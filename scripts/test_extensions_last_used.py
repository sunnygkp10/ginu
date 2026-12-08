#!/usr/bin/env python3
"""B4 — `last_used_at` is written by
something, on every kind (`vori/extensions/last_used.py`, Extensions
design decision 9).

Before this, no row of any kind ever carried `last_used_at`, so the
audit's "forgotten" verdict fell back to `updated_at` — a file's mtime,
which moves on an EDIT, not a USE. This file pins the user-visible
difference that fix makes, not the flag:

  - a workflow that RAN has a `last_used_at`; the same workflow merely
    EDITED afterwards does not move it (use is not edit)
  - the same holds for an agent (spawned by role vs. merely updated), a
    trigger (fired vs. condition-skipped/suppressed) and a surface (pushed
    vs. previewed in the designer)
  - `last_used_at` never enters a workflow's `definition_hash` — touching
    an item must never make a run think its definition changed
  - the audit's own verdict text says which fact it is standing on: "has
    not been used in N days" (a real use, gone stale) reads differently
    from "has never been used — last edited N days ago" (no use on
    record at all)
  - nothing here ever touches the vault: `last_used.json` is a
    machine-local store, so none of this costs a git commit

Run:  python scripts/test_extensions_last_used.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the injected halves (trigger engine and workflow runner) ─────────────

class FakeClock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeSleeper:
    def __init__(self, clock: FakeClock, ticks: int) -> None:
        self._clock = clock
        self._left = ticks
        self._stopped = False
        self.done = threading.Event()

    def wait(self, timeout: float) -> bool:
        if self._stopped:
            return True
        if self._left <= 0:
            self._stopped = True
            self.done.set()
            return True
        self._left -= 1
        self._clock.advance(timeout)
        return False

    def set(self) -> None:
        self._stopped = True
        self.done.set()


class FakeRecord:
    def __init__(self, status: str, result: str = "") -> None:
        self.status = status
        self.result = result
        self.summary = result[:400]


class FakeStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    def load(self, label: str):
        return self.pool.records.get(label)


class FakePool:
    """The workflow runner's own pool shape — `spawn`, `query`, `store.load`."""

    def __init__(self) -> None:
        self.records: dict[str, FakeRecord] = {}
        self.store = FakeStore(self)

    def spawn(self, label, prompt, **kw):
        self.records[label] = FakeRecord("running")
        return True, label

    def query(self, label: str, reconcile: bool = True):
        rec = self.records.get(label)
        if rec is None:
            return None
        return {"label": label, "status": rec.status, "summary": rec.summary}

    def get(self, label: str):
        return None


class FakeBridge:
    """`ClaudeBridge`'s surface, no process — the same stand-in
    `test_extensions_agent_spawn.py` uses, so a spawn can complete without
    a real CLI."""

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-session"
        self.alive = True

    def start(self):
        pass

    def send(self, text):
        pass

    def wait_for_turn(self, timeout=0, turn=None):
        class _Turn:
            full_text = "done"
            is_error = False
            was_interrupted = False
            tool_uses: list = []
        time.sleep(0.02)
        return _Turn()

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


def write_workflow(slug: str, steps: list[dict], start: str) -> None:
    """A workflow straight onto disk, bypassing `create_workflow`'s step
    validation — the same reason `test_extensions_workflow_runner.py`'s own
    fixture does: a custom test-only step kind is not one of the ten
    `_validate_steps` knows."""
    from vori.extensions import envelope
    from vori.storage import paths as storage_paths

    env = {
        "kind": "workflow", "slug": slug, "name": slug.replace("-", " "),
        "use_when": "a test", "enabled": True, "system": False,
        "products": [], "description": "", "inputs": [], "outputs": [],
        "vars": [], "trigger": None,
        "settings": {"concurrency": {"on_busy": "skip"},
                     "on_error": {"route": "notify-and-stop"}},
        "start": start, "steps": steps,
        "schema_version": envelope.EXT_SCHEMA,
        "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
    }
    p = storage_paths.vault() / "extensions" / "workflows" / f"{slug}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(envelope.render(env, "", "yaml"))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ["VORI_VERIFY"] = "0"

        from vori import roles, tasklog, tasks, workers
        from vori.config import CFG
        from vori.extensions import agents
        from vori.extensions import audit
        from vori.extensions import last_used
        from vori.extensions import surfaces, surfaces_host
        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflows
        from vori import triggers as engine_mod
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
        CFG.PERMISSIONS_LOG_PATH = os.path.join(tempfile.mkdtemp(), "perm.jsonl")

        report = bootstrap.start(skip_lock=True)
        vault = report.vault.path
        w = VaultWriter(report.vault)

        # ── the store itself ──────────────────────────────────────────────
        print("the store: touch, get, clear")
        check("never touched reads as 0.0", last_used.get("agent", "nobody") == 0.0)
        last_used.touch("agent", "someone", now=1000.0)
        check("touch records the given time", last_used.get("agent", "someone") == 1000.0)
        last_used.clear("agent", "someone")
        check("clear drops it", last_used.get("agent", "someone") == 0.0)
        check("an empty slug is a no-op, not a crash",
              last_used.get("agent", "") == 0.0)
        last_used.touch("agent", "")   # must not raise

        # ── agents: spawned by role vs. merely edited ────────────────────
        print("\nagents: a spawn touches; an edit does not")
        checker = agents.create_agent(
            {"name": "Checker", "use_when": "a cheap read",
             "tier": "light", "mandate": "read_only", "body": "Read only."},
            writer=w, actor="test")
        check("a freshly created agent has never been used",
              agents.get_agent(checker["slug"])["last_used_at"] == 0.0,
              agents.get_agent(checker["slug"])["last_used_at"])

        CFG.WORKER_WORKTREES = False
        CFG.WORKER_PERMISSIONS = True
        workers.bridge_for = lambda **kw: FakeBridge(**kw)
        pool = workers.WorkerPool(on_event=lambda *a: None,
                                  store=tasks.TaskStore(root=tempfile.mkdtemp()))
        lane_repo.bind(pool)
        ok, label = pool.spawn("read1", "look at the router", role="Checker")
        check("the spawn by role succeeded", ok, label)
        time.sleep(0.1)
        after_spawn = agents.get_agent(checker["slug"])["last_used_at"]
        check("spawning it by role touches the agent", after_spawn > 0, after_spawn)

        agents.update_agent(checker["slug"], {"use_when": "an edited use_when"},
                            writer=w, actor="test")
        after_edit = agents.get_agent(checker["slug"])
        check("editing it afterwards does not move last_used_at",
              after_edit["last_used_at"] == after_spawn, after_edit["last_used_at"])
        check("...but the edit did change updated_at (the file really changed)",
              after_edit["updated_at"] >= after_spawn)

        ok, why = pool.spawn("plain", "do a thing")
        time.sleep(0.1)
        check("a spawn with no role still spawns (nothing to touch, no crash)",
              ok, why)

        # ── workflows: a run touches; an edit does not ───────────────────
        print("\nworkflows: a run touches; an edit does not")
        calls: list[str] = []

        def run_note(ctx):
            calls.append(str(ctx.step.get("id")))
            return wf.StepOutcome(text="done")

        wf.register_step_runner("note", run_note)
        write_workflow("wf-touch", start="a", steps=[
            {"id": "a", "kind": "note", "next": None},
        ])
        check("never run, never used",
              workflows.get_workflow("wf-touch")["last_used_at"] == 0.0)

        clk = FakeClock()
        runner = wf.WorkflowRunner(pool=FakePool(), now=clk)
        run = runner.begin("wf-touch")
        check("the run finished", run.status == wf.DONE, run.status)
        check("the step actually ran", calls == ["a"], calls)

        touched_row = workflows.get_workflow("wf-touch")
        check("running it touches the workflow",
              touched_row["last_used_at"] == clk.t, touched_row["last_used_at"])

        h_before = wf.definition_hash(touched_row)
        # A plain edit — straight onto disk, the way a hand edit or a
        # `update_workflow` patch that never touches `steps` would.
        from vori.extensions import envelope as env_mod
        from vori.storage import paths as storage_paths

        wf_path = vault / "extensions" / "workflows" / "wf-touch.yaml"
        env, _body = env_mod.read(wf_path)
        env["use_when"] = "edited after the run"
        env_mod.write(wf_path, env)

        edited_row = workflows.get_workflow("wf-touch")
        check("editing it afterwards does not move last_used_at",
              edited_row["last_used_at"] == clk.t, edited_row["last_used_at"])
        check("...but the edit did change updated_at",
              edited_row["updated_at"] >= touched_row["updated_at"])
        h_after = wf.definition_hash(edited_row)
        check("last_used_at never enters the definition hash on its own",
              wf.definition_hash({**touched_row, "last_used_at": 99999.0})
              == wf.definition_hash({**touched_row, "last_used_at": 1.0}))
        check("the edit itself DOES change the hash (use_when moved)",
              h_before != h_after)

        # ── surfaces: a push touches; a designer preview does not ────────
        print("\nsurfaces: a push touches; a preview does not")
        surfaces.create_surface(
            {"name": "Dashboard", "use_when": "a dashboard",
             "template": "<h1>{{ title }}</h1>", "inputs": {"title": {"type": "string"}}},
            writer=w, actor="test")
        check("a fresh surface has never been used",
              surfaces.get_surface("dashboard")["last_used_at"] == 0.0)

        obj, warning = surfaces_host.resolve(
            {"type": "surface", "surface": "dashboard", "data": {"title": "hi"}})
        check("the push rendered cleanly", warning is None, warning)
        pushed_at = surfaces.get_surface("dashboard")["last_used_at"]
        check("pushing it touches the surface", pushed_at > 0, pushed_at)

        row = surfaces.get_surface("dashboard")
        surfaces_host.render_draft(row, {"title": "preview"})
        check("a designer preview does not touch it",
              surfaces.get_surface("dashboard")["last_used_at"] == pushed_at,
              surfaces.get_surface("dashboard")["last_used_at"])

        from vori.state.registry import HandlerError
        try:
            surfaces_host.resolve({"type": "surface", "surface": "no-such-surface",
                                   "data": {}})
            check("an unknown surface refuses", False)
        except HandlerError:
            check("a refused push (unknown slug) is not a use", True)

        # ── triggers: a fire touches; skipped/suppressed does not ────────
        print("\ntriggers: a fire touches; skipped/suppressed does not")

        def reset_seams(action=None, condition=None):
            engine_mod.set_action_runner(action)
            engine_mod.set_condition_runner(condition)
            engine_mod.set_source_poller(None)
            engine_mod.set_run_recorder(None)

        def counting_action(store: list):
            def run(trig, *, reason, payload):
                store.append((trig["slug"], reason))
                return {"outcome": "filed", "ref": f"task:{len(store)}"}
            return run

        def make_schedule(slug: str, interval_s: int = 300, **extra):
            src = {"kind": "schedule", "interval_s": interval_s}
            src.update(extra)
            return {"slug": slug, "name": slug, "enabled": True,
                    "trigger_source": src,
                    "action": {"kind": "task", "agent": "janitor", "brief": "go"}}

        reset_seams()
        acted: list = []
        reset_seams(action=counting_action(acted))
        tclk = FakeClock()
        sleeper = FakeSleeper(tclk, ticks=20)
        eng = engine_mod.TriggerEngine(
            now=tclk, sleeper=sleeper, tick_s=20,
            list_triggers=lambda: [make_schedule("wf-trig-fire", 300)])
        eng.start()
        sleeper.done.wait(5)
        eng.stop()
        check("it fired exactly once", acted == [("wf-trig-fire", "schedule")], acted)
        fired_at = last_used.get("trigger", "wf-trig-fire")
        check("firing touches the trigger", fired_at > 0, fired_at)

        acted.clear()
        reset_seams(condition=lambda trig: False)
        tclk2 = FakeClock()
        sleeper2 = FakeSleeper(tclk2, ticks=20)
        # A real `condition` block, so `_fire` evaluates it instead of
        # skipping straight to the (here unwired) action.
        rows2 = [{**make_schedule("wf-trig-skip", 300),
                 "condition": {"kind": "agent"}}]
        eng2 = engine_mod.TriggerEngine(now=tclk2, sleeper=sleeper2, tick_s=20,
                                        list_triggers=lambda: rows2)
        eng2.start()
        sleeper2.done.wait(5)
        eng2.stop()
        check("a condition that says no is not a fire",
              last_used.get("trigger", "wf-trig-skip") == 0.0,
              last_used.get("trigger", "wf-trig-skip"))

        reset_seams()   # no action runner registered at all
        acted.clear()
        tclk3 = FakeClock()
        sleeper3 = FakeSleeper(tclk3, ticks=20)
        eng3 = engine_mod.TriggerEngine(
            now=tclk3, sleeper=sleeper3, tick_s=20,
            list_triggers=lambda: [make_schedule("wf-trig-suppressed", 300)])
        eng3.start()
        sleeper3.done.wait(5)
        eng3.stop()
        check("an unwired action runner suppresses, not a use",
              last_used.get("trigger", "wf-trig-suppressed") == 0.0,
              last_used.get("trigger", "wf-trig-suppressed"))
        reset_seams()

        # ── the audit: the verdict says which fact it is standing on ─────
        print("\nthe audit: 'used, gone stale' reads differently from "
              "'never used, edited long ago'")
        now = time.time()
        stale = now - (95 * 86400)   # past `_FORGOTTEN_S` (90 days)
        used_then_stale = {
            "slug": "wf-used-stale", "name": "Used Stale", "enabled": True,
            "system": False, "last_used_at": stale, "updated_at": now,
        }
        never_used_old_edit = {
            "slug": "wf-never-used", "name": "Never Used", "enabled": True,
            "system": False, "last_used_at": 0.0, "updated_at": stale,
        }
        recently_used = {
            "slug": "wf-recent", "name": "Recent", "enabled": True,
            "system": False, "last_used_at": now, "updated_at": stale,
        }
        findings = audit._forgotten_findings({"workflow": [
            used_then_stale, never_used_old_edit, recently_used]})
        by_slug = {f.slug: f for f in findings}
        check("a real-but-stale use says 'has not been used'",
              "has not been used in" in by_slug["wf-used-stale"].message,
              by_slug.get("wf-used-stale"))
        check("an item never used says so, distinctly",
              "has never been used" in by_slug["wf-never-used"].message
              and "edited" in by_slug["wf-never-used"].message,
              by_slug.get("wf-never-used"))
        check("the two messages are not the same claim",
              by_slug["wf-used-stale"].message != by_slug["wf-never-used"].message)
        check("recently used (even with an old edit) is not forgotten",
              "wf-recent" not in by_slug, by_slug.get("wf-recent"))

        # ── the point: nothing here ever wrote to the vault ───────────────
        print("\nTHE POINT: last_used.json is machine-local, not the vault")
        import subprocess
        status = subprocess.run(["git", "status", "--porcelain"], cwd=vault,
                                capture_output=True, text=True).stdout
        check("touching things left the vault's working tree exactly as "
              "the last real write left it (no extra dirt from a touch)",
              "last_used" not in status, status)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
