"""Captions without transcript rows (task 3C.3).

    python scripts/test_page_player_captions.py      (also collects under pytest)

A recorded sentence is the live karaoke line while it is spoken and leaves
no transcript row when it ends; one row is written per stretch played.
Real `ui.Interface`, real state runtime, fixture mouth.
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from vori.config import CFG  # noqa: E402
CFG.STATE_STORE = True

from test_page_player import FakeMouth, make, LEN, N  # noqa: E402
from vori import session as sess, ui as uimod  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402


class Stub:
    def __init__(self, writer):
        self._state_conversation = writer
        self._state_partial_at = 0.0
        self._partial = ""


def build():
    runtime.reset()
    rt = runtime.get()
    iface = uimod.Interface(on_line=lambda t: None)
    stub = Stub(rt.claim("conversation"))
    iface.on_conversation = lambda what, p: VoiceSession._state_conv_event(stub, what, p)
    s = sess.VoiceSession.__new__(sess.VoiceSession)
    m = FakeMouth()
    m.muted = False
    m.playback_position = 0.0
    s.mouth = m
    s.ui = iface
    # the chain the session installs first: ui.mark_spoken / finish_spoken
    m.on_item_start = iface.mark_spoken
    m.on_item_end = lambda text, played: iface.finish_spoken(played)
    s._paused = s._landing = False
    s._floor_held = lambda: False
    s._remember_spoken = lambda t: None
    s._log = lambda m_: None
    s._last_audio_at = 0.0
    s._log_turn = lambda *a, **k: None
    s._state_session = rt.claim("session", by="session")
    s._wire_player()
    tl, pcm = make()
    s._player.load(pcm, tl, id="pg1", version=1, title="Review: token refresh")
    return s, rt, iface, tl


def conv(rt):
    data, _ = rt.snapshot("conversation")
    return data


def test_live_line_then_no_row():
    s, rt, iface, tl = build()
    s._player.play()
    text = tl["sentences"][0]["text"]
    s.mouth.on_item_start(text, [(0.0, 3), (1.0, 12)])
    d = conv(rt)
    assert d["speaking"]["text"] == text, d["speaking"]
    assert d["speaking"]["cues"] == [[0.0, 3], [1.0, 12]] or d["speaking"]["cues"] == [(0.0, 3), (1.0, 12)]
    n = len(d["lines"])
    s.mouth.on_item_end(text, LEN)
    d = conv(rt)
    assert d["speaking"]["text"] == "" and len(d["lines"]) == n, d["lines"][n:]


def test_stop_writes_exactly_one_row():
    s, rt, iface, tl = build()
    n = len(conv(rt)["lines"])
    s._player.play()
    for k in range(3):
        text = tl["sentences"][k]["text"]
        s.mouth.on_item_start(text, [(0.0, 3)])
        s.mouth.on_item_end(text, LEN)
    assert len(conv(rt)["lines"]) == n, "sentences must not be rows"
    s._player.pause("test")
    lines = conv(rt)["lines"]
    assert len(lines) == n + 1, lines[n:]
    assert lines[-1]["text"].endswith("played Review: token refresh, 0:00 to 0:09"), lines[-1]


def test_end_row_runs_the_whole_length():
    s, rt, iface, tl = build()
    n = len(conv(rt)["lines"])
    s._player.play()
    for k in range(N):
        text = tl["sentences"][k]["text"]
        s.mouth.on_item_start(text, [(0.0, 3)])
        s.mouth.on_item_end(text, LEN)
    lines = conv(rt)["lines"]
    assert len(lines) == n + 1 and lines[-1]["text"].endswith("0:00 to 0:18"), lines[n:]


def test_live_sentence_still_commits():
    """The other side: a sentence the player does not own is committed as before."""
    s, rt, iface, tl = build()
    n = len(conv(rt)["lines"])
    iface.queue_pending("Ordinary reply.")
    s.mouth.on_item_start("Ordinary reply.", [(0.0, 3)])
    s.mouth.on_item_end("Ordinary reply.", 1.0)
    assert len(conv(rt)["lines"]) > n


def test_uncommitted_leaves_pending_alone():
    iface = uimod.Interface(on_line=lambda t: None)
    iface.queue_pending("Waiting forecast.")
    iface.mark_spoken("Recorded sentence.", [(0.0, 3)], commit=False)
    assert iface.pending == ["Waiting forecast."]
    iface.finish_spoken(1.0)
    assert iface._speaking_commit is True and iface.pending == ["Waiting forecast."]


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
