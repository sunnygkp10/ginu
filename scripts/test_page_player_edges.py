"""A playing recording at the mute, text-mode and pause edges (task 3C.5).

    python scripts/test_page_player_edges.py      (also collects under pytest)

A real `VoiceSession(no_ears=True)` with a fixture mouth: the edge pauses the
recording with the reason named, it is NOT read as an interruption, nothing
resumes it on its own, and `play` afterwards carries on from `t`.
"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

_tmp = tempfile.mkdtemp(prefix="vori-player-edges-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

from vori import pause, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from test_page_player import FakeMouth, make, LEN  # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
for k, v in (("INCOGNITO", True), ("UI_COMPONENTS", False), ("SILENCE_NUDGE", False),
             ("ABSENCE", False), ("ACK_TONE", False), ("SAVE_AUDIO", False),
             ("DIAGNOSTICS", False)):
    setattr(CFG, k, v)


class EdgeMouth(FakeMouth):
    """The mouth's contract the edges touch: a muted flag, and a stop that
    reports the cut sentence the way the real one does (a short `played`)."""
    muted = False
    is_speaking = False
    playback_position = 0.0

    def __init__(self):
        super().__init__()
        self.playing = None         # the sentence "audible" right now

    def drop_salvage(self):
        pass

    def stop(self):
        super().stop()
        if self.playing is not None:
            text, self.playing = self.playing, None
            self.on_item_end(text, 1.2)     # cut short, and told so


def build():
    pause.clear()
    pause.clear_reports_paused()
    sess = VoiceSession(no_ears=True)
    sess.ui.set_mode(ui.VOICE, announce=False, door="test")
    sess._log = lambda *a, **k: None
    sess._log_turn = lambda *a, **k: None
    m = EdgeMouth()
    sess.mouth = m
    sess._landing = False
    sess._wire_player()
    m.on_item_start, m.on_item_end = sess.mouth.on_item_start, sess.mouth.on_item_end
    tl, pcm = make()
    sess._player.load(pcm, tl, id="pg", version=1, title="T")
    ok, why = sess._player.play()
    assert ok, why
    first = tl["sentences"][0]["text"]
    m.playing = first
    m.on_item_start(first, [])
    return sess, m, tl


def resting(sess, m):
    """Nothing resumes it: no feed, state unchanged."""
    n = len(m.calls)
    sess._player.on_item_start("anything else.")
    return sess._player.state, len(m.calls) == n


def test_speaker_mute_pauses_by_name():
    sess, m, tl = build()
    sess._set_speaker_mute(True, door="speaker")
    p = sess._player
    assert (p.state, p.reason) == ("paused", "text mode (speaker muted)"), (p.state, p.reason)
    assert 1.0 < p.t < 1.3, p.t          # where it stopped, not the sentence start
    sess._set_speaker_mute(False, door="speaker")
    assert p.state == "paused"           # unmuting does not resume it
    n, at = len(m.calls), p.t
    ok, why = p.play()
    assert ok and p.state == "playing"
    text, audio = m.calls[n][0], m.calls[n][1]
    assert text == tl["sentences"][0]["text"]
    assert abs(audio.size / 1000 - (LEN - at)) < 1e-6, audio.size   # the rest of that sentence


def test_text_mode_switch_is_the_same_edge():
    sess, m, tl = build()
    sess.ui.set_mode(ui.TEXT, announce=False, door="command")
    assert sess._player.state == "paused" and "text mode" in sess._player.reason


def test_session_pause_pauses_by_name_and_stays():
    sess, m, tl = build()
    sess._set_paused(True, "test")
    p = sess._player
    assert (p.state, p.reason) == ("paused", "session paused"), (p.state, p.reason)
    sess._set_paused(False, "test")
    assert p.state == "paused"           # no auto-resume
    ok, _ = p.play()
    assert ok and p.state == "playing"
    pause.clear()


def test_outside_cut_still_interrupts():
    """The other side: with no edge involved, a short end is an interruption."""
    sess, m, tl = build()
    m.on_item_end(tl["sentences"][0]["text"], 1.2)
    assert sess._player.state == "interrupted"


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
