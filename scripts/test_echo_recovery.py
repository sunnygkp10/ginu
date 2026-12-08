#!/usr/bin/env python3
"""Self-echo recovery: three detections offer the re-check, a yes runs `/remeasure`
once, and the earphones advice waits for it.

A machine can interrupt itself with its own voice; `/remeasure` fixes it at
once. Hermetic — no mic, no
speaker, no model. The session is a bare `VoiceSession` with just the attributes
the recovery path reads.

    pytest scripts/test_echo_recovery.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = os.path.join(tempfile.mkdtemp(prefix="vori-echorec-"), "home")

from vori.config import CFG
from vori.echo_recovery import EchoRecovery, is_complaint
from vori.session import VoiceSession

PAIR = "desk-out → desk-in"


# -- the policy ---------------------------------------------------------------
def test_shipped_threshold_is_three():
    assert CFG.ECHO_RECHECK_ASK_AT == 3
    assert EchoRecovery().ask_at == 3


def test_third_detection_asks_first_and_second_do_not():
    r = EchoRecovery(3)
    assert r.observe(PAIR) == ""
    assert r.observe(PAIR) == ""                  # two: normal, no offer
    assert r.observe(PAIR) == "ask"


def test_ask_is_once_per_pair():
    r = EchoRecovery(3)
    r.observe(PAIR)
    r.observe(PAIR)
    assert r.observe(PAIR) == "ask"
    assert r.observe(PAIR) == ""
    assert r.observe(PAIR) == ""


def test_a_no_ends_asking_for_the_session_on_every_pair():
    r = EchoRecovery(3)
    r.observe(PAIR)
    r.observe(PAIR)
    r.observe(PAIR)
    r.decline()
    for _ in range(4):
        assert r.observe("other-out → other-in") == ""


def test_one_remeasure_per_pair():
    r = EchoRecovery(3)
    assert r.begin_run(PAIR) is True
    assert r.begin_run(PAIR) is False
    assert r.begin_run("b → c") is True


def test_earphones_advice_withheld_until_remeasure_then_echo():
    r = EchoRecovery(3)
    assert r.advice_allowed(PAIR)                 # nothing heard: nothing held
    r.observe(PAIR)
    assert not r.advice_allowed(PAIR)
    held = r.model_note(PAIR)
    assert "earphones" in held and "don't" in held
    r.observe(PAIR)
    assert r.observe(PAIR) == "ask"
    assert not r.advice_allowed(PAIR)
    r.begin_run(PAIR)
    assert not r.advice_allowed(PAIR)             # re-measured, quiet since
    assert r.observe(PAIR) == "persists"
    assert r.advice_allowed(PAIR)
    assert "fair advice now" in r.model_note(PAIR)
    assert r.model_note(PAIR) is None             # said once


def test_declining_releases_the_advice():
    r = EchoRecovery(3)
    r.observe(PAIR)
    r.observe(PAIR)
    r.observe(PAIR)
    r.decline()
    assert r.advice_allowed(PAIR)


def test_complaints():
    assert is_complaint("echo cancellation isn't working")
    assert is_complaint("the echo cancellation is not working again")
    assert not is_complaint("what is echo cancellation")
    assert not is_complaint("open the echo folder")


# -- the session wiring -------------------------------------------------------
class _Mouth:
    def __init__(self):
        self.is_speaking = False
        self.said: list[str] = []

    def wait_until_quiet(self, timeout=0):
        return True


class _Ears:
    quiet_for = 99.0


def _session():
    s = VoiceSession.__new__(VoiceSession)
    s._echo_recovery = EchoRecovery(CFG.ECHO_RECHECK_ASK_AT)
    s._echo_ask = None
    s._echo_ask_lock = threading.Lock()
    s._shutdown = threading.Event()
    s._turn_active = threading.Event()
    s.mouth = _Mouth()
    s.ears = _Ears()
    s.events: list[str] = []
    s.ui = SimpleNamespace(event=lambda kind, text, *a, **k: s.events.append(text))
    s.remeasures: list[float] = []
    s.spoken: list[str] = []
    s.logged: list[str] = []
    s._device_key = lambda: PAIR
    s._audio_check_block = lambda: None
    s._log = lambda line: s.logged.append(line)
    s._speak_unprompted = lambda text: s.spoken.append(text)
    s._cmd_remeasure = lambda: s.remeasures.append(time.monotonic())
    return s


def _until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _fast():
    CFG.ECHO_RECHECK = True
    CFG.ECHO_RECHECK_QUIET_S = 1.0
    CFG.ECHO_RECHECK_WAIT_S = 2.0
    CFG.ECHO_RECHECK_ANSWER_S = 2.0


def test_two_detections_do_not_ask():
    _fast()
    s = _session()
    s._echo_detected("own echo")
    s._echo_detected("own echo")
    time.sleep(0.3)
    assert s._echo_ask is None and s.remeasures == [] and s.spoken == []
    assert not any("Okay to run it" in t for t in s.spoken)


def test_three_detections_ask_then_yes_remeasures_once():
    _fast()
    s = _session()
    s._echo_detected("own echo")
    s._echo_detected("own echo")
    assert s.remeasures == [] and s._echo_ask is None
    s._echo_detected("own echo")
    assert _until(lambda: s._echo_ask is not None)
    assert any("Okay to run it" in t for t in s.spoken)          # spoken …
    assert any("Re-check" in t or "re-check" in t for t in s.events)   # … and shown
    assert s.remeasures == []                                     # asked first
    assert s._handle_echo_words("yes") is True
    assert _until(lambda: len(s.remeasures) == 1)
    assert any("Re-checking echo" in t for t in s.spoken)         # short notice
    # a fourth and fifth detection never run it again (the once-per-session cap)
    s._echo_detected("own echo")
    s._echo_detected("own echo")
    time.sleep(0.3)
    assert len(s.remeasures) == 1
    assert s._echo_ask is None


def test_a_no_stops_the_asking():
    _fast()
    s = _session()
    for _ in range(3):
        s._echo_detected("own echo")
    assert _until(lambda: s._echo_ask is not None)
    assert s._handle_echo_words("no") is True
    assert _until(lambda: s._echo_recovery.declined)
    for _ in range(3):
        s._echo_detected("own echo")
    time.sleep(0.2)
    assert s._echo_ask is None and s.remeasures == []


def test_never_measures_while_the_user_is_speaking():
    _fast()
    s = _session()
    for _ in range(3):
        s._echo_detected("own echo")
    assert _until(lambda: s._echo_ask is not None)
    s.ears = SimpleNamespace(quiet_for=0.0)       # the user is talking
    assert s._echo_answer(True)[0]
    time.sleep(0.5)
    assert s.remeasures == []
    s.ears = _Ears()                              # quiet gap
    assert _until(lambda: len(s.remeasures) == 1)


def test_gives_up_when_no_quiet_gap_comes():
    _fast()
    CFG.ECHO_RECHECK_WAIT_S = 0.3
    s = _session()
    s.ears = SimpleNamespace(quiet_for=0.0)
    for _ in range(3):
        s._echo_detected("own echo")
    time.sleep(0.8)
    assert s._echo_ask is None and s.remeasures == []
    assert any("postponed" in l for l in s.logged)


def test_earphones_advice_is_held_through_the_session_until_the_remeasure():
    _fast()
    s = _session()
    s._echo_detected("own echo")
    note = s._echo_note()
    assert note and "earphones" in note and "don't" in note
    s._echo_detected("own echo")
    s._echo_detected("own echo")
    assert _until(lambda: s._echo_ask is not None)
    s._echo_answer(True)
    assert _until(lambda: len(s.remeasures) == 1)
    assert "fair advice" not in (s._echo_note() or "")
    s._echo_detected("own echo")                  # still leaking afterwards
    assert "fair advice now" in s._echo_note()


def test_the_person_saying_it_counts_as_a_detection():
    _fast()
    s = _session()
    assert s._handle_echo_words("echo cancellation isn't working") is False
    assert s._handle_echo_words("echo cancellation is not working") is False
    time.sleep(0.3)
    assert s._echo_ask is None                    # two complaints: not yet
    assert s._handle_echo_words("echo cancellation is broken") is False
    assert _until(lambda: s._echo_ask is not None)


def test_a_phone_holding_the_audio_never_offers():
    _fast()
    s = _session()
    s._audio_check_block = lambda: "a phone is holding the audio"
    for _ in range(3):
        s._echo_detected("own echo")
    time.sleep(0.2)
    assert s._echo_ask is None and s.remeasures == []


def test_the_echo_gate_conviction_is_the_trigger():
    """`_note_echo_observed` is what the gate calls on every own-voice verdict —
    pitch convictions included, which the cache invalidation ignores."""
    _fast()
    s = _session()
    s._echo_evidence = {"instrument": "pitch"}
    s._note_echo_observed("our voice")
    s._note_echo_observed("our voice")
    time.sleep(0.3)
    assert s._echo_ask is None                    # two convictions: not yet
    s._note_echo_observed("our voice")
    assert _until(lambda: s._echo_ask is not None)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok  {name}")
            except BaseException as e:          # noqa: BLE001
                failed += 1
                print(f"FAIL  {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failed else 0)
