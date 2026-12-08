"""state/6 — the agents writer: the pool holds the pen, the registry is the ear.

    python scripts/test_state_agents.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402
from vori.config import CFG  # noqa: E402

CFG.WORKER_WORKTREES = False        # no git in this test
CFG.WORKER_PERMISSIONS = False

from vori import tasklog, tasks, workers  # noqa: E402

# TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
# on every status change — route it to scratch so this doesn't leave fake
# rows in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
from vori.state import runtime  # noqa: E402
from vori.state.bus import MILESTONE, STREAM  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeTurn:
    def __init__(self, text):
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False


class FakeBridge:
    """Same surface as ClaudeBridge, no process."""

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-1"
        self.alive = True
        self._turn = FakeTurn("done.\n\nNEWS: it finished fine.")
        self.on_text = kw.get("on_text")

    def start(self):
        pass

    def send(self, text):
        pass

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)
        return self._turn

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


def main() -> int:
    print("\n\033[1mthe agents writer (state/6)\033[0m\n")
    real_bridge = workers.bridge_for
    workers.bridge_for = lambda **kw: FakeBridge(**kw)
    events = []
    try:
        with tempfile.TemporaryDirectory() as td:
            # flag OFF: no runtime, no publishes, hooks unset
            CFG.STATE_STORE = False
            runtime.reset()
            tasks._record_saved.clear()
            tasks.on_record_removed = None
            pool0 = workers.WorkerPool(on_event=lambda *a: None,
                                       store=tasks.TaskStore(root=td + "/a"))
            lane_repo.bind(pool0)
            # The attention sweep listener is registered whatever the flag
            # says (workers.py: "whether or not a state runtime exists");
            # what the flag gates is the state writer's own hooks.
            check(pool0._state is None
                  and pool0._state_record_saved not in tasks._record_saved
                  and tasks.on_record_removed is None
                  and tasks._record_saved == [pool0._sweep_attention_on_save],
                  "flag off: the pool wires no state writer (only the attention sweep)")

            # flag ON: claim, seed, publish
            CFG.STATE_STORE = True
            runtime.reset()
            store = tasks.TaskStore(root=td + "/b")
            # a pre-existing record on disk — the seed path
            store.save(tasks.TaskRecord(label="old-one", status=tasks.FINISHED,
                                        summary="was here before"))
            pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
            lane_repo.bind(pool)
            rt = runtime.get()
            sub = rt.bus.subscribe("test", {MILESTONE, STREAM}, events.append)

            data, _ = rt.snapshot("agents")
            check("old-one" in data["agents"],
                  "a restart seeds the slice from the registry on disk")

            ok, label = pool.spawn("job", "do the thing with the files")
            check(ok, f"spawn works under the fake bridge ({label})")
            for w in pool.workers.values():
                if w._waiter:
                    w._waiter.join(timeout=5)
            sub.drain()

            data, _ = rt.snapshot("agents")
            rec_view = data["agents"].get("job", {})
            check(rec_view.get("status") == "finished"
                  and rec_view.get("task", "").startswith("do the thing"),
                  "the slice carries the record view through the lifecycle")
            kinds = [e.kind for e in events]
            check("agent_update" in kinds,
                  "registry saves published as agent_update milestones")
            statuses = [e.payload.get("status") for e in events
                        if e.kind == "agent_update" and e.payload.get("label") == "job"]
            check("running" in statuses and "finished" in statuses,
                  f"…tracking status transitions ({statuses})")

            # tail lines ride STREAM
            w = pool.workers["job"]
            w._on_text("reading the file\nnow editing\n")
            sub.drain()
            tails = [e for e in events if e.kind == "tail" and e.cls == STREAM]
            check(len(tails) == 2 and tails[0].payload["line"] == "reading the file",
                  "tail lines ride the bus as STREAM events")

            # state/29: the scratchpad projection publish_scratchpad hands
            # `show` — the same "agents" writer, an adjacent field
            pool0.publish_scratchpad("job")     # flag off: must not raise
            check(pool0._state is None, "flag off: publish_scratchpad is a no-op")
            sub.drain()
            pool.publish_scratchpad("job")
            sub.drain()
            data, _ = rt.snapshot("agents")
            check(data["scratchpad"].get("agent") == "job"
                  and isinstance(data["scratchpad"].get("opened_at"), float),
                  "publishing a label writes {agent, opened_at(wall)}")
            opened = [e for e in events if e.kind == "scratchpad_opened"]
            check(bool(opened) and opened[-1].payload.get("agent") == "job",
                  "…as a scratchpad_opened milestone naming the agent")
            pool.publish_scratchpad(None)
            sub.drain()
            data, _ = rt.snapshot("agents")
            check(data["scratchpad"] == {},
                  "publishing None clears the slot")
            closed = [e for e in events if e.kind == "scratchpad_closed"]
            check(bool(closed), "…as a scratchpad_closed milestone")

            # removal (the janitor's path — a DIFFERENT store instance)
            other_store = tasks.TaskStore(root=td + "/b")
            other_store.remove("old-one")
            sub.drain()
            data, _ = rt.snapshot("agents")
            check("old-one" not in data["agents"]
                  and any(e.kind == "agent_removed" for e in events),
                  "a remove from another store instance still reaches the slice")

            # a save from another instance (the janitor writing a summary)
            rec = other_store.load("job")
            rec.summary = "janitor wrote this"
            other_store.save(rec)
            sub.drain()
            data, _ = rt.snapshot("agents")
            check(data["agents"]["job"]["summary"] == "janitor wrote this",
                  "a summary written via the janitor's own store reaches the slice")
    finally:
        workers.bridge_for = real_bridge
        tasks._record_saved.clear()
        tasks.on_record_removed = None
        CFG.STATE_STORE = False
        runtime.reset()

    n = 14
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
