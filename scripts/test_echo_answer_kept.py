#!/usr/bin/env python3
"""The user's answer to our question is the user's, even when it repeats the question.
The guided tour case: vori finishes asking a question and the user
answered twice; both answers were binned as our own echo and never reached
the model:

    own echo (90% text match)  'Move on to Extensile.'               during_output false
    own echo (69% text match)  'Yeah, please move on to extension.'  during_output false

Earlier in the same session, on the built-in speakers, a pitch verdict with
"the mic can hear our speaker" as its only second opinion took a third:

    own echo (our voice ...)   'And I move.'   during_output false, silent_for 1.24
Every one opened its capture after `is_speaking` — which holds through
OUTPUT_HANGOVER_MS, the device buffer and the room's tail — had gone false.
Nothing of ours was in the air when the user started. The ordinary turn door asked
the echo gate anyway, unconditionally; the three other doors that ask it
(wake word, name-prefixed, absence grace) only ask inside that window.
This drives the real door, `VoiceSession._process_utterance`, with the real
gate behind it. §1 is the user's answers, kept. §2 is our own question coming back
while we are still talking, still dropped.

Run:  uv run scripts/test_echo_answer_kept.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-echo-answer-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

import numpy as np  # noqa: E402

from vori import clock, coupling, voice_id  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
CFG.ADDRESSING = False
CFG.SEMANTIC_ENDPOINT = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.CORPUS_RETAIN = False
SR = CFG.SAMPLE_RATE

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# What vori said in the minute before: the reference the text half of the gate
# scored the user's answers against.
WE_SAID = [
    "The Dreamer is the part of me that consolidates memory while you're "
    "not talking.",
    "The Dreamer tab shows each pass by day, so you can see exactly what it "
    "changed.",
    "That's also why a manual run asks twice.",
    "Anything else on that, or shall we move on to Extensions?",
]


def voiced(f0: float, seconds: float, level: float = 0.10) -> np.ndarray:
    """A pulse train at `f0`, as in test_own_echo — enough for the pitch gate."""
    n = int(SR * seconds)
    t = np.arange(n, dtype=np.float32) / SR
    x = np.zeros(n, dtype=np.float32)
    for h in range(1, 12):
        if h * f0 > SR / 2:
            break
        x += (np.sin(2 * np.pi * h * f0 * t) / h).astype(np.float32)
    x += 0.01 * np.random.default_rng(int(f0)).standard_normal(n).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x * x))) * level).astype(np.float32)


OURS_F0, HIS_F0, HIS_RAISED_F0 = 200.0, 112.0, 178.0


def pitch_says_ours() -> voice_id.VoicePrint:
    """A pitch reference under which the user's raised voice reads as OURS."""
    vp = voice_id.VoicePrint()
    vp.calibrate_mine(voiced(OURS_F0, 3.0), SR, timbre=False)
    for _ in range(6):
        vp.observe_yours(voiced(HIS_F0, 2.0), SR)
    return vp


def session(heard: str, *, speaking: bool, silent_for: float):
    """A real session on the built-in speakers, with the devices stubbed.
    `coupled=True` and no measured echo floor: the machine, where
    the canceller is vpio and "the mic can hear our speaker" vouches for
    every acoustic verdict.
    """
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: (heard, 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0,
        echo_floor=0.0,
        coupled=True,
        capturing=False,
        mark_alive=lambda: None,
        quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    sess.mouth = SimpleNamespace(
        muted=False,
        stop=lambda salvage=False: None,
        drop_salvage=lambda: None,
        is_speaking=speaking,
        delivery_fault=lambda: "",
        say=lambda text: None,
        play_audio=lambda a: None,
        first_audio_at=None,
        silent_for=0.0 if speaking else silent_for,
        has_salvage=False,
        resume=lambda: None,
    )
    sess._voiceprint = pitch_says_ours()
    for line in WE_SAID:
        sess._remember_spoken(line)
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._resume_reply = lambda *a, **k: None
    sess._log = lambda line: None
    return sess, sent


def drop_rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def hear(heard: str, voice: np.ndarray, *, during_output: bool,
         speaking: bool, silent_for: float = 0.0):
    """One utterance through the ordinary door. Returns (sent, new drop rows)."""
    sess, sent = session(heard, speaking=speaking, silent_for=silent_for)
    before = len(drop_rows())
    sess._process_utterance(voice, during_output, clock.now(), (), 0, voice)
    return sent, drop_rows()[before:]


# ---------------------------------------------------------------------------
# §1 — the user answered after we stopped: kept
# ---------------------------------------------------------------------------
print("\n\033[1m1. an answer that repeats the question, after we stopped\033[0m")

HIS_VOICE = voiced(HIS_F0, 1.5)

# A false conviction also threw away the
# canceller's cached self-check ("[coupling] heard our own echo —
# invalidating ..."), costing an audible re-probe at the next start.
invalidated: list[int] = []
_real_invalidate = coupling.invalidate_verify
coupling.invalidate_verify = lambda *a, **k: invalidated.append(1)

for said in ("Now the garden shed.", "Sure, the garden shed next please."):
    sent, rows = hear(said, HIS_VOICE, during_output=False, speaking=False,
                      silent_for=2.0)
    check(f"{said!r} reaches the model", sent, [said])
    check("...and nothing was written as a drop",
          [r.get("reason") for r in rows], [])

check("...and the canceller's cached self-check was left alone",
      len(invalidated), 0)
coupling.invalidate_verify = _real_invalidate

# "And I move.": pitch says ours on the user's raised voice, the coupled device
# vouches — and the user still began speaking after our last sound had gone.
sent, rows = hear("And I move.", voiced(HIS_RAISED_F0, 0.96),
                  during_output=False, speaking=False, silent_for=1.24)
check("'And I move.' reaches the model despite pitch saying ours",
      sent, ["And I move."])

# ---------------------------------------------------------------------------
# §2 — our own question, heard while we are still saying it: dropped
# ---------------------------------------------------------------------------
print("\n\033[1m2. the same words as genuine bleed during playback\033[0m")

BLEED = "or shall we move on to Extensions"
sent, rows = hear(BLEED, voiced(OURS_F0, 1.8), during_output=True,
                  speaking=True)
check("our question coming back mid-playback never reaches the model",
      sent, [])
check("...it is dropped as own echo, on the words",
      [r.get("instrument") for r in rows], ["text"])
check("...and the row now says when it arrived relative to our audio",
      [r.get("silent_for") for r in rows], [0.0])

# The capture opened in a gap the flag missed, but we are audibly talking
# by the time it is judged: our audio overlapped the clip, so the gate asks.
sent, rows = hear(BLEED, voiced(OURS_F0, 1.8), during_output=False,
                  speaking=True)
check("bleed whose clip ran into our playback is still dropped", sent, [])

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} passed")
sys.exit(1 if failed else 0)
