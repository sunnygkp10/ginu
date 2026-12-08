"""T30 — sub-agent visibility and the close-mid-run rules (vscode design
§13.5–§13.7), records A23 and A24.

The stream is a recording (`scripts/fixtures/claude-stream/subagent-stream.jsonl`,
CLI 2.1.284: one foreground sub-agent that runs a Bash command that asks).
It is replayed through a REAL `ClaudeBridge._handle` into a REAL `IdeWorker`'s
own callbacks; only the process is fake. The recording holds one foreground
sub-agent, so the second is that same recorded segment with its ids remapped
(`_second`): the shapes are the CLI's, the ids and the description are not.

Run:  python scripts/test_ide_subagents.py   (or pytest)
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import tasks, workers  # noqa: E402
from vori.cli_bridge import ClaudeBridge  # noqa: E402
from vori.state import runtime  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ide_worker import (FakeBridge, FakeTurn, _Outbound, _session,  # noqa: E402
                             _turn_log, _wait, with_env)

STREAM = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "fixtures", "claude-stream", "subagent-stream.jsonl")
RECORDED = [json.loads(line) for line in open(STREAM) if line.strip()]
A_ID = "toolu_01aQypgFCEk6NeVzaYsgMplI"
A_AGENT = "ac8fd50b7c1cb19cb"


def _segment(i, j):
    """Recorded events i..j as the first sub-agent's; the foreground one."""
    return RECORDED[i:j + 1]


def _second(events):
    """The same recorded events as a second sub-agent: ids and words remapped."""
    raw = json.dumps(events)
    for old, new in ((A_ID, "toolu_SECOND_AGENT_CALL"),
                     (A_AGENT, "a4fa497a6f3812155"),
                     ("toolu_014yp0ps6OLMyOOkUZ8CFKFa", "toolu_SECOND_BASH"),
                     ("fg probe", "second probe")):
        raw = raw.replace(old, new)
    return json.loads(raw)


def _real_bridge(w):
    """A real ClaudeBridge on the tab's own callbacks (no process)."""
    kw = w.bridge.kw
    b = ClaudeBridge(on_text=kw["on_text"], on_block_end=kw["on_block_end"],
                     on_tool_use=kw["on_tool_use"],
                     on_tool_result=kw["on_tool_result"],
                     on_permission=kw["on_permission"] or (lambda *a: None))
    b.on_tool_call = w.bridge.on_tool_call
    b.on_permission_meta = w.bridge.on_permission_meta
    b.on_task_event = w.bridge.on_task_event
    return b


def _tab(pool, folder, title="parser fix"):
    FakeBridge.next_turn = FakeTurn("ok")
    ok, label = pool.spawn_ide("t", folder, "fix the parser")
    assert ok, label
    w = pool.get(label)
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._watching)
    w.rec.title = title
    return w


def _busy(w, pool=None, status=tasks.RUNNING):
    w.rec.status = status
    if pool is not None:
        pool.store.save(w.rec)      # `ide_close` reads the stored record


def _tab_view(pool, w):
    """The tab as the `ide` slice carries it, read back off the real pen."""
    pool._ide_put(w.rec, w)
    return runtime.get().snapshot("ide")[0]["tabs"][w.rec.label]


@with_env
def test_two_sub_agents_appear_and_end_on_the_record(env):
    pool, folder, _, events = env
    w = _tab(pool, folder)
    _busy(w)
    b = _real_bridge(w)
    a = _segment(3, 15)
    s2 = _second(a)
    # both start (the recorded assistant tool_use + system task_started) ...
    for e in a[:2] + s2[:2]:
        b._handle(e)
    v = _tab_view(pool, w)
    assert [(sa["description"], sa["status"]) for sa in v["subagents"]] == [
        ("fg probe", "running"), ("second probe", "running")], v["subagents"]
    assert v["subagents_running"] == 2
    assert pool.ide_stats()["subagents"] == 2
    # ... then each runs its recorded Bash and ends
    for e in a[2:] + s2[2:]:
        b._handle(e)
    v = _tab_view(pool, w)
    assert [(sa["description"], sa["status"], sa["tools"])
            for sa in v["subagents"]] == [
        ("fg probe", "ended", 1), ("second probe", "ended", 1)], v["subagents"]
    assert v["subagents_running"] == 0
    assert all(sa["started_at"] for sa in v["subagents"])
    assert pool.ide_stats()["subagents"] == 0
    # taskctl query carries them too
    q = pool.query(w.rec.label)
    assert [sa["description"] for sa in q["subagents"]] == ["fg probe",
                                                            "second probe"]


