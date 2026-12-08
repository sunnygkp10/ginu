"""Turn-taking seams for the recorded explainer (design 14.6, phase 3D).

    python scripts/test_barge_recording.py      (also collects under pytest)

A real `VoiceSession(no_ears=True)` with a fake mouth that models the parts of
`vori/mouth.py` the barge and resume path touch: `stop(salvage=…)` keeps the
cut sentence WHOLE and the queue as bare buffers (as `mouth.py` does), the
cut sentence reports `on_item_end(text, played)` either inside `stop()` (the
speaker-mode legs) or just after it returns (the plain leg), and `resume()`
re-queues the salvage. The player and the session's barge, resume and
outbound code are the real ones.

3D.1  what gets put back: a recording is resumed by the player at the cut
      point; the mouth's salvage is dropped, and a live reply is untouched.
3D.2  carry on after the answer: the REAL `_outbound_loop`, on a thread,
      resumes an interrupted recording at the first gap after the reply,
      ahead of banked lines and never under a standing question.
3D.3  the cut-off note: a barge on a recording carries the recording's note,
      quoting nothing; a barge on a live reply carries the old note.
3D.4  the turn marker's page: field comes from the player while one is in
      hand, and from a recording on screen otherwise.
3D.5  Ginu's `pause` during the turn keeps it paused after the reply; Ginu's
      `play` during a turn waits for the gap after the reply.
D9    the false-alarm resume timer itself (no outbound loop running) puts a
      recording back at the exact point. Its own commit, so it reverts alone.
"""
import os, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

_tmp = tempfile.mkdtemp(prefix="vori-barge-recording-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

import numpy as np  # noqa: E402

from vori import pause, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from test_page_player import make, LEN, RATE  # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
for k, v in (("INCOGNITO", True), ("UI_COMPONENTS", False), ("SILENCE_NUDGE", False),
             ("ABSENCE", False), ("ACK_TONE", False), ("SAVE_AUDIO", False),
             ("DIAGNOSTICS", False), ("BARGE_RESUME", True),
             ("BARGE_RESUME_MS", 40), ("BARGE_RESUME_MAX_MS", 4000),
             ("BARGE_LOG", False)):
    setattr(CFG, k, v)

CUT = 1.2       # seconds into the sentence when the cut lands


class BargeMouth:
    """The mouth's barge-relevant contract, modelled on `vori/mouth.py`."""
    cut_overrun_s = 0.0
    first_audio_at = None
    cut_remaining = 0.0
    muted = False
    playback_position = 0.0

    def __init__(self, leg="sync"):
        self.leg = leg              # "sync": end fires inside stop(); "async": after
        self.calls = []             # say_rendered: (text, audio, cues, marks)
        self.said = []              # say(): live text
        self.queue = []             # [(text, length)] queued, not started
        self.playing = None         # (text, length) audible now
        self._salvage = None
        self.salvage_seen = []      # has_salvage, sampled after every stop
        self.resumes = 0
        self.lead_ins = []
        self.stops = 0
        self._late = None
        self.on_item_start = lambda *a: None
        self.on_item_end = lambda *a: None

    # -- queueing ---------------------------------------------------------
    def say_rendered(self, text, audio, cues, marks=None):
        self.calls.append((text, audio, cues, marks))
        self.queue.append((text, audio.size / RATE))

    def say(self, text):
        self.said.append(text)
        self.queue.append((text, 2.0))

    def say_now(self, text):
        self.lead_ins.append(text)

    def cached(self, _text):
        return True

    def stop_bed(self):
        pass

    # -- playing (driven by the test) -------------------------------------
    def start_next(self):
        self.playing = self.queue.pop(0)
        self.on_item_start(self.playing[0], [])
        return self.playing[0]

    def finish(self):
        text, length = self.playing
        self.playing = None
        self.on_item_end(text, length)

    @property
    def is_speaking(self):
        return bool(self.playing or self.queue)

    # -- stop / salvage, as mouth.py -------------------------------------
    def stop(self, salvage=False):
        self.stops += 1
        cut, left = self.playing, list(self.queue)
        self.playing, self.queue = None, []
        if cut is not None:
            if self.leg == "sync":
                self.on_item_end(cut[0], CUT)
            else:
                self._late = (cut[0], CUT)
        # Set last, as mouth.stop() does after the play loop acknowledged.
        whole = ([cut] if cut else []) + left
        self._salvage = whole if (salvage and whole) else None

    def fire_late_end(self):
        """The plain leg: `_finish(played)` lands after stop() returned."""
        if self._late:
            text, played = self._late
            self._late = None
            self.on_item_end(text, played)

    def resume(self):
        saved, self._salvage = self._salvage, None
        if not saved:
            return False
        self.resumes += 1
        self.queue = list(saved)
        return True

    def drop_salvage(self):
        self._salvage = None

    @property
    def has_salvage(self):
        return self._salvage is not None


def build(leg="sync"):
    pause.clear()
    pause.clear_reports_paused()
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.VOICE, announce=False, door="test")
    sess._log = lambda *a, **k: None
    sess._log_turn = lambda *a, **k: None
    m = BargeMouth(leg)
    sess.mouth = m
    sess._landing = False
    sess._wire_player()
    tl, pcm = make()
    sess._player.load(pcm, tl, id="pg", version=1, title="Review: token refresh")
    ok, why = sess._player.play()
    assert ok, why
    return sess, m, tl


