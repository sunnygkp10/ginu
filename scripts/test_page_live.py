"""Page position on the Mac (htmlpad §4.4, §7.2, §8.1, task 2.5).

The session tracks the page on screen and its `at`, advancing as each
sentence ends, and publishes `scratchpad.page`. A cut sentence counts only
the marks the listener has heard: `played - remote_lag`.

Two halves: `LivePage` on its own, then a real `VoiceSession` driving a
real `Mouth` (fixture TTS: half a second a sentence, one word per 0.1 s)
through `_emit`, with the play loop's two events — `_announce` and
`_finish(played)` — called by hand so each sentence ends at a known
`played`.

    python scripts/test_page_live.py      (also collects under pytest)
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

_tmp = tempfile.mkdtemp(prefix="vori-page-live-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

from vori import ui  # noqa: E402
from vori.cuemarks import run  # noqa: E402
from vori.inference.backends.fixture import FixureTextToSpeech  # noqa: E402
from vori.mouth import Mouth  # noqa: E402
from vori.pages import live as page_live  # noqa: E402
from vori.pages import store as page_store  # noqa: E402

MAN = {
    "id": "p-review01", "version": 1, "title": "Review: token refresh", "steps": 3,
    "anchors": [{"id": "intro", "label": "Intro", "step": 1},
                {"id": "risk", "label": "The risk", "step": 2},
                {"id": "retry", "label": "Unbounded retry", "step": 2},
                {"id": "fix", "label": "The fix", "step": 3}],
}


# --- LivePage alone -------------------------------------------------------------

def live() -> tuple[page_live.LivePage, list]:
    seen: list = []
    lp = page_live.LivePage(seen.append)
    lp.show(dict(MAN))
    return lp, seen


def test_shown_page_starts_not_started():
    lp, seen = live()
    assert seen == [{"id": "p-review01", "version": 1, "title": "Review: token refresh",
                     "at": None, "step": 0, "steps": 3, "status": "idle",
                     "pointed": None}]
    lp.show(dict(MAN))                       # same page again: nothing
    assert len(seen) == 1
    lp.show(None)
    assert seen[-1] is None and lp.id is None


def test_full_sentences_reach_every_mark():
    lp, _ = live()
    lp.on_item_end([(0.0, "intro")], 0.5, cut=False)
    lp.on_item_end([(0.1, "risk"), (0.3, "retry")], 0.5, cut=False)
    s = lp.snapshot()
    assert (s["at"], s["step"], s["status"]) == ("retry", 2, "live")
    lp.on_item_end([(0.5, "fix")], 0.5, cut=False)        # trailing mark
    s = lp.snapshot()
    assert (s["at"], s["step"], s["status"]) == ("fix", 3, "done")


def test_cut_counts_only_what_was_heard():
    lp, _ = live()
    lp.on_item_end([(0.0, "intro")], 0.5, cut=False)
    lp.on_item_end([(0.1, "risk"), (0.3, "retry")], 0.45, cut=True)
    assert (lp.snapshot()["at"], lp.snapshot()["status"]) == ("retry", "frozen")
    lp2, _ = live()
    lp2.on_item_end([(0.0, "intro")], 0.5, cut=False)
    lp2.on_item_end([(0.1, "risk"), (0.3, "retry")], 0.45, cut=True, remote_lag=0.3)
    assert (lp2.snapshot()["at"], lp2.snapshot()["status"]) == ("risk", "frozen")


def test_cut_before_any_mark_of_the_sentence_keeps_the_earlier_one():
    lp, _ = live()
    lp.on_item_end([(0.0, "intro")], 0.5, cut=False)
    lp.on_item_end(None, 0.2, cut=True)
    assert (lp.snapshot()["at"], lp.snapshot()["status"]) == ("intro", "frozen")


def test_cut_on_a_page_never_started_stays_not_started():
    lp, _ = live()
    lp.on_item_end(None, 0.2, cut=True)
    assert lp.snapshot()["status"] == "idle"


def test_a_marked_sentence_thaws_a_frozen_page():
    lp, _ = live()
    lp.on_item_end([(0.0, "intro")], 0.1, cut=True)
    assert lp.snapshot()["status"] == "frozen"
    lp.on_item_start([(0.0, "risk")])
    assert lp.snapshot()["status"] == "live"


def test_text_mode_reaches_marks_at_once():
    lp, _ = live()
    lp.reach_now([(3, "risk"), (9, "retry")])
    assert (lp.snapshot()["at"], lp.snapshot()["status"]) == ("retry", "live")


def test_unknown_ids_are_split_out_and_none_without_a_page():
    lp, _ = live()
    assert lp.known([(0, "intro"), (4, "nope"), (5, "risk")]) == (
        [(0, "intro"), (5, "risk")], ["nope"])
    empty = page_live.LivePage()
    assert empty.known([(0, "intro")]) == ([], [])
    note = page_live.unknown_note(["nope"], lp.anchors())
    assert "nope" in note and "intro, risk, retry, fix" in note


def test_publishes_only_on_change():
    lp, seen = live()
    lp.on_item_end([(0.0, "intro")], 0.5, cut=False)
    n = len(seen)
    lp.on_item_end([(0.0, "intro")], 0.5, cut=False)
    assert len(seen) == n


# --- through a real session and a real mouth ----------------------------------------

class Sink:
    chunked_duck = False

    def play(self, audio) -> None:
        pass

    def flush(self) -> None:
        pass


class Pool:
    def __init__(self) -> None:
        self.states: list = []

    def publish_page_position(self, state) -> None:
        self.states.append(state)

    def __getattr__(self, name):                 # anything else the session asks
        return lambda *a, **k: None


class Remote:
    """A remote session with a phone attached: the peer's state sender
    holds the phone's last reported playout lag (2.6)."""

    def __init__(self, lag: float) -> None:
        self.peer = type("Peer", (), {})()
        self.peer.remote_sender = type("Sender", (), {"playout_lag_s": lag})()

    def __getattr__(self, name):
        return lambda *a, **k: None


