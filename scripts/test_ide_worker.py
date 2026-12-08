"""T9 — the VS Code tab's worker (`IdeWorker`), against a fake bridge.

A tab is not a lane: no worktree, no branch, no harvest, no Stop hook, and no
seat in WORKER_CAP. Each test below is the refusal side of one of those.

Run:  python scripts/test_ide_worker.py   (or pytest — nothing here needs it)
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

from vori import branches, clock, tasklog, tasks, workers  # noqa: E402
from vori.state import runtime as _state_runtime  # noqa: E402
from vori.config import CFG  # noqa: E402


HARVEST_CALLS: list = []


class FakeTurn:
    def __init__(self, text="", is_error=False, max_call_tokens=0,
                 compact_error=""):
        self.full_text = text
        self.is_error = is_error
        self.was_interrupted = False
        self.max_call_tokens = max_call_tokens
        self.compact_error = compact_error


class FakeBridge:
    """Same surface as the CLI bridge, no process. `next_turn` is what the
    worker's waiter sees; None means the turn never ends."""
    instances: list["FakeBridge"] = []
    next_turn: FakeTurn | None = None

    def __init__(self, **kw):
        self.kw = kw
        self.sent: list[str] = []
        self.session_id = "fake-session"
        self.alive = True
        # The turn is claimed at construction, so a waiter left over from an
        # earlier test can never steal it.
        self.turn, FakeBridge.next_turn = FakeBridge.next_turn, None
        FakeBridge.instances.append(self)

    def start(self):
        pass

    def send(self, text):
        self.sent.append(text)
        return object()     # a handle, as the real bridge returns: a waiter
                            # tells "the turn I judged" from "the next one" by it

    def wait_for_turn(self, timeout=0, turn=None):
        # Blocks like the real bridge: a turn that has not ended is a wait,
        # not silence. Returns only when a turn arrives or the bridge stops.
        while self.alive and self.turn is None:
            time.sleep(0.02)
        t, self.turn = self.turn, None
        return t

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


class _Patch:
    """monkeypatch, minus pytest: `setattr` now, undone on exit."""

    def __init__(self):
        self._undo = []

    def setattr(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self):
        for obj, name, old in reversed(self._undo):
            setattr(obj, name, old)


@contextlib.contextmanager
def env_ctx():
    _state_runtime.reset()      # a pool claims the agents slice, once
    monkeypatch = _Patch()
    tmp_path = __import__("pathlib").Path(tempfile.mkdtemp())
    old_home = os.environ.get("VORI_HOME")
    os.environ["VORI_HOME"] = str(tmp_path / "home")     # sessions/ log lands here
    try:
        yield _env(monkeypatch, tmp_path)
    finally:
        monkeypatch.undo()
        if old_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = old_home


def with_env(fn):
    def run():
        with env_ctx() as env:
            fn(env)
    run.__name__ = fn.__name__
    return run


def _env(monkeypatch, tmp_path):
    monkeypatch.setattr(tasklog, "PATH", str(tmp_path / "task-log.jsonl"))
    monkeypatch.setattr(workers, "bridge_for", lambda **kw: FakeBridge(**kw))
    monkeypatch.setattr(workers, "SOCKET_PATH", str(tmp_path / "t.sock"))
    monkeypatch.setattr(CFG, "WORKER_WORKTREES", True)
    monkeypatch.setattr(CFG, "INCOGNITO", False)
    monkeypatch.setattr(CFG, "TURN_LOG", True)
    monkeypatch.setattr(CFG, "TURN_LOG_PATH", str(tmp_path / "turn-log.jsonl"))
    monkeypatch.setattr(CFG, "TRANSCRIPT_DIR", str(tmp_path / "transcripts"))
    monkeypatch.setattr(CFG, "WORKER_PERMISSIONS", True)
    monkeypatch.setattr(workers, "main_prompt", "MAIN-BRAIN-PROMPT")
    lane_settings = tmp_path / "lane.json"
    ide_settings = tmp_path / "ide.json"
    lane_settings.write_text(json.dumps({"hooks": {"Stop": [], "PreToolUse": []}}))
    ide_settings.write_text(json.dumps(workers.ide_hooks_settings("/x/lease_hook.py")))
    monkeypatch.setattr(workers, "lease_wiring",
                        {"settings_path": str(lane_settings), "env": {}})
    monkeypatch.setattr(workers, "ide_wiring",
                        {"settings_path": str(ide_settings),
                         "env": {"VORI_LEASE_PORT": "1"}})
    FakeBridge.instances.clear()
    FakeBridge.next_turn = None

    HARVEST_CALLS.clear()

    def boom(*a, **k):
        # Recorded AND raised: `_harvest` swallows a raise into a note, so a
        # raise alone could pass a test that should fail.
        HARVEST_CALLS.append(a)
        raise AssertionError("branches.harvest was called for a tab")
    monkeypatch.setattr(branches, "harvest", boom)
    events = []
    pool = workers.WorkerPool(
        on_event=lambda k, r, d: events.append((k, r.label, d)),
        store=tasks.TaskStore(root=str(tmp_path / "store")))
    lane_repo.bind(pool)
    folder = tmp_path / "proj"
    folder.mkdir()
    return pool, str(folder), monkeypatch, events


