"""T33 — the voice router (design §4.2): where a spoken utterance goes.

Part 1 is the table: every §4.2 rule and edge case as one row through
`Router.route`, with a fake scope call that records whether it was asked.
Part 2 is the pool: a tab mid-turn is never interrupted by speech — the
message waits and goes when the turn ends — and a misroute takes it back.
Part 3 is the session: a routed utterance reaches the tab and nothing of it
reaches the main brain; speech with VS Code focused leaves the main brain's
turn alone until the router says it was the main brain's; typing in VS Code
never preempts anything.

Two §4.2 rows are not the router's to decide and have no row here: engine
audio off and a muted mic. In both no utterance exists to route.

Run:  python scripts/test_ide_router.py   (or pytest)
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

os.environ.setdefault("VORI_HOME", os.path.join(
    tempfile.mkdtemp(prefix="vori-iderouter-"), "home"))
os.environ.setdefault("VORI_IDE_ROUTE_LOG_PATH", os.path.join(
    tempfile.mkdtemp(prefix="vori-iderouter-log-"), "route.jsonl"))

import numpy as np  # noqa: E402

from vori import clock, tasks  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ide_focus import FocusLog  # noqa: E402
from vori.ide_router import (  # noqa: E402
    AMBIGUOUS, CODE, INTERRUPT, MAIN, NOT_OPEN, REFUSE, TAB, VORI, WHICH_CHAT,
    Router, Tab, misroute_side, parse_address, parse_scope)

RUN, IDLE, PARK = tasks.RUNNING, tasks.IDLE, tasks.PARKED


# -- part 1: the table --------------------------------------------------------

class Scope:
    """The scope call, faked: answers `answer` and counts the asks."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __call__(self, text):
        self.asked.append(text)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Clock:
    def __init__(self):
        self.t = 500.0

    def __call__(self):
        return self.t


A = Tab("vscode-proj-1", "parser fix", IDLE, True)
B = Tab("vscode-proj-2", "docs", IDLE, True)
A_BUSY = Tab(A.id, A.title, RUN, True)
A_GONE = Tab(A.id, A.title, IDLE, False)
A_PARKED = Tab(A.id, A.title, PARK, True)
P2 = Tab("vscode-proj-3", "parser tests", IDLE, True)
PARSER = Tab("vscode-proj-4", "parser", IDLE, True)
WIKI = Tab("vscode-proj-5", "wiki sync", IDLE, True)
W2 = Tab("vscode-other-1", "release notes", IDLE, True)     # a second window

