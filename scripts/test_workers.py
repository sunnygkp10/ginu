#!/usr/bin/env python3
"""The worker layer, driven without audio, models, or a real CLI.

Everything here is the machinery between "the model ran a shell command" and
"a line lands in the outbound queue": the registry, the four verbs over a
real unix socket, the priority policy, and the coalescing queue. The bridge
is faked — test_switch.py covers the real one.

Run:  .venv/bin/python scripts/test_workers.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402
from vori import models, outbound, policy, roles, tasklog, tasks, workers
from vori.state import runtime as _state_runtime
from vori.config import CFG
from vori.summarize import first_sentence, follow_up_line, news_line

# TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
# on every status change — route it to scratch so this doesn't leave fake
# rows in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

# Role names come from the vault's six system agents (vori.roles). The
# offline runner already gives each test its own scratch VORI_HOME; this is
# for a direct run, so the words below are the generic ones either way and
# never whatever the real vault on this machine has been renamed to.
os.environ["VORI_HOME"] = tempfile.mkdtemp()

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the registry\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
rec = tasks.TaskRecord(label="auth", prompt="fix the router", spawned_at=1.0)
store.save(rec)
back = store.load("auth")
check("a record survives the disk", back.prompt, "fix the router")
check("labels never overwrite", store.unique_label("auth"), "auth-2")
rec.status = tasks.BLOCKED
store.save(rec)
check("open tasks are found", [r.label for r in store.open_tasks()], ["auth"])
rec.status = tasks.FINISHED
store.save(rec)
check("finished tasks are not open", store.open_tasks(), [])
check("a corrupt record hides only itself", len(store.all()), 1)

print("\n  agent-slug migration never resurrects the archive"
      "\n")

from vori.roles import Role  # noqa: E402

_team = {"specialist": Role(word="specialist", slot="", tier="", mandate="",
                            work="", brief="", spoken="", slug="standard")}


def _make_migration_store() -> tasks.TaskStore:
    root = tempfile.mkdtemp()
    archive_dir = os.path.join(root, "archive")
    os.makedirs(archive_dir, exist_ok=True)
    with open(os.path.join(archive_dir, "old-run.json"), "w") as f:
        json.dump({"label": "old-run", "status": "cancelled", "agent": "",
                  "role": "specialist", "updated_at": 42.0}, f)
    return tasks.TaskStore(root=root)


mstore = _make_migration_store()
migrated, flagged = workers._migrate_agent_slugs(mstore, _team)
check("first run migrates the one archived record", migrated, 1)
check("...and flags nothing", flagged, 0)
check("the archived record is NOT resurrected into the live dir",
      mstore.load("old-run") is None, True)
check("the archive copy is stamped with the resolved agent",
      mstore.archived()[0].agent, "standard")
check("the archive copy's clock is untouched by the migration",
      mstore.archived()[0].updated_at, 42.0)

migrated2, flagged2 = workers._migrate_agent_slugs(mstore, _team)
check("a second run is idempotent: nothing left to migrate", migrated2, 0)

# a live record's close survives a simulated re-run of the migration
mstore2 = _make_migration_store()
mstore2.save(tasks.TaskRecord(label="live-run", status="finished",
                              role="specialist", agent=""))
workers._migrate_agent_slugs(mstore2, _team)
live = mstore2.load("live-run")
check("the live record WAS migrated", live.agent, "standard")
live.closed_at = 999.0
live.closed_note = "dealt with"
mstore2.save(live, touch=False)
workers._migrate_agent_slugs(mstore2, _team)   # re-run: agent already set
resaved = mstore2.load("live-run")
check("a close made between boots survives a migration re-run",
      resaved.closed_at, 999.0)
check("...the close note survives too", resaved.closed_note, "dealt with")

print("\n  absence detector: a live task holds off the false absence (0029)\n")

from types import SimpleNamespace
from vori.session import VoiceSession

fake_pool = SimpleNamespace(store=tasks.TaskStore(root=tempfile.mkdtemp()))
fake_self = SimpleNamespace(_pool=fake_pool)
check("nothing running: not awaiting reports",
      VoiceSession._awaiting_worker_reports(fake_self), False)

fake_pool.store.save(tasks.TaskRecord(label="analyst", status=tasks.RUNNING))
check("a running task: awaiting a report",
      VoiceSession._awaiting_worker_reports(fake_self), True)

fake_pool.store.save(tasks.TaskRecord(label="analyst",
                                       status=tasks.FINISHED))
check("finished tasks don't count",
      VoiceSession._awaiting_worker_reports(fake_self), False)

fake_pool.store.save(tasks.TaskRecord(label="reviewer", status=tasks.BLOCKED))
check("a task blocked ON the user is not one they're waiting on",
      VoiceSession._awaiting_worker_reports(fake_self), False)

fake_pool.store.save(tasks.TaskRecord(label="janitor", status=tasks.SPAWNED))
check("a task still starting up counts too",
      VoiceSession._awaiting_worker_reports(fake_self), True)

check("no pool at all: never blocks the transition",
      VoiceSession._awaiting_worker_reports(SimpleNamespace(_pool=None)),
      False)

print("\n  the priority policy\n")

check("finished work is routine",
      policy.priority(status="finished"), policy.ROUTINE)
check("blocked outranks finished",
      policy.priority(status="blocked") > policy.priority(status="finished"),
      True)
check("long-blocked becomes urgent",
      policy.priority(status="blocked", blocked_for=300.0) >= policy.URGENT,
      True)
check("irreversible outranks everything",
      policy.priority(status="finished", irreversible_pending=True),
      policy.GRAVE)
check("dependents bump inside the band",
      policy.ROUTINE
      < policy.priority(status="finished", dependents=3)
      < policy.ATTENTION,
      True)

idle = policy.RoomState(turn_active=False, speaking=False,
                        user_mid_utterance=False, quiet_for=30.0, gap=20.0)
busy_room = policy.RoomState(turn_active=True, speaking=False,
                             user_mid_utterance=False, quiet_for=0.0, gap=20.0)
mid_word = policy.RoomState(turn_active=False, speaking=False,
                            user_mid_utterance=True, quiet_for=0.0, gap=20.0)
fresh_idle = policy.RoomState(turn_active=False, speaking=False,
                              user_mid_utterance=False, quiet_for=1.0, gap=20.0)

check("routine speaks into a settled gap",
      policy.when_to_speak(policy.ROUTINE, idle), policy.SPEAK)
check("routine waits out a short quiet",
      policy.when_to_speak(policy.ROUTINE, fresh_idle), policy.WAIT)
check("urgent does not wait for the gap",
      policy.when_to_speak(policy.URGENT, fresh_idle), policy.SPEAK)
check("urgent still waits out a live turn",
      policy.when_to_speak(policy.URGENT, busy_room), policy.WAIT)
check("nothing talks over you mid-utterance",
      policy.when_to_speak(policy.GRAVE, mid_word), policy.WAIT)
check("grave needs a genuine break, not a pause",
      policy.when_to_speak(policy.GRAVE, fresh_idle), policy.WAIT)
check("grave speaks into a real break",
      policy.when_to_speak(policy.GRAVE, idle), policy.SPEAK)

print("\n  the coalescing queue\n")

q = outbound.OutboundQueue()
q.push("the auth one finished", source=outbound.TASK, priority=10, tag="auth")
q.push("the tests one finished", source=outbound.TASK, priority=10, tag="tests")
q.push("banked thought", source=outbound.BANKED)
item = q.take()
check("task reports coalesce into one announcement",
      "auth one" in item.text and "Also: " in item.text, True)
check("...leaving the banked line alone", len(q), 1)

q = outbound.OutboundQueue()
q.push("routine news", source=outbound.TASK, priority=10, tag="a")
q.push("URGENT news", source=outbound.TASK, priority=60, tag="b")
item = q.take()
check("urgent is not dragged into a coalesce", item.text, "URGENT news")
check("peek_priority sees the strongest claim",
      q.peek_priority(), 10)
q.push("stale", source=outbound.TASK, priority=10, tag="dead")
q.drop_tag("dead")
check("a cancelled task's news is void",
      all("stale" not in (q.take() or outbound.Item("")).text
          for _ in range(3)), True)

print("\n  the verbs, over a real socket\n")


class FakeBridge:
    """Stands in for ClaudeBridge: same surface, no process."""

    def __init__(self, **kw):
        self.kw = kw
        self.sent: list[str] = []
        self.session_id = "fake-session-1"
        self.alive = True
        self.interrupted = 0

    def start(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.05)
        return self._turn

    def interrupt(self):
        self.interrupted += 1

    def stop(self):
        self.alive = False


class FakeTurn:
    def __init__(self, text, is_error=False):
        self.full_text = text
        self.is_error = is_error
        self.was_interrupted = False


events: list[tuple[str, str, str]] = []


def on_event(kind, rec, detail):
    events.append((kind, rec.label, detail))


# No worktrees and no real bridge in this harness.
CFG.WORKER_WORKTREES = False
real_bridge = workers.bridge_for
workers.bridge_for = lambda **kw: FakeBridge(**kw)
workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "test.sock")

try:
    pool = workers.WorkerPool(on_event=on_event, store=tasks.TaskStore(
        root=tempfile.mkdtemp()))
    lane_repo.bind(pool)
    tier_calls: list[str] = []
    server = workers.VerbServer(
        pool, on_model=lambda t: (tier_calls.append(t), f"switching to {t}")[1])
    server.start()

    from vori import taskctl

    def call(*argv):
        return taskctl.request(
            {"verb": argv[0],
             **({"label": argv[1]} if len(argv) > 1 else {}),
             **({"prompt": argv[2]} if argv[0] == "spawn" and len(argv) > 2 else {}),
             **({"text": argv[2]} if argv[0] == "send" and len(argv) > 2 else {})},
            path=workers.SOCKET_PATH)

    # A worker that finishes cleanly.
    FakeBridge._turn = FakeTurn("Did the thing. Handover: changed two files.\n\n"
                            "NEWS: two files changed.")
    r = call("spawn", "auth", "fix the router")
    check("spawn answers with the label", r, {"ok": True, "label": "auth"})
    time.sleep(0.3)
    check("completion reached the session",
          [(k, l) for k, l, _ in events], [("finished", "auth")])
    check("the record went to finished",
          pool.store.load("auth").status, tasks.FINISHED)
    check("the session id was recorded at first sight",
          pool.store.load("auth").session_id, "fake-session-1")
    check("...and the transcript path with it",
          "fake-session-1.jsonl" in pool.store.load("auth").transcript_path,
          True)

    print("\n  the team: role sets the tier\n")

    # No vault under this run's VORI_HOME, so the team is the words a fresh
    # vault would be seeded with — vori.roles' generic table.
    team = roles.default_vocabulary()

    r = taskctl.request({"verb": "spawn", "label": "docs", "role": "Planner",
                         "prompt": "write up the migration"},
                        path=workers.SOCKET_PATH)
    check("a role spawns fine", r, {"ok": True, "label": "docs"})
    time.sleep(0.3)
    check("the role picked the tier",
          pool.get("docs").bridge.kw.get("model"),
          models.for_worker(roles.tier_for("planner", team)))
    check("the role is on the record", pool.store.load("docs").role, "Planner")
    r = call("query", "docs")
    check("query reports the role", r["role"], "Planner")
    r = call("list")
    check("list reports it too",
          next(t["role"] for t in r["tasks"] if t["label"] == "docs"), "Planner")

    r = taskctl.request({"verb": "spawn", "label": "hotfix", "role": "specialist",
                         "model": "opus", "prompt": "patch it"},
                        path=workers.SOCKET_PATH)
    check("--model overrides --role, and it is not an error", r["ok"], True)
    time.sleep(0.3)
    check("...the override tier is what actually ran",
          pool.get("hotfix").bridge.kw.get("model"), "opus")
    check("...but the role is still on the record (mandate, brief)",
          pool.store.load("hotfix").role, "specialist")

    r = taskctl.request({"verb": "spawn", "label": "bogus", "role": "wizard",
                         "prompt": "do a thing"}, path=workers.SOCKET_PATH)
    check("an unknown role is refused, not silently ignored", r["ok"], False)

    # A legacy record — from before roles existed, or a plain --model spawn
    # with no --role — has no role. list/query must not crash, and must
    # infer one from the tier it actually ran on.
    pool.store.save(tasks.TaskRecord(
        label="legacy", status=tasks.FINISHED, result="Handover: done.",
        model="haiku"))
    r = call("query", "legacy")
    check("a role-less record still queries", r["ok"], True)
    check("...and infers a role from its tier", r["role"], "assistant")
    r = call("list")
    check("...and still lists",
          "legacy" in [t["label"] for t in r["tasks"]], True)

    # A worker that asks a question is blocked, not finished.
    events.clear()
    FakeBridge._turn = FakeTurn("I found two configs.\nWhich one is canonical?")
    call("spawn", "configs", "audit the configs")
    time.sleep(0.3)
    check("a trailing question means blocked",
          pool.store.load("configs").status, tasks.BLOCKED)
    check("...and the question travels verbatim",
          pool.store.load("configs").question, "Which one is canonical?")

    # send answers the question and reopens the task.
    FakeBridge._turn = FakeTurn("Done, used the canonical one.\n\n"
                            "NEWS: the canonical config is the one in etc.")
    r = call("send", "configs", "the one in etc")
    check("send reaches a live worker", r["ok"], True)
    time.sleep(0.3)
    check("an answered worker runs to finished",
          pool.store.load("configs").status, tasks.FINISHED)

    # query and list read through to the registry.
    r = call("query", "auth")
    check("query returns status", r["status"], tasks.FINISHED)
    r = call("list")
    check("list sees every task", sorted(t["label"] for t in r["tasks"]),
          ["auth", "configs", "docs", "hotfix", "legacy"])

    # cancel: halt first, report the honest partial state.
    FakeBridge._turn = FakeTurn("irrelevant")
    call("spawn", "doomed", "run forever")
    r = call("cancel", "doomed")
    check("cancel reports partial state", "tool calls" in r["partial_state"],
          True)
    check("cancel is a real halt",
          pool.store.load("doomed").status, tasks.CANCELLED)

    # the cap holds.
    CFG.WORKER_CAP = 1
    FakeBridge._turn = FakeTurn("x?")           # stays open (blocked)
    call("spawn", "one", "first")
    time.sleep(0.2)
    r = call("spawn", "two", "second")
    check("the cap refuses, with the reason", "cap" in r.get("error", ""), True)

    # workercap: raising CFG.WORKER_CAP takes effect on the very next spawn
    # check, no restart — workers.py reads the field fresh (never a value
    # captured at boot), which is the entire point of making the cap a
    # live setting instead of an env var read once at startup.
    CFG.WORKER_CAP = 2
    r = call("spawn", "two", "second")
    time.sleep(0.2)
    check("a live cap raise, with no restart, lets the next spawn through",
          r["ok"], True)
    CFG.WORKER_CAP = 4

    # unknown verbs fail loudly, not silently.
    r = call("nonsense")
    check("unknown verbs are refused", r["ok"], False)

    # the model verb: the main session retiering itself.
    r = taskctl.request({"verb": "model", "tier": "fable"},
                        path=workers.SOCKET_PATH)
    check("the model verb reaches the session hook", r["ok"], True)
    check("...and the tier travels through", tier_calls, ["fable"])
    r = taskctl.request({"verb": "model", "tier": "gpt5"},
                        path=workers.SOCKET_PATH)
    check("a nonsense tier is refused", r["ok"], False)
    r = taskctl.request({"verb": "model", "tier": "claude-opus-4-8"},
                        path=workers.SOCKET_PATH)
    check("a full model id is allowed through", r["ok"], True)

    # a worker that never answers dies as failed, never silently.
    events.clear()
    FakeBridge._turn = None
    call("spawn", "ghost", "vanish without a trace")
    time.sleep(0.3)
    check("a dead worker is failed, not forgotten",
          pool.store.load("ghost").status, tasks.FAILED)
    check("...and the session heard about it",
          [(k, l) for k, l, _ in events], [("failed", "ghost")])

    # AG-25 fail-closed: a role word that no longer resolves (an agent
    # renamed in the Agents tab, or a vault blip that dropped the table to
    # default_vocabulary()) must not let resume() bring a worker back under
    # the gate's "no role" default — read_only=False plus an empty (thus
    # unrestricted) tool list. resume() must refuse, exactly like spawn()
    # already does for the same unresolved word (see "an unknown role is
    # refused" above).
    pool.store.save(tasks.TaskRecord(
        label="renamed", status=tasks.BLOCKED, session_id="fake-session-1",
        role="a-word-nobody-uses", question="pending"))
    r = call("resume", "renamed")
    check("resume refuses an unresolved role rather than defaulting open",
          r["ok"], False)
    check("...naming the role that failed to resolve",
          "a-word-nobody-uses" in r.get("error", ""), True)
    check("...and no worker was ever registered for it",
          pool.get("renamed"), None)
finally:
    workers.bridge_for = real_bridge
    server.stop()

print("\n  --role parses in either position\n")

_captured: list[dict] = []
_real_request = taskctl.request
# taskctl adds the caller's cwd to every spawn (placement); not what these assert
taskctl.request = lambda payload, **kw: (_captured.append({k: x for k, x in payload.items() if k != "cwd"})
                                         or {"ok": True})

taskctl.main(["spawn", "--role", "sde", "--title", "Read the gate",
              "echo", "read", "the", "gate"])
check("--role before the label", _captured[-1],
      {"verb": "spawn", "role": "sde", "title": "Read the gate",
       "label": "echo", "prompt": "read the gate"})

taskctl.main(["spawn", "echo2", "--role", "pm", "--narrate",
              "--title", "Write it up", "write", "it", "up"])
check("--role after the label", _captured[-1],
      {"verb": "spawn", "role": "pm", "narrate": True,
       "title": "Write it up", "label": "echo2", "prompt": "write it up"})

taskctl.main(["spawn", "echo3", "--role", "sde", "--model", "opus",
              "--title", "Patch it", "patch", "it"])
check("--role and --model together, both reach the payload", _captured[-1],
      {"verb": "spawn", "role": "sde", "model": "opus", "title": "Patch it",
       "label": "echo3", "prompt": "patch it"})

# the contract: a spawn with no --title is refused at the
# caller, before anything reaches the socket
_before = len(_captured)
taskctl.main(["spawn", "untitled", "some", "prompt"])
check("spawn without --title never reaches the socket",
      len(_captured), _before)

print("\n  the work queue: tasks without processes\n")

_state_runtime.reset()
qpool = workers.WorkerPool(on_event=lambda *a: None,
                           store=tasks.TaskStore(root=tempfile.mkdtemp()))
lane_repo.bind(qpool)
ok, qlabel = qpool.queue_task("sweep", "sweep the open tickets",
                              title="Sweep open tickets", priority="high")
check("queueing succeeds", ok, True)
qrec = qpool.store.load(qlabel)
check("queued: no pid, no worktree, no branch — queueing is free",
      (qrec.status, qrec.pid, qrec.worktree_path, qrec.branch),
      (tasks.QUEUED, 0, "", ""))
check("queued is an OPEN state (survives the janitor)",
      tasks.QUEUED in tasks.OPEN_STATES, True)
check("role stored, tier NOT resolved at queue time", qrec.model, "")

ok, why = qpool.queue_task("bad", "x", title="Bad", priority="urgent")
check("a made-up priority is refused", ok, False)
ok, why = qpool.queue_task("bad2", "x", title="Bad", executor="wizard")
check("a made-up executor is refused", ok, False)

ok, _ = qpool.queue_task("milk", "", title="Buy milk", executor="me")
check("a reminder queues with no prompt", ok, True)
ok, why = qpool.run_queued("milk")
check("a reminder never spawns", ok, False)
ok, why = qpool.mark_done("milk")
check("done closes a reminder", (ok, qpool.store.load("milk").status),
      (True, tasks.DONE))
# T1.1: mark_done is the only door a ticked reminder goes through — it
# never spawns a worker, so done_event (janitor.py, reap-only) never runs
# for it. Before this, done_at stayed 0 forever: a terminal record with no
# terminal timestamp, invisible to anything sorted or windowed on it.
check("...and a ticked reminder gets a real done_at, immediately",
      qpool.store.load("milk").done_at != 0, True)
ok, why = qpool.mark_done("milk")
check("done is once — only valid from queued", ok, False)
ok, why = qpool.mark_done(qlabel)
check("done never touches an agent task", ok, False)

ok, _ = qpool.reorder_queued(qlabel, 3.5)
check("reorder persists the sort key",
      (ok, qpool.store.load(qlabel).sort_key), (True, 3.5))

# finished ≠ acknowledged (board brief part 4): the runtime writes
# finished, only a user action writes seen_at
ok, why = qpool.mark_seen(qlabel)
check("seen never touches an open task", ok, False)
fin = tasks.TaskRecord(label="fin", title="Fix token path", status=tasks.FINISHED,
                       spawned_at=time.time() - 1920, executor="specialist",
                       role="specialist", summary="moved it")
qpool.store.save(fin)
check("a fresh finish is unseen", qpool.store.load("fin").seen_at, 0.0)
ok, why = qpool.mark_seen("fin")
check("opening the detail marks it seen",
      (ok, qpool.store.load("fin").seen_at > 0), (True, True))
first = qpool.store.load("fin").seen_at
ok, why = qpool.mark_seen("fin")
check("seen is idempotent — the first timestamp stands",
      (ok, qpool.store.load("fin").seen_at), (True, first))
check("seen_at survives a reload from disk (it is on the record)",
      tasks.TaskStore(root=qpool.store.root).load("fin").seen_at, first)

# priority is behaviour: the front door spawns a HIGH agent task on
# filing; a reminder's HIGH only sorts; queue_task itself stays pure
_spawned = []
def _fake_spawn(label, prompt, model="", narrate=False, role="", title="",
                existing=None):
    _spawned.append(label)
    existing.status = tasks.SPAWNED
    qpool.store.save(existing)
    return True, label
qpool.spawn = _fake_spawn
ok, lbl, ran = qpool.file_task("urgent", "do it now", title="Urgent thing",
                               executor="specialist", priority="high")
check("file_task: a high agent task spawns on create",
      (ok, ran, _spawned, qpool.store.load(lbl).status),
      (True, True, ["urgent"], tasks.SPAWNED))
ok, lbl, ran = qpool.file_task("later", "do it later", title="Later thing",
                               executor="specialist", priority="normal")
check("file_task: normal only files", (ok, ran, len(_spawned)),
      (True, False, 1))
ok, lbl, ran = qpool.file_task("ppt", "", title="Prepare the PPT",
                               executor="me", priority="high")
check("file_task: a high reminder never spawns",
      (ok, ran, qpool.store.load(lbl).status), (True, False, tasks.QUEUED))
check("queue_task stays pure — high stays queued there",
      qpool.store.load(qlabel).status, tasks.QUEUED)

print("\n  queue verbs parse\n")

_captured.clear()
taskctl.main(["queue", "--title", "Sweep tickets", "--role", "analyst",
              "--priority", "high", "sweep", "sweep", "the", "tickets"])
check("queue parses flags + prompt", _captured[-1],
      {"verb": "queue", "title": "Sweep tickets", "role": "analyst",
       "priority": "high", "label": "sweep", "prompt": "sweep the tickets"})
taskctl.main(["queue", "--title", "Buy milk", "--executor", "me", "milk"])
check("a reminder parses with no prompt", _captured[-1],
      {"verb": "queue", "title": "Buy milk", "executor": "me",
       "label": "milk", "prompt": ""})
_before2 = len(_captured)
taskctl.main(["queue", "--title", "No prompt", "agenty"])
check("an agent queue without a prompt is refused at the caller",
      len(_captured), _before2)
taskctl.main(["run", "sweep"])
check("run parses", _captured[-1], {"verb": "run", "label": "sweep"})
taskctl.main(["done", "milk"])
check("done parses", _captured[-1], {"verb": "done", "label": "milk"})
taskctl.request = _real_request

print("\n  the crash fallback reader\n")

from vori import crash

crashdir = tempfile.mkdtemp()
synth = os.path.join(crashdir, "dead-session.jsonl")
with open(synth, "w") as f:
    f.write("\n".join([
        json.dumps({"type": "user",
                    "message": {"content": "do the thing"}}),
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "never said aloud"}]}}),
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Reading the config first."}]}}),
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read",
             "input": {"file_path": "/tmp/proj/config.py"}}]}}),
        "this line is not json {",
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit",
             "input": {"file_path": "/tmp/proj/router.py"}}]}}),
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "You've hit your session limit"}]}}),
        json.dumps({"type": "last-prompt"}),
    ]) + "\n")

tail = crash.read_tail(synth)
check("the last words survive", tail.texts[-1], "You've hit your session limit")
check("thinking was never said, so it isn't words", len(tail.texts), 2)
check("tool calls become activities",
      tail.tools, ["reading config.py", "editing router.py"])
check("a corrupt line hides only itself", len(tail.tools), 2)

state = crash.describe(tail)
check("the report names the last work",
      "reading config.py, then editing router.py" in state, True)
check("...and quotes the dying words",
      "You've hit your session limit" in state, True)
check("actions alone still make a report",
      crash.describe(crash.Tail(tools=["running a command"])),
      "last seen running a command, and it never wrote another word")
check("dying words are clipped, not recited",
      len(crash.describe(crash.Tail(texts=["word " * 60]))) < 200, True)
check("a missing transcript stays quiet",
      crash.partial_state(os.path.join(crashdir, "no.jsonl")), "")
check("an unrecorded path stays quiet", crash.partial_state(""), "")

# The tail window may open mid-line on a big transcript; the cut line must
# hide only itself, exactly like a corrupt one.
big = os.path.join(crashdir, "big.jsonl")
with open(big, "w") as f:
    f.write(json.dumps({"type": "user",
                        "message": {"content": "x" * 5000}}) + "\n")
    f.write(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Nearly there."}]}}) + "\n")
check("a windowed read still finds the tail",
      "Nearly there." in crash.describe(crash.read_tail(big, tail_bytes=2048)),
      True)

# A crashed SESSION leaves orphans: records still open, no worker anywhere.
# query reads their transcript on demand — lazy, and only when the worker
# left neither summary nor result.
_state_runtime.reset()
pool2 = workers.WorkerPool(on_event=on_event, store=tasks.TaskStore(
    root=tempfile.mkdtemp()))
lane_repo.bind(pool2)
pool2.store.save(tasks.TaskRecord(
    label="orphan", prompt="a long job", status=tasks.RUNNING,
    session_id="dead-1", transcript_path=synth,
    # spawn() always stamps this before anything else — a real RUNNING
    # record never lacks it. Without it, no_process_evidence() reads the
    # record as never having been born and reconcile refuses to touch it.
    spawned_at=time.time() - 3600))
check("a crashed session's orphan reads its transcript",
      "editing router.py" in pool2.query("orphan").get("partial_state", ""),
      True)
pool2.store.save(tasks.TaskRecord(
    label="done", status=tasks.FINISHED, result="Handover: all good.",
    transcript_path=synth))
check("a real handover outranks the transcript",
      "partial_state" in pool2.query("done"), False)

# The two real deaths this reader was built against, when they're on disk.
_real = {
    "bbf58580 (died mid-research)":
        ("~/.claude/projects/-Users-alex--vori-worktrees-filler-delta/"
         "bbf58580-2fdb-48c5-bd68-a0bbfccadb31.jsonl", "editing filler.py"),
    "f977611f (failed, edits landed)":
        ("~/.claude/projects/-Users-alex--vori-worktrees-live-partials/"
         "f977611f-7d6e-46d6-bd98-91704e4a09ac.jsonl", "editing test_ui.py"),
}
for name, (path, doing) in _real.items():
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        print(f"        (skipped {name}: transcript not on this machine)")
        continue
    s = crash.partial_state(path)
    check(f"{name} names its last work", doing in s, True)
    check(f"{name} names its cause of death", "session limit" in s, True)

print("\n  show-component: a diagram warning rides along, never blocks\n")

# The original `server`/`pool` were stopped at the end of the first try/
# finally above; this section needs its own live socket, and therefore its
# own WorkerPool (the state runtime allows one claimant at a time).
_state_runtime.reset()
workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "test-component.sock")
comp_pool = workers.WorkerPool(on_event=lambda *a: None, store=tasks.TaskStore(
    root=tempfile.mkdtemp()))
lane_repo.bind(comp_pool)
comp_server = workers.VerbServer(comp_pool)
comp_server.start()
_shown: list[dict] = []
comp_server.on_component = lambda obj: (_shown.append(obj), (True, "shown"))[1]
try:
    r = taskctl.request(
        {"verb": "show-component", "component": {
            "type": "diagram",
            "text": "timeline\n  title Ops\n  Standup : 19:43 update"}},
        path=workers.SOCKET_PATH)
    check("a broken timeline still shows (fallback stays the browser's job)",
          r["ok"], True)
    check("...and the JSON line names what Mermaid would object to",
          "19:43" in r.get("warning", ""), True)
    check("...and the object still reached the screen unmodified",
          len(_shown) == 1, True)

    r = taskctl.request(
        {"verb": "show-component", "component": {
            "type": "diagram", "boxes": ["mic", "vad"]}},
        path=workers.SOCKET_PATH)
    check("a clean diagram carries no warning", "warning" in r, False)
finally:
    comp_server.stop()

print("\n  the worker's own news line\n")

check("the NEWS line is parsed out, not paid for",
      news_line("Did the thing.\nChanged three files.\n"
                "NEWS: the auth retry now backs off and the tests pass"),
      "the auth retry now backs off and the tests pass")
check("the LAST news line wins over a quoted instruction",
      news_line("The brief said to end with NEWS: a line.\nDone.\n"
                "NEWS: renamed the module and nothing else changed"),
      "renamed the module and nothing else changed")
check("case and list markers are tolerated",
      news_line("- news: tests are green after the fix"),
      "tests are green after the fix")
check("a handover without one falls through",
      news_line("Just a plain handover, no closing line."), None)
check("a rambling news paragraph is distrusted",
      news_line("NEWS: " + "word " * 80), None)

print("\n  the worker's own follow-up line (attention queue §6)\n")

check("a FOLLOW-UP line is parsed out, same shape as NEWS",
      follow_up_line("Did the thing.\nNEWS: it is done\n"
                     "FOLLOW-UP: merge task/handoff once the user reviews it"),
      "merge task/handoff once the user reviews it")
check("absent when the worker left nothing to act on — no fallback guess",
      follow_up_line("Did the thing.\nNEWS: it is done"), None)
check("case and list markers are tolerated, same as NEWS",
      follow_up_line("- follow-up: kill the leaked tmux server at pid 74543"),
      "kill the leaked tmux server at pid 74543")
check("the LAST follow-up line wins over a quoted instruction",
      follow_up_line("The brief mentions FOLLOW-UP: as a marker.\n"
                     "FOLLOW-UP: drop the superseded branch"),
      "drop the superseded branch")
check("a rambling follow-up paragraph is distrusted",
      follow_up_line("FOLLOW-UP: " + "word " * 80), None)

print("\n  A1: bindings carry the agent's own slug, not the seed word\n")

agent_team = roles.default_vocabulary()
agent_store = tasks.TaskStore(root=tempfile.mkdtemp())
agent_store.save(tasks.TaskRecord(
    label="resolves", prompt="x", spawned_at=1.0, role="specialist"))
agent_store.save(tasks.TaskRecord(
    label="orphaned-word", prompt="x", spawned_at=1.0,
    role="a-word-nobody-uses"))
_state_runtime.reset()
workers.WorkerPool(on_event=lambda *a: None, store=agent_store)

fresh_store = tasks.TaskStore(root=agent_store.root)
check("a role that still resolves gets the current slug migrated in",
      fresh_store.load("resolves").agent, agent_team["specialist"].slug)
check("a word that resolves nowhere is left empty, not guessed",
      fresh_store.load("orphaned-word").agent, "")
check("...and the miss is flagged, exactly once",
      len([r for r in tasklog.read(label="orphaned-word")
           if r.get("kind") == "agent-migration"]), 1)

_state_runtime.reset()
agent_pool = workers.WorkerPool(on_event=lambda *a: None, store=tasks.TaskStore(
    root=tempfile.mkdtemp()))
lane_repo.bind(agent_pool)
ok, _ = agent_pool.spawn("spawned", "x", role="specialist")
check("spawn resolves the role to a slug on the record",
      agent_pool.store.load("spawned").agent, agent_team["specialist"].slug)

ok, _ = agent_pool.queue_task("queued", "x", title="Queued", executor="specialist")
check("queue_task resolves the role to a slug on the record",
      agent_pool.store.load("queued").agent, agent_team["specialist"].slug)

agent_pool.edit_queued("queued", role="planner")
check("edit_queued re-resolves the slug when the role changes",
      agent_pool.store.load("queued").agent, agent_team["planner"].slug)

print("\n  A2 part 1: a role that no longer resolves persists why, on disk\n")

_state_runtime.reset()
blocked_store = tasks.TaskStore(root=tempfile.mkdtemp())
blocked_store.save(tasks.TaskRecord(
    label="stuck", prompt="x", spawned_at=1.0, session_id="fake-session-2",
    role="a-word-nobody-uses", status=tasks.BLOCKED))
blocked_pool = workers.WorkerPool(on_event=lambda *a: None, store=blocked_store)
lane_repo.bind(blocked_pool)
ok, _ = blocked_pool.resume("stuck")
check("resume still refuses an unresolved role", ok, False)

# The reload, not the in-memory `rec`, is what proves the refusal is
# durable: a dropped `store.save` would still leave the live object BLOCKED.
reloaded = tasks.TaskStore(root=blocked_store.root).load("stuck")
check("...and the refusal is durable: BLOCKED on a fresh read from disk",
      reloaded.status, tasks.BLOCKED)
check("...naming the unresolved word, not just returned and discarded",
      "a-word-nobody-uses" in reloaded.question, True)

print("\n  A2 part 2: a roster change retries a blocked agent\n")

_state_runtime.reset()
_prior_vori_home = os.environ.get("VORI_HOME")
os.environ["VORI_HOME"] = tempfile.mkdtemp()
try:
    from vori.extensions import agents as ext_agents
    from vori.storage import bootstrap as vault_bootstrap
    from vori.storage.writer import VaultWriter

    report = vault_bootstrap.start(skip_lock=True)
    vwriter = VaultWriter(report.vault)

    created = ext_agents.create_agent(
        {"name": "Old Retryer", "use_when": "retry test", "body": ""},
        writer=vwriter, actor="test")
    slug = created["slug"]

    retry_store = tasks.TaskStore(root=tempfile.mkdtemp())
    retry_store.save(tasks.TaskRecord(
        label="stuck-retry", prompt="x", spawned_at=1.0,
        session_id="fake-session-3", role="New Retryer",
        status=tasks.BLOCKED))
    retry_pool = workers.WorkerPool(on_event=lambda *a: None, store=retry_store)
    lane_repo.bind(retry_pool)
    check("the newly built pool is the one `current()` now answers with",
          workers.current() is retry_pool, True)

    # `resume` is faked here, same as the design calls for: this test proves
    # the extension write reaches `retry_unresolved_agents`, not that a real
    # CLI session can be resumed (that's `resume`'s own test, above).
    retried: list[str] = []

    def _fake_resume(label: str) -> tuple[bool, str]:
        retried.append(label)
        r = retry_pool.store.load(label)
        r.status = tasks.RUNNING
        retry_pool.store.save(r)
        return True, label

    retry_pool.resume = _fake_resume

    ext_agents.update_agent(slug, {"name": "New Retryer"},
                            writer=vwriter, actor="test")
    check("renaming the agent's word back to a match retries the task",
          retried, ["stuck-retry"])
    check("...and the record actually leaves BLOCKED as a result",
          retry_store.load("stuck-retry").status, tasks.RUNNING)
finally:
    if _prior_vori_home is None:
        os.environ.pop("VORI_HOME", None)
    else:
        os.environ["VORI_HOME"] = _prior_vori_home

print("\n  the summariser fallback\n")

check("first sentence survives a missing model",
      first_sentence("Changed the router. Then a lot more detail."),
      "Changed the router.")
check("an empty handover is named, not hidden",
      first_sentence(""), "it left no summary")

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