def _wait(pred, s=2.0):
    end = time.time() + s
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@with_env
def test_spawn_has_no_worktree_and_no_branch(env):
    pool, folder, mp, _ = env
    mp.setattr(pool, "_make_worktree",
               lambda *a, **k: (_ for _ in ()).throw(AssertionError("worktree")))
    ok, label = pool.spawn_ide("vscode-proj-1", folder, "hello")
    assert ok, label
    rec = pool.get(label).rec
    assert (rec.kind, rec.workdir) == ("ide", folder)
    assert rec.worktree_path == ""
    assert rec.branch == "" and rec.base_branch == "" and rec.commits == 0
    kw = FakeBridge.instances[-1].kw
    assert kw["workdir"] == folder
    assert pool.get(label).gate.workspace == folder


@with_env
def test_prompt_is_main_plus_addendum_not_the_lane_prompt(env):
    pool, folder, _, _ = env
    pool.spawn_ide("t", folder, "hi")
    sp = FakeBridge.instances[-1].kw["system_prompt"]
    assert sp.startswith("MAIN-BRAIN-PROMPT")
    assert workers.IDE_ADDENDUM in sp
    assert workers._WORKER_MARKER not in sp


@with_env
def test_settings_file_has_the_lease_hook_and_no_stop_hook(env):
    pool, folder, _, _ = env
    pool.spawn_ide("t", folder, "hi")
    path = FakeBridge.instances[-1].kw["settings_path"]
    hooks = json.load(open(path))["hooks"]
    assert "Stop" not in hooks
    assert list(hooks) == ["PreToolUse"]
    assert "lease_hook" in hooks["PreToolUse"][0]["hooks"][0]["command"]
    # and the lane wiring is not what a tab was handed
    assert path != workers.lease_wiring["settings_path"]


def test_the_generated_hooks_never_grow_a_stop_hook():
    assert "Stop" not in workers.ide_hooks_settings("h.py")["hooks"]


@with_env
def test_harvest_is_never_called_on_spawn_or_cancel(env):
    pool, folder, _, _ = env      # branches.harvest already raises
    ok, label = pool.spawn_ide("t", folder, "hi")
    assert ok
    state = pool.get(label).cancel()
    assert "cancelled" in pool.get(label).rec.summary
    assert pool.get(label).rec.status == tasks.CANCELLED
    assert state
    assert HARVEST_CALLS == []


@with_env
def test_harvest_is_never_called_on_an_error_turn(env):
    pool, folder, _, _ = env
    FakeBridge.next_turn = FakeTurn("boom", is_error=True)
    ok, label = pool.spawn_ide("t", folder, "hi")
    assert ok
    w = pool.get(label)
    assert _wait(lambda: w.rec.status != tasks.RUNNING)
    assert w.rec.harvest_note == ""