# (name, text, tabs, focus_tab, hint_tab, woke, main_speaking, scope,
#  -> target, tab, delivered text (None = unchanged), say, queued, scope asked)
ROWS = [
    # rule 1: explicit address wins
    ("tell VS Code", "Tell VS Code to run the tests", [A, B], None, A.id,
     False, False, CODE, TAB, A.id, "run the tests", "", False, False),
    ("in VS Code", "In VS Code, fix the import.", [A, B], None, B.id,
     False, False, VORI, TAB, B.id, "fix the import.", "", False, False),
    ("VS Code, vocative", "V.S. Code, what does this function do?", [A], None,
     None, False, False, VORI, TAB, A.id, "what does this function do?", "",
     False, False),
    ("code colon", "code: rename this variable", [A], A.id, A.id, False,
     False, VORI, TAB, A.id, "rename this variable", "", False, False),
    ("explicit beats unfocused", "hey, tell VS Code that the build is red",
     [A], None, A.id, False, False, VORI, TAB, A.id, "the build is red", "",
     False, False),
    ("a tab by title", "tell the parser chat to add a test", [A, B], None,
     B.id, False, False, VORI, TAB, A.id, "add a test", "", False, False),
    ("title by sound, v heard as w", "tell the viki sync chat to retry",
     [WIKI, B], None, B.id, False, False, VORI, TAB, WIKI.id, "retry", "",
     False, False),
    ("title matching two tabs refuses", "tell the parser chat to add a test",
     [A, P2], None, A.id, False, False, CODE, REFUSE, None, None, AMBIGUOUS,
     False, False),
    ("exact title beats a partial one", "in the parser chat, run it",
     [PARSER, P2], None, None, False, False, VORI, TAB, PARSER.id, "run it",
     "", False, False),
    ("a name no tab has refuses", "tell the weather chat to wait", [A],
     None, A.id, False, False, VORI, REFUSE, None, None,
     "No chat is called that.", False, False),
    ("ginu, … wins with VS Code focused", "what's on my board", [A], A.id,
     A.id, True, False, CODE, MAIN, None, None, "", False, False),
    ("ginu by sound, unstripped", "hey jino, what's next", [A], A.id, A.id,
     False, False, CODE, MAIN, None, "what's next", "", False, False),
    ("tell VS Code, no window", "tell VS Code to run the tests", [A_GONE],
     None, None, False, False, CODE, MAIN, None, "run the tests", NOT_OPEN,
     False, False),
    ("tell VS Code, can't tell which", "tell VS Code to run the tests",
     [A, B], None, None, False, False, CODE, REFUSE, None, None, WHICH_CHAT,
     False, False),
    # rule 2: not focused at onset
    ("not focused: main, no scope call", "fix this function", [A], None,
     A.id, False, False, CODE, MAIN, None, None, "", False, False),
    ("no VS Code focus ever reported", "fix this function", [A], None, None,
     False, False, CODE, MAIN, None, None, "", False, False),
    # rule 3: focused at onset, the scope call decides
    ("focused, code-scoped", "why does this test fail", [A, B], A.id, A.id,
     False, False, CODE, TAB, A.id, None, "", False, True),
    ("focused, vori-scoped", "what's on the board today", [A], A.id, A.id,
     False, False, VORI, MAIN, None, None, "", False, True),
    ("focused, unsure goes to main", "hmm okay", [A], A.id, A.id, False,
     False, None, MAIN, None, None, "", False, True),
    ("focused, the call failing goes to main", "explain the error", [A],
     A.id, A.id, False, False, RuntimeError("cli gone"), MAIN, None, None, "",
     False, True),
    # §4.2 edge cases
    ("both busy: queued, never interrupting", "and add a test for it",
     [A_BUSY], A.id, A.id, False, False, CODE, TAB, A.id, None, "", True,
     True),
    ("tab in front busy, another idle: the tab in front",
     "why is this slow", [A_BUSY, B], A.id, A.id, False, False, CODE, TAB,
     A.id, None, "", True, True),
    ("stop, VS Code focused, main quiet: interrupts the tab", "stop",
     [A_BUSY], A.id, A.id, False, False, CODE, INTERRUPT, A.id, None, "",
     False, False),
    ("wait, the same", "wait", [A_BUSY], A.id, A.id, False, False, CODE,
     INTERRUPT, A.id, None, "", False, False),
    ("stop while the main brain speaks: the voice first", "stop", [A_BUSY],
     A.id, A.id, False, True, CODE, MAIN, None, None, "", False, False),
    ("stop to an idle tab is the main brain's", "stop", [A], A.id, A.id,
     False, False, CODE, MAIN, None, None, "", False, False),
    ("code-scoped, worker parked with a window: delivered (resumes)",
     "rerun the failing test", [A_PARKED], A.id, A.id, False, False, CODE,
     TAB, A.id, None, "", False, True),
    ("code-scoped, no window: main says so", "rerun the failing test",
     [A_GONE], A.id, A.id, False, False, CODE, MAIN, None, None, NOT_OPEN,
     False, True),
    ("two windows: the focused one's tab in front", "what does this do",
     [A, W2], W2.id, W2.id, False, False, CODE, TAB, W2.id, None, "", False,
     True),
    ("a sentence about code is not an address", "the code is fine now",
     [A], None, A.id, False, False, CODE, MAIN, None, None, "", False, False),
]


def _row(row):
    (name, text, tabs, focus, hint, woke, speaking, answer,
     target, tab, delivered, say, queued, asked) = row
    scope = Scope(answer)
    r = Router(classify_fn=scope, now=Clock())
    got = r.route(text, tabs=tabs, focus_tab=focus, hint_tab=hint, woke=woke,
                  main_speaking=speaking)
    want_text = text if delivered is None else delivered
    assert got.target == target, (name, got)
    assert got.tab == tab, (name, got)
    if target in (MAIN, TAB):
        assert got.text == want_text, (name, got.text, want_text)
    assert got.say == say, (name, got.say)
    assert got.queued == queued, (name, got)
    assert bool(scope.asked) == asked, (name, "scope asked" if scope.asked
                                        else "scope not asked")


def test_every_row_of_the_table():
    for row in ROWS:
        _row(row)