@with_env
def test_the_record_keeps_the_last_five_of_the_turn_and_a_new_turn_clears_it(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    for i in range(7):
        w._start_subagent(f"c{i}", f"job {i}")
    assert [sa["id"] for sa in w.subagent_log] == [f"c{i}" for i in range(2, 7)]
    FakeBridge.next_turn = FakeTurn("next")
    w._send("another")
    assert w.subagent_log == []


class _Proc:
    class stdin:
        @staticmethod
        def write(x): pass

        @staticmethod
        def flush(): pass

    def poll(self):
        return None


@with_env
def test_a_sub_agents_words_and_usage_are_not_the_tabs(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    _busy(w)
    spoken = []
    b = _real_bridge(w)
    b.on_text = lambda t: spoken.append(t)
    b.proc, b.session_id = _Proc(), "s"
    turn = b.send("go")
    b._handle({"type": "stream_event", "parent_tool_use_id": A_ID,
               "event": {"type": "content_block_delta",
                         "delta": {"type": "text_delta", "text": "inner"}}})
    b._handle({"type": "assistant", "parent_tool_use_id": A_ID,
               "message": {"content": [{"type": "text", "text": "inner words"}],
                           "usage": {"input_tokens": 999999}}})
    b._handle({"type": "assistant", "parent_tool_use_id": None,
               "message": {"content": [{"type": "text", "text": "mine"}],
                           "usage": {"input_tokens": 5}}})
    assert spoken == []
    assert turn.text_blocks == ["mine"], turn.text_blocks
    assert turn.max_call_tokens == 5, turn.max_call_tokens


@with_env
def test_the_main_outbound_gets_nothing_from_the_replay(env):
    pool, folder, _, events = env
    w = _tab(pool, folder)
    _busy(w)
    del events[:]
    b = _real_bridge(w)
    for e in _segment(3, 15) + _second(_segment(3, 15)):
        b._handle(e)
    assert any(k == "tool" for k, _l, _d in events), \
        "the replay should have produced worker events"
    sess = _session()
    for kind, _label, detail in events:
        sess._on_worker_event(kind, w.rec, detail)
    assert sess._outbound.pushed == [], sess._outbound.pushed
    assert sess._pool.mock_calls == [], sess._pool.mock_calls


@with_env
def test_the_marker_line_counts_them_and_names_no_conversation(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    FakeBridge.next_turn = FakeTurn("two")
    ok, label2 = pool.spawn_ide("t2", folder, "other")
    assert ok
    assert _wait(lambda: pool.get(label2).rec.status == tasks.IDLE)
    assert pool.ide_marker().endswith("2 chats: 2 idle"), pool.ide_marker()
    _busy(w)
    b = _real_bridge(w)
    for e in _segment(3, 4) + _second(_segment(3, 4)):
        b._handle(e)
    line = pool.ide_marker()
    assert '"parser fix" busy, 2 sub-agents, 1 idle' in line, line
    assert "2 chats" in line and "fix the parser" not in line
    # and it rides the per-turn marker
    from vori.prompts import mode_marker
    assert line in mode_marker("voice", ide=line)
    assert "VS Code" not in mode_marker("voice")


@with_env
def test_the_session_hands_the_marker_and_the_health_counts_to_the_pool(env):
    """`VoiceSession._ide_marker` reads the pool; and the two wiring lines are
    in the session source (a source pin: booting a whole session here would
    test everything but this)."""
    import inspect
    from vori.session import VoiceSession
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    sess = _session()
    sess._pool = pool
    assert sess._ide_marker() == pool.ide_marker() != ""
    sess._pool = None
    assert sess._ide_marker() == ""
    src = inspect.getsource(VoiceSession)
    assert "server.ide_stats_fn = self._pool.ide_stats" in src
    assert "ide=self._ide_marker()" in src


@with_env
def test_health_ide_subagents_over_the_real_door(env):
    import urllib.request
    import tempfile
    from vori.state.relay import Relay
    from vori.state.server import StateServer
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    _busy(w)
    b = _real_bridge(w)
    for e in _segment(3, 4) + _second(_segment(3, 4)):
        b._handle(e)
    with tempfile.TemporaryDirectory() as web:
        open(os.path.join(web, "index.html"), "w").write("<title>vori</title>")
        srv = StateServer(runtime.Runtime(), Relay(runtime.Runtime()),
                          port=0, web_root=web)
        srv.ide_stats_fn = pool.ide_stats
        try:
            body = json.load(urllib.request.urlopen(
                f"http://127.0.0.1:{srv.port}/health", timeout=5))
        finally:
            srv.stop()
    assert body["ide"] == {"tabs": 1, "live": 1, "busy": 1, "subagents": 2}, body


@with_env
def test_the_typed_row_says_how_many_the_turn_started(env):
    pool, folder, _, _ = env
    FakeBridge.next_turn = FakeTurn("done")
    ok, label = pool.spawn_ide("t", folder, "go")
    assert ok
    w = pool.get(label)
    assert _wait(lambda: w.rec.status == tasks.IDLE)
    rows = [r for r in _turn_log() if r.get("outcome") == "typed"]
    assert rows and rows[-1]["subagents"] == 0, rows
    FakeBridge.next_turn = FakeTurn("again")
    w2 = _tab(pool, folder)
    # a turn that starts two and ends
    w2._send("fan out")
    w2._start_subagent("x1", "one")
    w2._start_subagent("x2", "two")
    w2._judge_turn(FakeTurn("fanned"))
    rows = [r for r in _turn_log() if r.get("outcome") == "typed"]
    assert rows[-1]["subagents"] == 2 and rows[-1]["chars"] == len("fan out"), rows


@with_env
def test_an_ask_from_a_sub_agent_is_labelled_in_the_tab(env):
    """T3's recorded `control_request`: tagged `agent_id`, which only the
    recorded `task_started` ties to the Agent call (A21's correction)."""
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    _busy(w)
    b = _real_bridge(w)
    for e in _segment(3, 4):
        b._handle(e)
    ask = RECORDED[10]
    assert ask["request"]["agent_id"] == A_AGENT
    b._handle(ask)
    assert w._ask_sub[ask["request_id"]] == "fg probe"
    assert w.gate.subagent_of(ask["request_id"]) == "fg probe"
    # a request the CLI doesn't tag stays the chat's own
    b._handle({"type": "control_request", "request_id": "r2", "request": {
        "subtype": "can_use_tool", "tool_name": "Bash",
        "input": {"command": "ls"}, "tool_use_id": "toolu_own"}})
    assert w.gate.subagent_of("r2") == ""


@with_env
def test_an_ask_entry_names_the_sub_agent(env):
    from vori import permissions
    entries = []

    class W:
        def update(self, fn, kind="", payload=None):
            d = {"pending": []}
            fn(d)
            entries.extend(d["pending"])
    orig = permissions._state
    permissions._state = lambda: W()
    try:
        g = permissions.PermissionGate(respond=lambda *a: None,
                                       workspace="/tmp", label="tab")
        g.subagent_of = lambda rid: "find callers" if rid == "r1" else ""
        g.handle("r1", "Bash", {"command": "git push origin main"})
        g.handle("r2", "Bash", {"command": "git push origin main"})
    finally:
        permissions._state = orig
    by = {e["request_id"]: e for e in entries}
    assert by["r1"]["subagent"] == "find callers"
    assert "subagent" not in by["r2"]


def test_a23_turn_usage_excludes_sub_agent_tokens_modelusage_has_them():
    """A23 against T3's recording: `result.usage` is the tab's own model;
    the sub-agent's tokens are in `modelUsage` only."""
    result = RECORDED[21]
    assert result["type"] == "result"
    own = result["modelUsage"]["claude-sonnet-5"]
    sub = result["modelUsage"]["claude-haiku-4-5-20251001"]
    assert result["usage"]["output_tokens"] == own["outputTokens"]
    assert result["usage"]["output_tokens"] != (own["outputTokens"]
                                                  + sub["outputTokens"])
    # the bridge carries it on the turn
    bridge = ClaudeBridge(on_text=lambda t: None)
    bridge.proc = _Proc()
    bridge.session_id = "s"
    t = bridge.send("go")
    bridge._handle(result)
    assert set(t.model_usage) == {"claude-sonnet-5",
                                  "claude-haiku-4-5-20251001"}


@with_env
def test_close_without_stop_on_a_busy_tab_refuses(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    _busy(w)
    for st in (tasks.RUNNING, tasks.SPAWNED, tasks.BLOCKED):
        _busy(w, pool, st)
        ok, why = pool.ide_close(w.rec.label)
        assert not ok and "mid-turn" in why, (st, why)
        assert w.rec.status == st and w.bridge.alive
    # an idle tab closes with no stop
    _busy(w, pool, tasks.IDLE)
    ok, _ = pool.ide_close(w.rec.label)
    assert ok and w.rec.status == tasks.DONE


@with_env
def test_close_with_stop_sends_interrupt_before_done_and_ends_the_sub_agents(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    _busy(w, pool)
    b = _real_bridge(w)
    for e in _segment(3, 4):
        b._handle(e)
    assert w.running_subagents() == 1
    order = []
    fake = w.bridge
    fake.interrupt = lambda: order.append(("interrupt", w.rec.status))
    orig_stop = fake.stop
    def stop():
        order.append(("stop", w.rec.status))
        orig_stop()
    fake.stop = stop
    ok, why = pool.ide_close(w.rec.label, stop=True)
    assert ok, why
    assert order[0] == ("interrupt", tasks.RUNNING), order    # before `done`
    assert order[-1][0] == "stop" and not fake.alive          # nothing left
    assert w.rec.status == tasks.DONE
    assert w.running_subagents() == 0
    assert [sa["status"] for sa in w.subagent_log] == ["stopped"]


@with_env
def test_a_restart_mid_turn_says_the_sub_agent_work_was_lost(env):
    pool, folder, _, _ = env
    w = _tab(pool, folder)
    rec = w.rec
    rec.status, rec.pid = tasks.RUNNING, 0
    pool.workers.pop(rec.label)
    w.retire()
    pool.store.save(rec)
    pool._reconcile(rec)
    assert rec.status == tasks.PARKED                # the tab stays open
    tab_lines = runtime.get().snapshot("ide")[0]["tabs"][rec.label]["lines"]
    texts = [ln["text"] for ln in tab_lines]
    assert workers.LOST_TURN_NOTE in texts, texts
    assert workers.LOST_TURN_NOTE == (
        "Ginu restarted while answering. Sub-agent work in that turn was lost.")
    assert [ln for ln in tab_lines if ln.get("resend")]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok    {t.__name__}")
        except Exception:
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL  {t.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
