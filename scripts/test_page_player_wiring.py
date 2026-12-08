"""The recorded-explainer player wired into the session (task 3C.2).

    python scripts/test_page_player_wiring.py      (also collects under pytest)

A `VoiceSession.__new__` with the fields the wiring reads, a fixture mouth,
and a real state runtime: the player's publishes land in `session.player`.
"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from test_page_player import FakeMouth, make, LEN, N  # noqa: E402
from vori import session as sess  # noqa: E402
from vori.state import runtime  # noqa: E402


class Fx:
    pass


def fake_session(floor=False):
    s = sess.VoiceSession.__new__(sess.VoiceSession)
    fx = Fx()
    fx.ui_started, fx.ui_ended, fx.echo, fx.logs = [], [], [], []
    m = FakeMouth()
    m.muted = False
    m.playback_position = 0.0
    s.mouth = m
    # the slots the session's own chain installs before the player wraps them
    class UI:
        def mark_spoken(self, text, cues=None, markdown=False, commit=True):
            fx.ui_started.append(text)
    s.ui = UI()
    m.on_item_start = s.ui.mark_spoken
    m.on_item_end = lambda text, played: fx.ui_ended.append((text, played))
    s._paused = s._landing = False
    s._floor_held = lambda: floor
    s._remember_spoken = lambda t: fx.echo.append(t)
    s._log = fx.logs.append
    s._last_audio_at = 0.0
    runtime.reset()
    rt = runtime.get()
    s._state_session = rt.claim("session", by="session")
    fx.rt = rt
    s._wire_player()
    tl, pcm = make()
    s._player.load(pcm, tl, id="pg1", version=1)
    return s, fx, tl


def slot(fx):
    data, _v = fx.rt.snapshot("session")
    return data.get("player") or {}


def test_play_publishes_and_advances():
    s, fx, tl = fake_session()
    ok, why = s._player.play()
    assert ok and why == ""
    assert slot(fx)["state"] == "playing"
    for k in range(3):
        text = tl["sentences"][k]["text"]
        s.mouth.on_item_start(text, [])
        p = slot(fx)
        assert p["i"] == k and abs(p["t0"] - k * LEN) < 1e-6, p
        s.mouth.on_item_end(text, LEN)
    assert slot(fx)["id"] == "pg1" and slot(fx)["version"] == 1


def test_chain_intact():
    s, fx, tl = fake_session()
    s._player.play()
    for k in range(N):
        text = tl["sentences"][k]["text"]
        s.mouth.on_item_start(text, [])
        s.mouth.on_item_end(text, LEN)
    assert fx.ui_started == [x["text"] for x in tl["sentences"]]
    assert [t for t, _ in fx.ui_ended] == fx.ui_started
    assert slot(fx)["state"] == "ended"


def test_each_fed_sentence_in_echo_reference():
    s, fx, tl = fake_session()
    s._player.play()
    fed = [c[0] for c in s.mouth.calls]
    assert fed and fx.echo[:len(fed)] == fed


def test_floor_held_refuses_with_reason():
    s, fx, tl = fake_session(floor=True)
    ok, why = s._player.play()
    assert not ok and "floor" in why
    # the refusal side proper: nothing was queued, nothing playing
    assert s._player.state == "idle" and s.mouth.calls == []
    assert slot(fx)["state"] == "idle"


def test_other_gates_refuse():
    for attr, val, word in (("_paused", True, "paused"), ("_landing", True, "started")):
        s, fx, tl = fake_session()
        setattr(s, attr, val)
        ok, why = s._player.play()
        assert not ok and word in why and s.mouth.calls == []
    s, fx, tl = fake_session()
    s.mouth.muted = True      # text mode
    ok, why = s._player.play()
    assert not ok and "text mode" in why and s.mouth.calls == []


def test_no_recording_publishes_no_player():
    s = sess.VoiceSession.__new__(sess.VoiceSession)
    s.mouth = FakeMouth()
    s.mouth.on_item_start = lambda *a: None
    s.mouth.on_item_end = lambda *a: None
    s._log = lambda m: None
    runtime.reset()
    rt = runtime.get()
    s._state_session = rt.claim("session", by="session")
    s._wire_player()
    s.mouth.on_item_start("hello there.", [])
    s.mouth.on_item_end("hello there.", 1.0)
    data, _v = rt.snapshot("session")
    assert not data.get("player")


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