def test_focus_at_onset_not_after():
    """Focus changes mid-utterance: the log at speech onset is the answer."""
    log = FocusLog()
    onset = 1_000_000.0
    log.record(True, A.id, (onset - 3) * 1000, received=onset + 5)
    log.record(False, A.id, (onset + 0.5) * 1000, received=onset + 5)
    assert log.focused_tab_at(onset) == A.id    # glanced away after: ignored
    r = Router(classify_fn=Scope(CODE), now=Clock())
    got = r.route("fix this", tabs=[A], focus_tab=log.focused_tab_at(onset))
    assert got.target == TAB and got.tab == A.id

    log2 = FocusLog()
    log2.record(True, A.id, (onset + 0.5) * 1000, received=onset + 5)
    assert log2.focused_tab_at(onset) is None   # focused only after onset
    got = Router(classify_fn=Scope(CODE), now=Clock()).route(
        "fix this", tabs=[A], focus_tab=log2.focused_tab_at(onset))
    assert got.target == MAIN and got.why == "not-focused"


def test_misroute_moves_the_last_one_within_the_hold():
    clk = Clock()
    r = Router(classify_fn=Scope(CODE), now=clk)
    first = r.route("why does this test fail", tabs=[A], focus_tab=A.id,
                    hint_tab=A.id)
    assert first.target == TAB
    r.delivered(first, focus_tab=A.id, hint_tab=A.id)
    clk.t += 30
    back = r.route("No, that was for ginu.", tabs=[A], focus_tab=A.id)
    assert back.target == MAIN and back.text == "why does this test fail"
    assert back.withdraw == ("tab", A.id)
    r.delivered(back)
    # and the other way, to the tab in front at the ORIGINAL onset
    clk.t += 10
    again = r.route("that was for VS Code", tabs=[A, B], focus_tab=None,
                    hint_tab=B.id)
    assert again.target == TAB and again.tab == A.id, again
    assert again.withdraw == ("main",)


def test_misroute_after_the_hold_is_just_speech():
    clk = Clock()
    scope = Scope(VORI)
    r = Router(classify_fn=scope, now=clk)
    first = r.route("fix it", tabs=[A], focus_tab=A.id)
    r.delivered(first, focus_tab=A.id)
    clk.t += CFG.IDE_MISROUTE_HOLD_S + 1
    late = r.route("no, that was for ginu", tabs=[A], focus_tab=None)
    assert late.target == MAIN and late.why == "not-focused" and not late.withdraw


def test_misroute_to_the_side_it_already_went_refuses():
    r = Router(classify_fn=Scope(VORI), now=Clock())
    first = r.route("what's the plan", tabs=[A], focus_tab=A.id)
    assert first.target == MAIN
    r.delivered(first)
    same = r.route("no, that was for ginu", tabs=[A], focus_tab=A.id)
    assert same.target == REFUSE and "already" in same.say


def test_refusals_are_not_remembered_for_a_misroute():
    r = Router(classify_fn=Scope(CODE), now=Clock())
    ref = r.route("tell the parser chat to go", tabs=[A, P2], focus_tab=None)
    r.delivered(ref)
    got = r.route("no, that was for ginu", tabs=[A, P2], focus_tab=None)
    assert got.target == MAIN and not got.withdraw


def test_the_parsers_refuse_lookalikes():
    assert parse_address("the code is fine") is None
    assert parse_address("code review went well") is None
    assert parse_address("I told VS Code to stop") is None
    assert parse_address("this chat is broken") is None or \
        parse_address("this chat is broken").strong is False
    assert misroute_side("that was for ginu to decide") is None
    assert misroute_side("for ginu") is None
    assert misroute_side("no, that was meant for VS Code") == CODE
    assert misroute_side("Oops, that's for ginu.") == VORI
    assert parse_scope("CODE") == CODE and parse_scope("vori.") == VORI
    assert parse_scope("UNSURE") is None and parse_scope("") is None
    assert parse_scope("I think it's code") is None


# -- part 2: the pool ---------------------------------------------------------

from test_ide_worker import FakeBridge, FakeTurn, _wait, env_ctx  # noqa: E402


def _busy_tab(pool, folder):
    """A tab whose first turn has not ended."""
    FakeBridge.next_turn = None
    ok, label = pool.spawn_ide("t", folder, "first")
    assert ok
    w = pool.get(label)
    assert _wait(lambda: w.rec.status == RUN)
    return w, FakeBridge.instances[-1]