@with_env
def test_harvest_is_never_called_when_the_process_dies(env):
    pool, folder, _, _ = env
    ok, label = pool.spawn_ide("t", folder, "hi")
    w = pool.get(label)
    assert workers._harvest(w.rec, "died") == ""
    assert w.rec.harvest_note == "" and HARVEST_CALLS == []


@with_env
def test_a_lane_still_harvests(env):
    """The guard is for tabs only — a lane record still reaches
    `branches.harvest` (which the fixture made raise, so it reports it)."""
    rec = tasks.TaskRecord(label="lane", worktree_path="/nowhere")
    assert "could not check" in workers._harvest(rec, "x")
    assert len(HARVEST_CALLS) == 1


@with_env
def test_eight_ide_workers_do_not_block_a_lane(env):
    pool, folder, mp, _ = env
    mp.setattr(CFG, "IDE_CAP", 8)
    mp.setattr(CFG, "WORKER_CAP", 1)
    mp.setattr(CFG, "WORKER_WORKTREES", False)
    for i in range(8):
        ok, why = pool.spawn_ide(f"tab-{i}", folder, "hi")
        assert ok, why
    ok, why = pool.spawn("a-lane", "do a thing")
    assert ok, why
    # and the lane really did take the one WORKER_CAP seat
    ok, why = pool.spawn("another-lane", "do a thing")
    assert not ok and "cap" in why


@with_env
def test_ide_cap_limits_tab_processes_and_lanes_do_not_count(env):
    pool, folder, mp, _ = env
    mp.setattr(CFG, "WORKER_WORKTREES", False)
    mp.setattr(CFG, "WORKER_CAP", 4)
    for i in range(CFG.IDE_CAP):
        assert pool.spawn_ide(f"tab-{i}", folder, "hi")[0]
    ok, why = pool.spawn_ide("one-too-many", folder, "hi")
    assert not ok and str(CFG.IDE_CAP) in why
    assert pool.spawn("a-lane", "x")[0]
    # lanes filling WORKER_CAP never stop a tab either
    mp.setattr(CFG, "IDE_CAP", 20)
    mp.setattr(CFG, "WORKER_CAP", 1)
    assert pool.spawn_ide("tab-after-lanes", folder, "hi")[0]


@with_env
def test_a_tab_needs_a_real_folder(env):
    pool, folder, _, _ = env
    ok, why = pool.spawn_ide("t", os.path.join(folder, "missing"), "hi")
    assert not ok and "folder" in why


def _run_tab(env, text, is_error=False):
    """Spawn a tab whose first turn ends with `text`; return (worker, bridge)."""
    pool, folder, _, _ = env
    FakeBridge.next_turn = FakeTurn(text, is_error=is_error)
    ok, label = pool.spawn_ide("t", folder, "hi")
    assert ok
    w = pool.get(label)
    assert _wait(lambda: w.rec.status != tasks.RUNNING), w.rec.status
    return w, FakeBridge.instances[-1]


@with_env
def test_a_question_ends_idle_not_blocked(env):
    w, _ = _run_tab(env, "I can do either. Which do you want?")
    assert w.rec.status == tasks.IDLE
    assert w.rec.question == "" and w.rec.blocked_since == 0
    assert [e for e in env[3] if e[0] == "blocked"] == []


@with_env
def test_no_news_line_sends_no_nudge_and_no_yield(env):
    w, bridge = _run_tab(env, "Done with the first part, more to come.")
    assert w.rec.status == tasks.IDLE
    time.sleep(0.2)
    assert bridge.sent == ["hi"], bridge.sent      # the first message only
    assert w._yielded == 0


@with_env
def test_a_finish_line_does_not_finish_a_tab(env):
    w, _ = _run_tab(env, "All done.\nNEWS: it is finished.")
    assert w.rec.status == tasks.IDLE
    assert [e for e in env[3] if e[0] in ("finished", "failed")] == []


@with_env
def test_an_error_turn_stays_open_and_the_next_message_resumes(env):
    w, bridge = _run_tab(env, "boom", is_error=True)
    assert w.rec.status == tasks.IDLE and w.rec.status in tasks.LIVE_STATES
    assert w.rec.result == "boom"
    assert [e for e in env[3] if e[0] == "failed"] == []
    FakeBridge.instances[-1].turn = FakeTurn("ok")
    assert w.send_message("again") == (True, "sent")
    assert _wait(lambda: w.rec.status == tasks.IDLE and bridge.sent == ["hi", "again"])