REPLY = (f"{run('intro')}Start with the token path. "
         f"Then {run('risk')}the risk {run('retry')}is bad. "
         f"Finally {run('fix')}the fix.")


def session():
    from vori.session import VoiceSession
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.VOICE, announce=False, door="test")
    sess._log = lambda *a, **k: None
    sess._log_turn = lambda *a, **k: None
    sess._landing = False
    m = Mouth(sink=Sink())
    m._tts = FixureTextToSpeech()
    m.on_item_start = sess._item_start_to_ui          # as __init__ installs it
    m.on_item_end = lambda text, played, *_: sess.ui.finish_spoken(played)
    sess.mouth = m
    sess._wire_player()
    sess._wire_page_cues()
    sess._pool = Pool()
    sess._page_shown_obj = lambda: {"type": "page", "page": MAN["id"], "version": 1,
                                    "title": MAN["title"]}
    return sess, m


def synthesise(m: Mouth, n: int) -> list:
    """Run the real synth loop until `n` sentences are on the play queue."""
    t = threading.Thread(target=m._synth_loop, daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while m._audio_q.qsize() < n and time.monotonic() < deadline:
        time.sleep(0.01)
    m._closed = True
    m._text_q.put(None)
    t.join(timeout=3)
    return [m._audio_q.get_nowait() for _ in range(n)]


def walk(lag: float | None) -> tuple[dict, list, object]:
    real = page_store.manifest
    page_store.manifest = lambda pid: dict(MAN)
    try:
        sess, m = session()
        if lag is not None:
            sess._remote = Remote(lag)
        sess._emit(REPLY)
        first, second, _third = synthesise(m, 3)
        m._announce(first)
        m._finish(len(first) / 24000)               # played to its end
        m._announce(second)
        sess.karaoke_marks = list(sess.ui._speaking_marks)
        m._finish(0.45)                              # cut at a known point
        return sess._page_live.snapshot(), sess._pool.states, sess
    finally:
        page_store.manifest = real


def test_session_cut_during_the_second_sentence_gives_the_mark_heard():
    snap, states, sess = walk(lag=None)
    assert (snap["at"], snap["step"], snap["status"]) == ("retry", 2, "frozen"), snap
    assert states[0]["status"] == "idle" and states[-1] == snap
    assert [(s["at"], s["status"]) for s in states] == [
        (None, "idle"), (None, "live"), ("intro", "live"), ("retry", "frozen")]
    # the live line carried the second sentence's marks to the wire (2.4)
    assert [(round(t, 6), a) for t, a in sess.karaoke_marks] == [(0.1, "risk"), (0.3, "retry")]


def test_session_with_remote_lag_gives_the_earlier_mark():
    snap, _, _ = walk(lag=0.3)
    assert (snap["at"], snap["status"]) == ("risk", "frozen"), snap


def test_the_phones_reported_lag_is_kept_by_its_sender_and_clamped():
    from vori.remote.sender import PeerSender
    snd = PeerSender.__new__(PeerSender)
    assert snd.playout_lag_s == 0.0                    # before any report
    snd.note_playout_lag(0.083)
    assert snd.playout_lag_s == 0.083
    snd.note_playout_lag(-1.0)
    assert snd.playout_lag_s == 0.0
    snd.note_playout_lag(9.0)
    assert snd.playout_lag_s == 2.0
    snd.note_playout_lag(float("nan"))
    assert snd.playout_lag_s == 2.0
    from vori.session import VoiceSession
    s = VoiceSession.__new__(VoiceSession)
    s._remote = None
    assert s._page_remote_lag() == 0.0                 # the desk
    s._remote = Remote(0.25)
    assert s._page_remote_lag() == 0.25


def test_session_drops_unknown_ids_and_notes_them_for_the_next_turn():
    real = page_store.manifest
    page_store.manifest = lambda pid: dict(MAN)
    rows = []
    from vori import session as session_mod
    real_rec = session_mod.audio_events.record
    session_mod.audio_events.record = lambda ev, **f: rows.append((ev, f)) or True
    try:
        sess, m = session()
        sess._emit(f"Look at {run('nope')}this and {run('risk')}that.")
        (item,) = [m._text_q.get_nowait()]
        assert item == "Look at this and that." and item.marks == [(17, "risk")]
        assert rows == [("page_cue_unknown", {"page": MAN["id"], "ids": ["nope"]})]
        assert "nope" in sess._page_note and "intro" in sess._page_note
    finally:
        page_store.manifest = real
        session_mod.audio_events.record = real_rec


def test_session_without_a_page_on_screen_sends_no_marks():
    sess, m = session()
    sess._page_shown_obj = lambda: {}
    sess._emit(f"Look at {run('risk')}that.")
    item = m._text_q.get_nowait()
    assert item == "Look at that." and type(item) is str
    assert sess._page_note == ""


# --- the page: field of the turn marker (2.11) ---------------------------------

def test_marker_forms():
    from vori.prompts import mode_marker
    base = {"id": "p-1", "version": 1, "title": "Review: token refresh", "steps": 5}
    forms = [
        (None, ""),
        ({**base, "at": None, "step": 0, "status": "idle"},
         '"Review: token refresh" · 5 steps, not started'),
        ({**base, "at": "risks", "step": 2, "status": "live"},
         '"Review: token refresh" · step 2 of 5 (risks)'),
        ({**base, "at": "risks", "step": 2, "status": "frozen"},
         '"Review: token refresh" · step 2 of 5 (risks), interrupted'),
        ({**base, "at": "verdict", "step": 5, "status": "done"},
         '"Review: token refresh" · finished'),
    ]
    for state, want in forms:
        assert page_live.describe(state) == want, (state, page_live.describe(state))
        marker = mode_marker("voice", page=page_live.describe(state))
        if want:
            assert f"page: {want}" in marker, marker
        else:
            assert "page:" not in marker, marker
    one = {**base, "steps": 1, "at": None, "step": 0, "status": "idle"}
    assert page_live.describe(one).endswith("1 step, not started")


def test_barge_mid_walkthrough_marks_the_page_interrupted_beside_the_old_note():
    from vori.prompts import interruption_note
    real = page_store.manifest
    page_store.manifest = lambda pid: dict(MAN)
    try:
        sess, m = session()
        assert sess._page_marker() == '"Review: token refresh" · 3 steps, not started'
        sess._emit(REPLY)
        first, second, _third = synthesise(m, 3)
        m._announce(first)
        m._finish(len(first) / 24000)
        m._announce(second)
        assert sess._page_marker() == '"Review: token refresh" · step 1 of 3 (intro)'
        m._finish(0.45)                     # the cut sentence's end, as stop() fires it
        sess._turn_active.set()
        try:
            sess._on_barge_in()
        finally:
            sess._turn_active.clear()
        assert sess._page_marker() == \
            '"Review: token refresh" · step 2 of 3 (retry), interrupted'
        note = sess._pending_interruption or ""
        assert "All I heard was" in note, note
        # the cut-off note is the one a live reply always got: the page adds
        # its place to the marker and nothing to the note
        heard = note.split("All I heard was")[1]
        assert "intro" not in note and "retry" not in note and "\ue000" not in note, note
        assert "Start with the token path." in heard, note
    finally:
        page_store.manifest = real


# --- pointing back (2.12) ---------------------------------------------------------

def test_point_takes_only_manifest_ids_and_four_a_second():
    lp, _ = live()
    assert not lp.point("not-in-manifest", "tap", now=0.0)
    assert not lp.point("risk", "hover", now=0.0)
    assert lp.pointing() is None
    assert lp.point("retry", "tap", now=0.0)
    assert lp.pointing() == ("retry", "Unbounded retry")
    for k in range(3):
        assert lp.point("risk", "select", now=0.1 + k * 0.1)
    assert not lp.point("fix", "tap", now=0.5)          # a fifth inside the second
    assert lp.pointing() == ("risk", "The risk")
    assert lp.point("fix", "tap", now=1.05)             # the window moved on
    assert lp.pointing(consume=True) == ("fix", "The fix")
    assert lp.pointing() is None


def test_pointing_in_the_marker_with_the_manifest_label():
    state = {"id": "p-1", "version": 1, "title": "Review", "steps": 3,
             "at": "risk", "step": 2, "status": "live"}
    assert page_live.describe(state, ("retry", 'Unbounded "retry"')) == (
        '"Review" · step 2 of 3 (risk)'
        ' · pointing: page › retry "Unbounded \'retry\'"')
    assert page_live.describe(state, None) == '"Review" · step 2 of 3 (risk)'


def test_pointed_is_published_until_a_turn_uses_it():
    # the page keeps its outline exactly while the Mac holds the pointing
    lp, seen = live()
    assert lp.point("retry", "tap", now=0.0)
    assert seen[-1]["pointed"] == "retry"
    lp.pointing()                                       # read, not used up
    assert seen[-1]["pointed"] == "retry"
    assert lp.pointing(consume=True) == ("retry", "Unbounded retry")
    assert seen[-1]["pointed"] is None
    n = len(seen)
    lp.pointing(consume=True)                           # nothing held: no publish
    assert len(seen) == n


def test_only_his_turn_uses_up_the_pointing():
    # a turn that is not the user's (a task's news) shows the pointing and leaves
    # it for them; _send_turn is too deep to drive here, so the call is pinned
    import inspect
    from vori.session import VoiceSession
    src = inspect.getsource(VoiceSession._send_turn)
    assert "page=self._page_marker(consume=from_user)" in src


def test_session_point_act_checks_the_page_and_the_manifest_and_rides_one_turn():
    real = page_store.manifest
    page_store.manifest = lambda pid: dict(MAN)
    try:
        sess, _m = session()
        acts = {}

        class Server:
            def register_act(self, name, fn):
                acts[name] = fn

            def __getattr__(self, name):
                return lambda *a, **k: None
        import inspect
        src = inspect.getsource(type(sess))
        assert 'register_act("page.point", page_point)' in src
        # drive the registered closures through the method that registers them
        reg = [n for n, f in inspect.getmembers(type(sess), inspect.isfunction)
               if 'register_act("page.point"' in inspect.getsource(f)]
        assert reg, "no method registers page.point"
        try:
            getattr(sess, reg[0])(Server())
        except Exception:
            pass                                       # other acts' wiring may need more
        point = acts["page.point"]
        assert "page.view" not in acts       # a hand scroll rides `browser:`
        from vori.storage import audio_events
        logged = []
        real_record = audio_events.record
        audio_events.record = lambda ev, **f: logged.append((ev, f)) or True
        try:
            assert point({"page": "p-other", "id": "retry", "how": "tap"}) == (False, "not the page on screen")
            assert point({"page": MAN["id"], "id": "nope", "how": "tap"}) == (False, "dropped")
            assert point({"page": MAN["id"], "id": "retry", "how": "tap"}) == (True, "noted")
        finally:
            audio_events.record = real_record
        # every outcome leaves a row: refused and accepted alike
        assert [(e, f["ok"], f["why"]) for e, f in logged] == [
            ("page_point", False, "not the page on screen"),
            ("page_point", False, "dropped"),
            ("page_point", True, "noted"),
        ], logged
        assert logged[2][1]["id"] == "retry" and logged[2][1]["how"] == "tap"
        first = sess._page_marker(consume=True)
        assert 'pointing: page › retry "Unbounded retry"' in first, first
        second = sess._page_marker(consume=True)
        assert "pointing:" not in second, second
    finally:
        page_store.manifest = real


def main() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception:
                import traceback
                traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