def test_speech_to_a_busy_tab_waits_and_goes_when_the_turn_ends():
    with env_ctx() as (pool, folder, _mp, _ev):
        w, bridge = _busy_tab(pool, folder)
        interrupts = []
        bridge.interrupt = lambda: interrupts.append(1)
        sent_before = list(bridge.sent)
        ok, msg = pool.ide_voice(w.rec.label, "and add a test")
        assert ok and msg == "queued", msg
        assert bridge.sent == sent_before, "nothing reached the busy CLI"
        assert interrupts == [], "speech never interrupts a tab's turn"
        assert w.voice_pending == ["and add a test"]
        from vori.workers import _ide_view
        assert _ide_view(w.rec, w)["pending"] == ["and add a test"]
        bridge.turn = FakeTurn("done")
        assert _wait(lambda: any("and add a test" in s for s in bridge.sent)), \
            bridge.sent
        assert w.voice_pending == []
        spoken = [ln for ln in w.lines if ln["kind"] == "you"
                  and ln["text"] == "and add a test"]
        assert spoken and spoken[-1].get("via") == "voice", w.lines
        typed = [ln for ln in w.lines if ln["text"] == "first"]
        assert typed and "via" not in typed[0]


def test_speech_to_an_idle_tab_goes_now_marked_spoken():
    with env_ctx() as (pool, folder, _mp, _ev):
        FakeBridge.next_turn = FakeTurn("ok")
        ok, label = pool.spawn_ide("t", folder, "hi")
        w = pool.get(label)
        assert _wait(lambda: w.rec.status == IDLE and not w._watching)
        bridge = FakeBridge.instances[-1]
        ok, msg = pool.ide_voice(label, "run it again")
        assert ok and msg == "sent", msg
        assert any("run it again" in s for s in bridge.sent)
        assert w.lines[-1]["via"] == "voice"


def test_a_stopped_turn_lets_the_waiting_message_go():
    with env_ctx() as (pool, folder, _mp, _ev):
        w, bridge = _busy_tab(pool, folder)
        pool.ide_voice(w.rec.label, "then this")
        t = FakeTurn("")
        t.was_interrupted = True
        bridge.turn = t
        assert _wait(lambda: any("then this" in s for s in bridge.sent)), (
            "an interrupted turn leaves the tab waiting, not stuck mid-turn")


def test_withdraw_before_it_was_sent_drops_it():
    with env_ctx() as (pool, folder, _mp, _ev):
        w, bridge = _busy_tab(pool, folder)
        pool.ide_voice(w.rec.label, "oops")
        ok, what = pool.ide_withdraw(w.rec.label, "oops")
        assert ok and "before" in what and w.voice_pending == []
        bridge.turn = FakeTurn("done")
        assert _wait(lambda: w.rec.status == IDLE and not w._watching)
        assert not any("oops" in s for s in bridge.sent)


def test_withdraw_the_turn_in_flight_marks_and_stops_it():
    with env_ctx() as (pool, folder, _mp, _ev):
        FakeBridge.next_turn = FakeTurn("ok")
        ok, label = pool.spawn_ide("t", folder, "hi")
        w = pool.get(label)
        assert _wait(lambda: w.rec.status == IDLE and not w._watching)
        bridge = FakeBridge.instances[-1]
        interrupts = []
        bridge.interrupt = lambda: interrupts.append(1)
        pool.ide_voice(label, "what's on my calendar")
        assert w.rec.status == RUN
        ok, what = pool.ide_withdraw(label, "what's on my calendar")
        assert ok and what == "withdrawn and stopped", what
        assert interrupts == [1]
        assert w.lines[-1]["withdrawn"] is True
        # a typed line of the same words is never what gets withdrawn
        ok, _ = pool.ide_withdraw(label, "hi")
        assert not ok


def test_route_tabs_reports_open_tabs_with_their_window():
    with env_ctx() as (pool, folder, _mp, _ev):
        FakeBridge.next_turn = FakeTurn("ok")
        ok, label = pool.spawn_ide("t", folder, "parser fix please")
        w = pool.get(label)
        assert _wait(lambda: w.rec.status == IDLE)
        assert [(t.id, t.connected) for t in pool.ide_route_tabs(False)] == [
            (label, False)]
        pool.ide_rename(label, "parser fix")
        tabs = pool.ide_route_tabs(True)
        assert [(t.id, t.connected) for t in tabs] == [(label, True)]
        assert tabs[0].title == "parser fix"
        pool.ide_close(label)
        assert pool.ide_route_tabs(True) == []


# -- part 3: the session ------------------------------------------------------

CFG.STATE_STORE = True
CFG.ADDRESSING = False

from test_ide_wire import rig  # noqa: E402


class FakeMouth:
    def __init__(self):
        self.said, self.stopped = [], 0
        self.is_speaking = False
        self.has_salvage = False

    def say(self, text, *a, **k):
        self.said.append(text)

    def stop(self, *a, **k):
        self.stopped += 1

    def drop_salvage(self):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: None