@with_env
def test_a_lane_still_judges_turns_as_before(env):
    """Refusal side: the override belongs to tabs. A lane's question still
    blocks, and a lane with no NEWS line still gets the nudge."""
    pool, folder, _, events = env
    w = pool.get(pool.spawn_ide("t", folder, "hi")[1])
    lane = workers.Worker(tasks.TaskRecord(label="lane"), pool.store,
                          lambda *a: events.append(a))
    lane.bridge = FakeBridge()
    lane._judge_turn(FakeTurn("Which one?"))
    assert lane.rec.status == tasks.BLOCKED
    assert w.rec.kind == workers.IDE_KIND


# -- T11: park, resume, compaction -------------------------------------------

class _Clock:
    """A fake `clock.now()`; the waiter thread never reads it."""
    def __init__(self, mp):
        self.t = 1000.0
        mp.setattr(clock, "now", lambda: self.t)

    def advance(self, s):
        self.t += s


def _idle_tab(env, text="ok", settle=True, **turn):
    """A tab whose first turn has ended (IDLE), with a fake clock. `settle=False`
    for a turn that goes on to compact: IDLE is a blink there."""
    pool, folder, mp, _ = env
    fc = _Clock(mp)
    FakeBridge.next_turn = FakeTurn(text, **turn)
    ok, label = pool.spawn_ide("t", folder, "hi")
    assert ok
    w = pool.get(label)
    if settle:
        assert _wait(lambda: w.rec.status == tasks.IDLE and not w._watching)
    return pool, w, FakeBridge.instances[-1], fc


@with_env
def test_a_tab_parks_after_thirty_idle_minutes_and_not_before(env):
    pool, w, bridge, fc = _idle_tab(env)
    fc.advance(1799)
    assert pool.park_sweep() == [] and w.rec.status == tasks.IDLE
    assert bridge.alive
    fc.advance(2)
    assert pool.park_sweep() == ["t"]
    assert w.rec.status == tasks.PARKED and not bridge.alive
    assert w.rec.session_id == "fake-session" and w.rec.pid == 0
    assert HARVEST_CALLS == []


@with_env
def test_a_tab_with_no_client_parks_after_ten_minutes(env):
    pool, w, bridge, fc = _idle_tab(env)
    w.set_client(False)
    fc.advance(599)
    assert pool.park_sweep() == [] and bridge.alive
    fc.advance(2)
    assert pool.park_sweep() == ["t"] and w.rec.status == tasks.PARKED


@with_env
def test_a_connected_tab_does_not_park_at_ten_minutes(env):
    pool, w, bridge, fc = _idle_tab(env)
    fc.advance(601)                       # the client is still attached
    assert pool.park_sweep() == [] and bridge.alive


@with_env
def test_the_no_client_clock_starts_when_the_client_leaves_if_later(env):
    pool, w, bridge, fc = _idle_tab(env)
    fc.advance(1000)                      # idle a while WITH a client
    w.set_client(False)
    fc.advance(599)
    assert pool.park_sweep() == []        # ten minutes from leaving, not from the turn
    fc.advance(2)
    assert pool.park_sweep() == ["t"]


@with_env
def test_a_tab_is_never_parked_mid_turn(env):
    pool, folder, mp, _ = env
    fc = _Clock(mp)
    FakeBridge.next_turn = None           # the turn never ends
    ok, label = pool.spawn_ide("t", folder, "hi")
    w = pool.get(label)
    w.set_client(False)
    fc.advance(10 * 3600)
    assert w.rec.status == tasks.RUNNING
    assert pool.park_sweep() == []
    assert w.park("forced") is False
    assert FakeBridge.instances[-1].alive and w.rec.status == tasks.RUNNING


