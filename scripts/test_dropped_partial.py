#!/usr/bin/env python3
"""A discarded utterance must not leave its partial in the message box.
The symptom: words in the conversation input that were never typed and could
not be deleted. The live partial streams to the `conversation` slice while
the user (or the room, or vori's own voice) is being heard, and only a committed
`you` line or a mic/mode edge ever cleared it. An utterance thrown away
after partials had streamed — own echo, "no words", the pause gate, a worker
exception — left the last partial on screen until the next one overwrote it.

Reads the slice off the runtime, which is what the browser paints.

Run:  uv run scripts/test_dropped_partial.py
"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-droppartial-"), "home")

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
CFG.ADDRESSING = False
CFG.LANDING = False

from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def new_session(transcript: str = "so what I want is"):
    runtime.reset()
    rt = runtime.get()
    sess = VoiceSession()
    sess._state_session = rt.claim("session", by="session")
    sess._state_conversation = rt.claim("conversation", by="conversation")
    sess.ui.on_conversation = sess._state_conv_event
    sess._send_turn = lambda *a, **k: None
    sess._resume_reply = lambda *a, **k: None
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: (transcript, 0.0),
        capturing=False, input_level=0.0, echo_floor=0.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None)
    return sess, rt


def painted(rt) -> str:
    return rt.snapshot("conversation")[0].get("partial", "")


def stream(sess, rt, words: str) -> None:
    sess._on_chunk(words)
    check(f"precondition: {words!r} is on the bus", painted(rt), words)


def run_one(sess, during_output: bool = False) -> None:
    sess._on_utterance(np.full(CFG.SAMPLE_RATE, 0.1, dtype=np.float32),
                       during_output)
    while True:
        try:
            item = sess._utt_q.get_nowait()
        except queue.Empty:
            break
        sess._process_utterance(*item)


# ---- "no words": the transcript cleans to nothing ------------------------
sess, rt = new_session(transcript="")
stream(sess, rt, "uh so what")
run_one(sess)
check("a 'no words' discard clears the partial", painted(rt), "")

# ---- own echo ------------------------------------------------------------
sess, rt = new_session(transcript="here is what I found for you")
sess._is_own_echo = lambda *a, **k: (True, "our voice")
sess._echo_glass_broken = lambda *a, **k: False
stream(sess, rt, "here is what I")
run_one(sess, during_output=True)   # the gate is asked only over our audio
check("an own-echo drop clears the partial", painted(rt), "")

# ---- the pause gate ------------------------------------------------------
sess, rt = new_session()
stream(sess, rt, "so what I want")
sess._paused = True      # pausing after the words started streaming
run_one(sess)
check("the pause gate clears the partial", painted(rt), "")

# ---- a worker exception --------------------------------------------------
sess, rt = new_session()
sess._process_utterance = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
stream(sess, rt, "so what I want")
sess._utt_q.put((np.zeros(10, dtype=np.float32),))
sess._utt_q.put(None)
sess._utterance_worker()
check("a worker exception clears the partial", painted(rt), "")

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} passed")
sys.exit(1 if failed else 0)