@contextlib.contextmanager
def session_rig(answer=CODE):
    with rig() as r:
        sess = r.sess
        sess.mouth = FakeMouth()
        sess._ide_router = Router(classify_fn=Scope(answer))
        sess._ide_windows = lambda: 1       # one VS Code client attached
        notices, main_turns, transcript = [], [], []
        r.mp.setattr(sess.ui, "event",
                     lambda kind, text, *a, **k: notices.append(text))
        r.mp.setattr(sess.ui, "speaker",
                     lambda who, text, *a, **k: transcript.append(text))
        r.mp.setattr(sess, "_send_turn",
                     lambda text, *a, **k: main_turns.append(text))
        r.notices, r.main_turns, r.transcript = notices, main_turns, transcript
        yield r


def _focus(sess, tab, onset_mono, focused=True):
    from vori.ide_focus import onset_wall
    sess._ide_focus.record(focused, tab, (onset_wall(onset_mono) - 1) * 1000)


def test_a_routed_utterance_reaches_the_tab_and_nothing_reaches_main():
    with session_rig(CODE) as r:
        tab = r.ids()[0]
        onset = clock.now()
        _focus(r.sess, tab, onset)
        handled, _ = r.sess._route_voice("why does this test fail",
                                         onset=onset, woke=False,
                                         main_speaking=False)
        assert handled
        w = r.pool.get(tab)
        assert _wait(lambda: any(ln.get("via") == "voice" for ln in w.lines))
        assert "→ sent to VS Code" in r.notices
        assert r.main_turns == [] and r.transcript == []
        assert r.calls == []        # no keystroke, no typed line


def test_unfocused_speech_stays_with_main_and_costs_no_scope_call():
    with session_rig(CODE) as r:
        r.ids()
        scope = r.sess._ide_router._classify
        handled, text = r.sess._route_voice("what's next", onset=clock.now(),
                                            woke=False, main_speaking=False)
        assert not handled and text == "what's next"
        assert scope.asked == []


def test_no_open_chat_costs_nothing():
    with session_rig(CODE) as r:
        handled, text = r.sess._route_voice("tell VS Code to run it",
                                            onset=clock.now(), woke=False,
                                            main_speaking=False)
        assert not handled and text == "tell VS Code to run it"


def test_an_ambiguous_title_is_refused_aloud():
    with session_rig(CODE) as r:
        r.ids()
        ok, _, _ = r.pool.ide_new_tab(r.folder)
        for t, title in zip(r.pool.ide_tabs(r.folder), ("parser fix",
                                                         "parser tests")):
            t.title = title
            r.pool.store.save(t)
        handled, _ = r.sess._route_voice("tell the parser chat to stop",
                                         onset=clock.now(), woke=False,
                                         main_speaking=False)
        assert handled and r.sess.mouth.said == [AMBIGUOUS]
        assert r.main_turns == []


def test_speech_with_vs_code_focused_leaves_the_main_turn_running():
    """Route first, act on the target only: capture does not end the main
    brain's turn while VS Code has focus; a turn for main ends it then."""
    with session_rig(CODE) as r:
        tab = r.ids()[0]
        sess = r.sess
        preempts, queued = [], []
        r.mp.setattr(sess, "_preempt_turn",
                     lambda *a, **k: preempts.append(1) or True)
        r.mp.setattr(sess._utt_q, "put", lambda item: queued.append(item))
        r.mp.setattr(sess, "_mic_dictating", lambda: True)
        sess._turn_active.set()
        sess._on_speech_start()
        _focus(sess, tab, sess._speech_onset)
        sess._on_utterance(np.zeros(1600, dtype=np.float32))
        assert preempts == [], "VS Code focused: the main turn is left alone"
        assert queued and queued[-1][-1] is True        # deferred
        # and unfocused, today's barge-in rules
        sess._ide_focus = FocusLog()
        sess._on_speech_start()
        sess._on_utterance(np.zeros(1600, dtype=np.float32))
        assert preempts == [1] and queued[-1][-1] is False
        sess._turn_active.clear()


def test_typing_in_vs_code_never_preempts_the_main_brain():
    with session_rig(CODE) as r:
        tab = r.ids()[0]
        sess = r.sess
        preempts = []
        r.mp.setattr(sess, "_preempt_turn",
                     lambda *a, **k: preempts.append(1) or True)
        sess._turn_active.set()
        sess.mouth.is_speaking = True
        ack = r.act("ide_say", tab_id=tab, text="fix the parser")
        assert ack["ok"], ack
        assert preempts == [] and sess.mouth.stopped == 0
        assert r.calls == [] and r.main_turns == []
        sess._turn_active.clear()


if __name__ == "__main__":
    import inspect
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:      # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {e!r}")
    sys.exit(1 if fails else 0)