@with_env
def test_a_message_resumes_a_parked_tab_with_the_stored_session_id(env):
    pool, w, bridge, fc = _idle_tab(env)
    fc.advance(1801)
    pool.park_sweep()
    assert w.rec.status == tasks.PARKED
    assert bridge.kw["resume"] is None    # the first process was fresh
    FakeBridge.next_turn = FakeTurn("back")
    assert w.send_message("again") == (True, "sent")
    fresh = FakeBridge.instances[-1]
    assert fresh is not bridge
    assert fresh.kw["resume"] == "fake-session"
    assert _wait(lambda: fresh.sent == ["again"])
    assert _wait(lambda: w.rec.status == tasks.IDLE)


@with_env
def test_a_restart_restores_a_tab_as_parked_not_orphaned(env):
    pool, w, _, _ = _idle_tab(env)
    rec_before = pool.store.load("t")
    assert rec_before.status == tasks.IDLE
    lane = tasks.TaskRecord(label="lane", status=tasks.RUNNING, pid=0,
                            spawned_at=time.time())
    pool.store.save(lane)
    # a new engine: same store, no workers, no processes
    _state_runtime.reset()
    pool2 = workers.WorkerPool(on_event=lambda *a: None,
                               store=tasks.TaskStore(root=pool.store.root))
    lane_repo.bind(pool2)
    stale = pool2.reconcile()
    assert pool2.store.load("t").status == tasks.PARKED
    assert pool2.store.load("lane").status == tasks.ORPHANED   # lanes still are
    assert "t" not in [r.label for r in stale]
    assert pool2.workers == {}            # nothing respawns until a message
    FakeBridge.next_turn = FakeTurn("back")
    w2 = pool2.get("t")
    assert w2 is not None and w2.send_message("hello again") == (True, "sent")
    assert FakeBridge.instances[-1].kw["resume"] == "fake-session"


@with_env
def test_a_lane_is_not_restored_by_get(env):
    pool, folder, _, _ = env
    pool.store.save(tasks.TaskRecord(label="lane", status=tasks.PARKED))
    assert pool.get("lane") is None       # only tabs come back from park


@with_env
def test_compaction_is_sent_once_past_sixty_percent(env):
    pool, w, bridge, fc = _idle_tab(env)  # small turn: nothing sent
    time.sleep(0.1)
    assert bridge.sent == ["hi"]
    big = CFG.IDE_CONTEXT_WINDOW * CFG.IDE_COMPACT_AT
    bridge.turn = None
    assert w.send_message("more") == (True, "sent")
    bridge.turn = FakeTurn("done", max_call_tokens=int(big))
    assert _wait(lambda: bridge.sent == ["hi", "more", "/compact"]), bridge.sent
    assert w.rec.status == tasks.RUNNING          # compacting is a turn
    bridge.turn = FakeTurn("", max_call_tokens=0)  # a compaction reports no usage
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._compacting)
    time.sleep(0.2)
    assert bridge.sent.count("/compact") == 1


@with_env
def test_no_compaction_below_the_threshold(env):
    pool, w, bridge, fc = _idle_tab(
        env, max_call_tokens=int(CFG.IDE_CONTEXT_WINDOW * CFG.IDE_COMPACT_AT) - 1)
    time.sleep(0.2)
    assert bridge.sent == ["hi"] and w.rec.status == tasks.IDLE


@with_env
def test_a_failed_compaction_is_not_retried_every_turn(env):
    big = int(CFG.IDE_CONTEXT_WINDOW * CFG.IDE_COMPACT_AT)
    pool, w, bridge, fc = _idle_tab(env, settle=False, max_call_tokens=big)
    assert _wait(lambda: bridge.sent == ["hi", "/compact"])
    bridge.turn = FakeTurn("", compact_error="boom")
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._compacting)
    bridge.turn = FakeTurn("again", max_call_tokens=big)
    w.send_message("next")
    time.sleep(0.3)
    assert bridge.sent == ["hi", "/compact", "next"], bridge.sent