def wait_for(cond, s=3.0, m=None):
    """Poll ``cond``; with ``m``, also sample the mouth's salvage each step."""
    end = time.monotonic() + s
    while time.monotonic() < end:
        if m is not None:
            m.salvage_seen.append(m.has_salvage)
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def fed_after(m, n):
    return m.calls[n:]


class Ears:
    """`quiet_for` is all the gap test reads."""
    rhythm = None

    def __init__(self, quiet_for=0.0):
        self.quiet_for = quiet_for


def with_loop(sess):
    """Run the session's own outbound loop; returns a stopper."""
    sess._tours = None
    for name in ("_maybe_poke_attention_queue", "_maybe_nudge_owned_work",
                 "_maybe_ask_profile"):
        setattr(sess, name, lambda *a, **k: None)
    th = threading.Thread(target=sess._outbound_loop, daemon=True)
    th.start()

    def stop():
        sess._shutdown.set()
        th.join(2)
    return stop


def barge_then_turn(sess, m):
    """The user talks over sentence 1 and it is a real turn: the turn starts
    before the resume timer can fire, as `_send_turn` would."""
    m.start_next()
    m.finish()
    m.start_next()
    sess._turn_active.set()
    sess._on_barge_in()
    assert sess._player.state == "interrupted"


def reply(sess, m, lines):
    """Ginu's live answer, sentence by sentence; the turn ends after it."""
    for line in lines:
        m.say(line)
    for _ in lines:
        m.start_next()
        time.sleep(0.5)            # the loop ticks every 0.4 s
        m.finish()
    sess._turn_active.clear()


# == 3D.1 ===================================================================

def false_alarm(leg, *, between=False, loop=True):
    """The user makes one noise over the recording and nothing follows. ``loop``
    runs the outbound loop with a settled room (the ordinary gap); without
    it only the barge resume timer can put anything back."""
    sess, m, tl = build(leg)
    m.start_next()                          # sentence 0 plays to its end,
    m.finish()
    if not between:
        m.start_next()                      # and sentence 1 is the one cut
    stop = None
    if loop:
        sess.ears = Ears(3.0)
        stop = with_loop(sess)
    try:
        n = len(m.calls)
        sess._on_barge_in()
        m.salvage_seen.append(m.has_salvage)
        m.fire_late_end()                   # the plain leg's late report
        p = sess._player
        if leg == "sync" and not between:
            assert p.state == "interrupted", p.state
            assert abs(p.t - (LEN + CUT)) < 1e-6, p.t
        assert wait_for(lambda: p.state == "playing" and len(m.calls) > n, m=m), \
            f"the recording was never put back ({p.state})"
        text, audio = fed_after(m, n)[0][:2]
        assert text == tl["sentences"][1]["text"], text
        want = LEN if between else LEN - CUT
        assert abs(audio.size / RATE - want) < 1e-6, \
            f"re-fed {audio.size / RATE:.3f}s, wanted {want:.3f}s (the cut point, not the start)"
        assert not any(m.salvage_seen), f"mouth salvage held: {m.salvage_seen}"
        assert m.resumes == 0, "the mouth's own salvage was replayed"
        assert m.lead_ins == [], "a recording gets no spoken lead-in"
    finally:
        if stop:
            stop()


