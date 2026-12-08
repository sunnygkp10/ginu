#!/usr/bin/env python3
"""Home's projection slices (option 1).

Home draws two live agent records and the streams register; it used to wait
on the whole `agents` registry (~800 KB) and the whole Work tree (~230 KB)
before either appeared on a relay. This drives the pieces that replace that:

  - `agents_live`: the workers pen's derived slice. The trap is drift — the
    two slices are two mutations, so a status flip out of `running` must
    drop the record from `agents_live` in the same save, and a record that
    was never live must cost the projection nothing.
  - `streams`: `projects.streams` on its own, written in the same sync.
  - tiering: Home's tier-2 set is `machine_channel`, `agents_live`,
    `streams`; `agents` and `projects` are still ATTACHED (tier 3), never
    lazily dropped — the nav badge and the bell read `agents` everywhere.
  - the pull: a deferred `agents` mark that waited while the slice changed
    is not sent twice, and a tapped task refocuses an unresolved mark.

Run:  python scripts/test_agents_live.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("VORI_HOME", tempfile.mkdtemp())

from vori import tasklog, tasks, workers                     # noqa: E402
from vori.remote import priority                              # noqa: E402
from vori.remote.sender import PeerSender                     # noqa: E402
from vori.state import runtime as state_runtime               # noqa: E402
from vori.state import schema                                 # noqa: E402
from vori.state.relay import Relay                            # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

_results: list[bool] = []


def check(name: str, ok: bool) -> None:
    _results.append(bool(ok))
    mark = "\033[32m  ok\033[0m" if ok else "\033[31mFAIL\033[0m"
    print(f"{mark}  {name}")


def live(rt) -> dict:
    return rt.snapshot("agents_live")[0]["agents"]


def full(rt) -> dict:
    return rt.snapshot("agents")[0]["agents"]


# -- the projection ---------------------------------------------------------

print("\n  agents_live: seeded and kept by the workers pen\n")

state_runtime.reset()
store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="run", prompt="x", spawned_at=1.0,
                            status=tasks.RUNNING))
store.save(tasks.TaskRecord(label="blk", prompt="x", spawned_at=1.0,
                            status=tasks.BLOCKED))
store.save(tasks.TaskRecord(label="old", prompt="x", spawned_at=1.0,
                            status=tasks.FINISHED))
store.save(tasks.TaskRecord(label="todo", prompt="x", spawned_at=1.0,
                            status=tasks.QUEUED))
store.save(tasks.TaskRecord(label="tab", prompt="x", spawned_at=1.0,
                            status=tasks.IDLE, kind=workers.IDE_KIND))
store.save(tasks.TaskRecord(label="shut", prompt="x", spawned_at=1.0,
                            status=tasks.FINISHED, kind=workers.IDE_KIND))
pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
rt = state_runtime.get()

check("the seed holds what Home draws: running, blocked, and the open tab",
      sorted(live(rt)) == ["blk", "run", "tab"])
check("…while `agents` still holds every record",
      sorted(full(rt)) == ["blk", "old", "run", "shut", "tab", "todo"])
check("a closed VS Code tab is not on the projection (the dock drops it)",
      "shut" not in live(rt))
check("the ring's statuses are `ringOf`'s: spawned, running, blocked",
      schema.LIVE_RING_STATUSES == {tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED})
check("an open tab is one the `ide` slice's seed would show",
      schema.OPEN_TAB_STATUSES == tasks.OPEN_STATES)
check("an idle tab, live for the dock, is not a ring status",
      not {tasks.IDLE, tasks.PARKED, tasks.QUEUED} & schema.LIVE_RING_STATUSES)
check("a projected row is the same `_record_view` row `agents` carries",
      live(rt)["run"] == full(rt)["run"])

# The drift trap: one save, both slices.
rec = store.load("run")
rec.status = tasks.FINISHED
store.save(rec)
check("a status flip out of `running` drops it from agents_live in the same save",
      "run" not in live(rt) and full(rt)["run"]["status"] == "finished")

rec = store.load("todo")
rec.status = tasks.SPAWNED
store.save(rec)
check("a queued record that spawns joins the projection",
      live(rt).get("todo", {}).get("status") == "spawned")

rec = store.load("blk")
rec.question = "may I?"
store.save(rec)
check("a live record's update reaches the projection, not just its entry",
      live(rt)["blk"]["question"] == "may I?")

v_before = rt.store.version("agents_live")
rec = store.load("old")
rec.summary = "still finished"
store.save(rec)
check("a save to a record that was never live costs the projection nothing",
      rt.store.version("agents_live") == v_before)

store.remove("blk")
check("a removed record leaves both slices",
      "blk" not in live(rt) and "blk" not in full(rt))

check("the projection never disagrees with `agents` about who is live",
      sorted(live(rt)) == sorted(k for k, v in full(rt).items()
                                 if schema.is_live_view(v)))

# -- the streams slice ------------------------------------------------------

print("\n  streams: projects.streams on its own\n")

from vori.session import VoiceSession                          # noqa: E402


class _Work:
    def __init__(self):
        self.rows = [{"slug": "a", "name": "A", "state": "owned"}]

    def view(self):
        return {"products": [], "projects": [{"slug": "p"}], "active": "",
                "streams": list(self.rows)}


state_runtime.reset()
rt = state_runtime.get()
sess = VoiceSession.__new__(VoiceSession)
sess._state_projects = rt.claim("projects", by="work")
sess._state_streams = rt.claim("streams", by="work")
sess._work = _Work()
sess._state_projects_sync()
check("the streams slice carries the register rows",
      rt.snapshot("streams")[0]["streams"] == sess._work.rows)
check("…and `projects.streams` is still written, for an older client",
      rt.snapshot("projects")[0]["streams"] == sess._work.rows)
v = rt.store.version("streams")
sess._state_projects_sync()
check("a sync that did not move the register does not re-publish it",
      rt.store.version("streams") == v)
sess._work.rows.append({"slug": "b", "name": "B", "state": "parked"})
sess._state_projects_sync()
check("a sync that moved the register publishes it",
      [r["slug"] for r in rt.snapshot("streams")[0]["streams"]] == ["a", "b"])

# -- tiering ----------------------------------------------------------------

print("\n  tiering: Home's tier-2 set\n")

home = {"surface": "home", "entity": None}
check("Home's tier-2 set is the projection, not the registry",
      priority.SURFACE_SLICES["home"] == ("machine_channel", "agents_live", "streams"))
check("`agents_live` and `streams` are tier 2 on Home",
      priority.tier_for("agents_live", home) == 2
      and priority.tier_for("streams", home) == 2)
check("`agents` and `projects` are tier 3 on Home",
      priority.tier_for("agents", home) == 3
      and priority.tier_for("projects", home) == 3)
check("…but `agents` is tier 2 while Home has a task open",
      priority.tier_for("agents", {"surface": "home", "entity": "run"}) == 2)
check("the Tasks and Work surfaces are unchanged",
      priority.tier_for("agents", {"surface": "tasks"}) == 2
      and priority.tier_for("projects", {"surface": "work"}) == 2)
check("Home still attaches `agents` and `projects`",
      set(priority.attached_for("home")) >= {"agents", "projects"})

# -- lazy attach and the pull -----------------------------------------------

print("\n  relay: Home's background slices arrive, once\n")

state_runtime.reset()
rt = state_runtime.get()
writers = {name: rt.claim(name) for name in schema.SLICES}
big = {f"t{i:04d}": {"label": f"t{i:04d}", "status": "queued",
                     "task": "background row " * 20} for i in range(400)}
writers["agents"].update(lambda d: d["agents"].update(big), kind="seed")
relay = Relay(rt)

_h, state, follows, frames = relay.attach_for_hello(
    lambda f: None, {}, proto=2, view={"surface": "home"})
check("the local socket (no sender) still gets `agents` at connect on Home",
      "agents" in follows or any(f.get("slice") == "agents" for f in frames))
check("`agents_live` rides the hello inline — it is small",
      "agents_live" in state)

handle, state, follows, frames = relay.attach_for_hello(
    lambda f: None, {}, proto=2, view={"surface": "home"},
    defer_background=True)
check("a sender's hello defers `agents` and `projects` to a pull",
      relay.unheld(handle, ("agents", "projects")) == ["agents", "projects"]
      and not any(f.get("slice") == "agents" for f in frames))

# The slice changes while the pull waits: the flush sends it whole and
# moves the cursor. Resolving the waiting pull must not send it again.
writers["agents"].update(lambda d: d["agents"]["t0000"].update(status="running"),
                         kind="agent_update")
deadline = time.monotonic() + 5.0
while relay.unheld(handle, ("agents",)) and time.monotonic() < deadline:
    time.sleep(0.02)
check("the change reached the deferred client whole (its cursor moved)",
      relay.unheld(handle, ("agents",)) == [])
again = relay.frames_for(handle, "agents", -1)
check("a pull that waited out a change is not the whole slice a second time "
      f"({len(again)} frames)", again == [])

handle2, *_ = relay.attach_for_hello(
    lambda f: None, {}, proto=2, view={"surface": "home"},
    defer_background=True)
pieces = relay.frames_for(handle2, "agents", -1, entity="t0399")
first = list(pieces[0]["data"].get("agents", {}))
check("an unheld pull still resolves whole, focused record first",
      len(pieces) > 1 and first[:1] == ["t0399"])
relay.stop()

print("\n  sender: a tapped task refocuses the waiting pull\n")

sent: list[dict] = []
sender = PeerSender(send_bulk=lambda f: sent.append(f) or True)
sender.set_view("home", None, True)
# Hold the window shut so the marks below wait.
sender.submit({"type": "patch", "slice": "session", "version": 1,
               "data": {"t": "w" * 600_000}})
sender.pull("agents")
sender.pull("agents", "t0399")
mark = sender._marks.get("agents")
check("a repeat pull with an entity refocuses the unresolved mark",
      mark is not None and mark.get("entity") == "t0399")
check("…without queueing a second item for the slice",
      sum(1 for it in sender._bulk if it.get("slice") == "agents") == 1)
mark["resolved"] = []
sender.pull("agents", "t0001")
check("a mark already resolved is past refocusing",
      mark.get("entity") == "t0399")

state_runtime.reset()
n, failed = len(_results), _results.count(False)
print(f"\n  {n - failed}/{n} passed" + (f" — {failed} FAILED" if failed else ""))
sys.exit(1 if failed else 0)