@with_env
def test_a_tab_never_parks_while_compacting(env):
    big = int(CFG.IDE_CONTEXT_WINDOW * CFG.IDE_COMPACT_AT)
    pool, w, bridge, fc = _idle_tab(env, settle=False, max_call_tokens=big)
    assert _wait(lambda: bridge.sent == ["hi", "/compact"])
    fc.advance(3600)
    assert pool.park_sweep() == [] and bridge.alive


class _Outbound:
    def __init__(self):
        self.pushed = []

    def push(self, *a, **k):
        self.pushed.append((a, k))

    def drop_ref(self, *a, **k):
        self.pushed.append(("drop_ref", a))

    def drop_tag(self, *a, **k):
        self.pushed.append(("drop_tag", a))


def _session():
    from vori.session import VoiceSession
    sess = VoiceSession.__new__(VoiceSession)
    sess._outbound = _Outbound()
    # The path a real event takes past the guard reaches for the pool. A
    # recording stand-in lets the test fail on the outbound push itself,
    # not on a missing attribute.
    from unittest import mock
    sess._pool = mock.MagicMock()
    sess._awaiting_worker_reports = lambda: False
    sess._wakelock = type("W", (), {"acquire": lambda *a: None,
                                    "release": lambda *a: None})()
    return sess


def test_no_outbound_push_for_any_event_of_a_tab():
    sess = _session()
    rec = tasks.TaskRecord(label="tab", kind=workers.IDE_KIND, narrate=True)
    for kind in ("tool", "narration", "narrate_off", "blocked", "unblocked",
                 "finished", "failed", "cancelled", "orphaned", "anything"):
        sess._on_worker_event(kind, rec, "Something happened. Really.")
    assert sess._outbound.pushed == [], sess._outbound.pushed
    assert sess._pool.mock_calls == [], sess._pool.mock_calls


def test_a_lane_event_still_reaches_the_outbound_queue():
    sess = _session()
    rec = tasks.TaskRecord(label="lane", narrate=True)
    sess._on_worker_event("narration", rec, "Reading the config now.")
    assert sess._outbound.pushed, "the early return leaked onto lanes"


# -- T12: memory in, corpus out (design §3.4) ---------------------------------

def _rows(tmp_home_of_pool, kind="sessions"):
    day = __import__("glob").glob(os.path.join(os.environ["VORI_HOME"], "logs", kind, "*.jsonl"))
    out = []
    for f in sorted(day):
        out += [json.loads(l) for l in open(f) if l.strip()]
    return out


def _turn_log():
    p = CFG.TURN_LOG_PATH
    return [json.loads(l) for l in open(p)] if os.path.exists(p) else []


def _tab(pool, folder, name, first, reply):
    FakeBridge.next_turn = FakeTurn(reply)
    ok, label = pool.spawn_ide(name, folder, first)
    assert ok, label
    w = pool.get(label)
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._watching)
    return w


@with_env
def test_a_turn_writes_user_and_reply_rows_tagged_with_the_tab_and_via(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder, "t", "fix the parser", "Done: see `a.py:3`.")
    rows = [r for r in _rows(pool) if "who" in r]
    assert [(r["who"], r["text"]) for r in rows] == [
        ("user", "fix the parser"), ("vori", "Done: see `a.py:3`.")]
    assert all(r["session"] == f"ide-{w.rec.label}" and r["via"] == "vscode"
               for r in rows)


@with_env
def test_two_tabs_write_two_sessions(env):
    pool, folder, _, _ = env
    a = _tab(pool, folder, "a", "one", "r1")
    b = _tab(pool, folder, "b", "two", "r2")
    sessions = {r["session"] for r in _rows(pool) if "who" in r}
    assert sessions == {f"ide-{a.rec.label}", f"ide-{b.rec.label}"}
    assert a.rec.label != b.rec.label


@with_env
def test_incognito_writes_nothing_anywhere(env):
    pool, folder, mp, _ = env
    mp.setattr(CFG, "INCOGNITO", True)
    fc = _Clock(mp)
    w = _tab(pool, folder, "t", "secret", "reply")
    fc.advance(1801)
    assert pool.park_sweep() == [w.rec.label]
    assert _rows(pool) == []
    assert _turn_log() == []
    assert not os.path.exists(CFG.TRANSCRIPT_DIR) or not os.listdir(CFG.TRANSCRIPT_DIR)