def test_false_alarm_carries_on_at_the_gap_sync_leg():
    false_alarm("sync")


def test_false_alarm_carries_on_at_the_gap_plain_leg():
    """The plain leg: `stop()` returns before `_finish` fires, so the player
    still says `playing` when `_on_barge_in` reads it after the stop."""
    false_alarm("async")


def test_false_alarm_between_sentences_carries_on_at_the_boundary():
    """Cut in the gap between two recorded sentences: nothing was in flight,
    so no end report comes. It still carries on, from the next sentence."""
    false_alarm("sync", between=True)


def test_barge_on_live_reply_is_unchanged():
    """No recording playing: salvage kept, the mouth resumes it, lead-in rule
    as before. The player is untouched."""
    sess, m, tl = build("sync")
    sess._player.pause("paused by request")
    m.queue.clear()
    m.say("A live sentence.")
    m.say("Another one.")
    m.start_next()
    sess._on_barge_in()
    assert m.has_salvage, "a live reply's salvage must be kept"
    assert wait_for(lambda: m.resumes == 1), "the live reply was not put back"
    assert sess._player.state == "paused"
    assert [t for t, _ in m.queue][:1] == ["A live sentence."], m.queue


def test_turn_active_leaves_recording_interrupted():
    """A real turn started before the timer: the mouth salvage is dropped as
    today and the recording stays `interrupted` (3D.2 carries it on)."""
    sess, m, tl = build("sync")
    m.start_next()
    n = len(m.calls)
    sess._turn_active.set()
    try:
        sess._on_barge_in()
        time.sleep(0.3)
        assert sess._player.state == "interrupted", sess._player.state
        assert len(m.calls) == n, "fed while a turn was active"
    finally:
        sess._turn_active.clear()


# == 3D.2 ===================================================================

def test_carries_on_after_the_answer_and_the_settle():
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        reply(sess, m, ["Good question.", "It retries three times.", "Then it gives up."])
        assert len(m.calls) == n, "re-fed while the reply was still being spoken"
        sess.ears.quiet_for = 1.0          # quiet, but not settled (2.5 s)
        time.sleep(1.0)
        assert len(m.calls) == n and sess._player.state == "interrupted", \
            "re-fed before the room settled"
        sess.ears.quiet_for = 3.0
        assert wait_for(lambda: len(m.calls) > n, 2.0), \
            f"never carried on ({sess._player.state})"
        text, audio = m.calls[n][:2]
        assert text == tl["sentences"][1]["text"]
        assert abs(audio.size / RATE - (LEN - CUT)) < 1e-6, "not from the cut point"
        assert sess._player.state == "playing"
    finally:
        stop()


def test_a_question_holds_it_until_answered():
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        reply(sess, m, ["Do you want the short version?"])
        sess._arm_await(True)              # the reply ended in "?"
        sess.ears.quiet_for = 3.0
        time.sleep(1.5)
        assert len(m.calls) == n and sess._player.state == "interrupted", \
            "carried on under a standing question"
        # The user's next turn answers it and Ginu answers them.
        sess._turn_active.set()
        sess._arm_await(False)
        sess.ears.quiet_for = 0.0
        reply(sess, m, ["Short it is."])
        sess.ears.quiet_for = 3.0
        assert wait_for(lambda: len(m.calls) > n, 2.0), "never carried on"
        assert abs(m.calls[n][1].size / RATE - (LEN - CUT)) < 1e-6
    finally:
        stop()


def test_second_barge_before_the_gap_feeds_once():
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        m.say("Here is the answer.")
        m.say("And more.")
        m.start_next()
        sess._on_barge_in()                # the user talks over the ANSWER
        assert sess._player.state == "interrupted"
        assert len(m.calls) == n, "a barge on the answer fed the recording"
        sess._turn_active.clear()          # that answer's turn is over
        sess.ears.quiet_for = 3.0
        # The answer's own salvage goes back first (the live reply rule).
        assert wait_for(lambda: m.resumes == 1, 2.0), "live answer not put back"
        assert len(m.calls) == n, "the recording was fed instead of the answer"
        while m.queue:
            m.start_next()
            m.finish()
        assert wait_for(lambda: len(m.calls) > n, 2.0), "never carried on"
        time.sleep(1.0)
        firsts = [c for c in m.calls[n:] if c[0] == tl["sentences"][1]["text"]]
        assert len(firsts) == 1, f"the cut sentence was fed {len(firsts)} times"
    finally:
        stop()


def test_banked_report_waits_for_the_recording():
    from vori import outbound, policy
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    delivered = []
    sess._deliver_outbound = lambda item: delivered.append(item.text)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        reply(sess, m, ["Answered."])
        sess._outbound.push("The build finished.", source=outbound.REPORT,
                            priority=policy.URGENT, ttl=0.0)
        sess.ears.quiet_for = 3.0
        assert wait_for(lambda: len(m.calls) > n, 2.0), "recording did not carry on"
        time.sleep(1.0)
        assert delivered == [], f"banked line spoken in the gap: {delivered}"
        sess._player.pause("paused by request")
        assert wait_for(lambda: delivered, 2.0), "banked line never spoken after the pause"
    finally:
        stop()


def test_spoken_stop_override_pauses_it():
    """"Ginu, stop" cuts the mouth with no turn: the recording is paused by
    name, so the gap does not bring it back."""
    sess, m, tl = build("sync")
    sess.ears = Ears(3.0)
    stop = with_loop(sess)
    try:
        m.start_next()
        n = len(m.calls)
        sess._handle_override("stop", "Ginu, stop", 0)
        assert sess._player.state == "paused", sess._player.state
        time.sleep(1.5)
        assert len(m.calls) == n, "a spoken stop came back by itself"
    finally:
        stop()


# == 3D.3 ===================================================================

def test_note_after_a_barge_on_a_recording():
    sess, m, tl = build("sync")
    sess._spoken_so_far = "Some live words from the last reply."
    m.start_next()
    sess._turn_active.set()             # a real turn follows; no resume
    try:
        sess._on_barge_in()
    finally:
        sess._turn_active.clear()
    note = sess._pending_interruption or ""
    assert "recorded explainer" in note.lower(), note
    assert "Review: token refresh" in note, note
    assert "All I heard was" not in note, note
    assert "Some live words" not in note, "quoted the live reply"
    assert tl["sentences"][0]["text"] not in note, "quoted the recording"


def test_note_after_a_barge_on_a_live_reply_is_unchanged():
    from vori.prompts import interruption_note
    sess, m, tl = build("sync")
    sess._player.pause("paused by request")
    m.queue.clear()
    sess._spoken_so_far = "Some live words."
    m.say("Some live words.")
    m.start_next()
    sess._turn_active.set()
    try:
        sess._on_barge_in()
    finally:
        sess._turn_active.clear()
    want = interruption_note("Some live words.", sess._unfinished_work(), early=False)
    assert sess._pending_interruption == want, sess._pending_interruption


def test_note_after_a_barge_on_the_answer_while_a_recording_waits():
    """The recording is still interrupted, but what the user cut THIS time is the
    live answer: the live note."""
    sess, m, tl = build("sync")
    barge_then_turn(sess, m)
    sess._spoken_so_far = "Here is the answer."
    m.say("Here is the answer.")
    m.start_next()
    sess._on_barge_in()
    sess._turn_active.clear()
    assert "All I heard was" in (sess._pending_interruption or ""), \
        sess._pending_interruption


# == 3D.4 ===================================================================