@with_env
def test_a_typed_row_reaches_the_turn_log_and_the_learner_ignores_it(env):
    pool, folder, mp, _ = env
    from vori import eagerness
    _tab(pool, folder, "t", "hello there", "hi")
    typed = [r for r in _turn_log() if r["outcome"] == "typed"]
    assert len(typed) == 1
    assert typed[0]["via"] == "vscode" and typed[0]["chars"] == len("hello there")
    # "typed" is not a watched outcome: no state moves and the learner never
    # reports (it would call `log`) on it.
    learner = eagerness.learner()
    before = dict(learner.__dict__)
    learner.observe("typed", {"via": "vscode", "chars": 5},
                    log=lambda *a, **k: (_ for _ in ()).throw(AssertionError("reported")))
    assert dict(learner.__dict__) == before


@with_env
def test_parking_writes_a_summary_with_the_cli_session_and_folder(env):
    pool, folder, mp, _ = env
    fc = _Clock(mp)
    w = _tab(pool, folder, "t", "explain the build", "ok")
    fc.advance(1801)
    pool.park_sweep()
    sums = [r for r in _rows(pool) if r.get("kind") == "session-summary"
            and r["session"] == f"ide-{w.rec.label}"]   # other tests' timers share the clock
    assert len(sums) == 1, [(r["session"], r["text"]) for r in _rows(pool)]
    s = sums[0]
    assert s["session"] == f"ide-{w.rec.label}"
    assert s["cli_session"] == "fake-session" and s["cli_workdir"] == folder
    assert s["turns"] == 2 and s["user_turns"] == 1
    assert "explain the build" in s["text"]


@with_env
def test_each_tab_has_its_own_transcript_file(env):
    pool, folder, _, _ = env
    a = _tab(pool, folder, "a", "one", "r1")
    _tab(pool, folder, "b", "two", "r2")
    files = sorted(os.listdir(CFG.TRANSCRIPT_DIR))
    assert len(files) == 2 and all(f.startswith("ide-") and f.endswith(".md")
                                   for f in files)
    body = open(os.path.join(CFG.TRANSCRIPT_DIR,
                             [f for f in files if a.rec.label in f][0])).read()
    assert "**you**: one" in body and "**claude**: r1" in body and "two" not in body


@with_env
def test_recall_text_reaches_the_payload_but_not_the_log(env):
    pool, folder, _, _ = env
    asked = []
    pool.turn_context = lambda t, **kw: (asked.append(t), "[memory — learned:\nuse tabs]")[1]
    w = _tab(pool, folder, "t", "reformat it", "ok")
    assert asked == ["reformat it"]
    sent = FakeBridge.instances[-1].sent
    assert sent == ["[memory — learned:\nuse tabs]\n\nreformat it"]
    assert [r["text"] for r in _rows(pool) if r.get("who") == "user"] == ["reformat it"]


@with_env
def test_a_failing_recall_does_not_cost_the_turn(env):
    pool, folder, _, _ = env
    pool.turn_context = lambda t, **kw: 1 / 0
    _tab(pool, folder, "t", "go", "ok")
    assert FakeBridge.instances[-1].sent == ["go"]


@with_env
def test_compaction_gets_no_recall_and_no_row(env):
    pool, folder, mp, _ = env
    pool.turn_context = lambda t, **kw: "CTX"
    FakeBridge.next_turn = FakeTurn("done", max_call_tokens=10**9)
    ok, label = pool.spawn_ide("t", folder, "work")
    w = pool.get(label)
    assert _wait(lambda: "/compact" in FakeBridge.instances[-1].sent)
    assert FakeBridge.instances[-1].sent == ["CTX\n\nwork", "/compact"]
    assert [r["text"] for r in _rows(pool) if "who" in r] != []
    assert all(r["text"] != "/compact" for r in _rows(pool) if "who" in r)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok    {name}")
            except BaseException as e:      # noqa: BLE001
                failed += 1
                print(f"FAIL    {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failed else 0)