def test_page_marker_follows_the_player():
    import inspect
    sess, m, tl = build("sync")
    m.start_next()
    sess._turn_active.set()
    try:
        sess._on_barge_in()
    finally:
        sess._turn_active.clear()
    pm = sess._page_marker()
    assert pm.startswith('"Review: token refresh" · recording, paused at 0:01 of 0:18'), pm
    sess._player.stop()
    sess._page_on_screen = lambda: set()
    assert sess._page_marker() == "", "a stopped recording off screen is not news"
    sess._page_on_screen = lambda: {"pg"}
    assert sess._page_marker().startswith('"Review: token refresh" · recording, stopped at'), \
        sess._page_marker()
    # The marker call in _send_turn passes it (the call itself is too deep
    # in the turn to drive here).
    src = inspect.getsource(VoiceSession._send_turn)
    assert "page=self._page_marker(" in src


# == 3D.5 ===================================================================

def test_ginu_pause_in_the_turn_keeps_it_paused():
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        r = sess._player_command({"cmd": "pause"}, "ginu")
        assert r.get("ok"), r
        assert sess._player.state == "paused", sess._player.state
        reply(sess, m, ["Stopping it there."])
        sess.ears.quiet_for = 3.0
        time.sleep(1.5)
        assert len(m.calls) == n and sess._player.state == "paused", \
            "carried on after Ginu paused it"
        at = sess._player.t
        ok, _ = sess._player.play()        # "go on": exact point
        assert ok and abs(m.calls[n][1].size / RATE - (LEN - CUT)) < 1e-6
        assert abs(at - (LEN + CUT)) < 1e-6
    finally:
        stop()


def test_ginu_seek_then_play_in_the_turn_plays_from_there_after_the_reply():
    sess, m, tl = build("sync")
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        barge_then_turn(sess, m)
        n = len(m.calls)
        assert sess._player_command({"cmd": "seek", "t": 0}, "ginu").get("ok")
        r = sess._player_command({"cmd": "play"}, "ginu")
        assert r.get("ok"), r
        assert sess._player.state == "interrupted", \
            f"play in a turn must wait for the gap ({sess._player.state})"
        reply(sess, m, ["Back to the summary."])
        assert len(m.calls) == n, "played over the reply"
        sess.ears.quiet_for = 3.0
        assert wait_for(lambda: len(m.calls) > n, 2.0), "never played"
        text, audio = m.calls[n][:2]
        assert text == tl["sentences"][0]["text"], text
        assert abs(audio.size / RATE - LEN) < 1e-6, "not from the summary (0:00)"
    finally:
        stop()


def test_ginu_play_in_a_turn_from_idle_waits_for_the_gap():
    sess, m, tl = build("sync")
    sess._player.stop()
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        sess._turn_active.set()
        n = len(m.calls)
        r = sess._player_command({"cmd": "play", "t": 3}, "ginu")
        assert r.get("ok"), r
        assert sess._player.state == "interrupted", \
            f"published as waiting to carry on, not {sess._player.state}"
        assert abs(sess._player.t - 3.0) < 1e-6, sess._player.t
        reply(sess, m, ["Playing it now."])
        assert len(m.calls) == n, "played over the reply"
        sess.ears.quiet_for = 3.0
        assert wait_for(lambda: len(m.calls) > n, 2.0), "never played"
        assert m.calls[n][0] == tl["sentences"][1]["text"], m.calls[n][0]
    finally:
        stop()


def test_ginu_play_in_a_turn_ending_in_a_question_waits_for_the_answer():
    sess, m, tl = build("sync")
    sess._player.stop()
    sess.ears = Ears(0.0)
    stop = with_loop(sess)
    try:
        sess._turn_active.set()
        n = len(m.calls)
        assert sess._player_command({"cmd": "play"}, "ginu").get("ok")
        reply(sess, m, ["Shall I start from the risks?"])
        sess._arm_await(True)
        sess.ears.quiet_for = 3.0
        time.sleep(1.5)
        assert len(m.calls) == n, "played under a standing question"
    finally:
        stop()


# == D9 =====================================================================

def test_d9_resume_timer_puts_it_back_sync_leg():
    false_alarm("sync", loop=False)


def test_d9_resume_timer_puts_it_back_plain_leg():
    false_alarm("async", loop=False)


def test_d9_resume_timer_puts_it_back_between_sentences():
    false_alarm("sync", between=True, loop=False)


def main():
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ✓ {name}")
            except Exception:
                import traceback; traceback.print_exc()
                print(f"  ✗ {name}")
                fails += 1
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
