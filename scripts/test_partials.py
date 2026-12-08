#!/usr/bin/env python3
"""The live partial transcript, driven without audio or a real Whisper.

Everything here is the machinery between "a piece of your utterance finished
transcribing" and "the right words are in the prompt": the generation counter
that stops a straggler writing last utterance's text into this one, the
LocalAgreement-2 tail that only ever appends, the skip-don't-queue rule that
keeps tail passes off the end-of-turn critical path, and the bridge that keeps
committed words on screen while their chunk is still inside the model.

Run:  .venv/bin/python scripts/test_partials.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
failures = 0


def check(name: str, cond: bool) -> None:
    global failures
    print(f"{PASS if cond else FAIL}  {name}")
    if not cond:
        failures += 1


def make_ears(published: list[str]) -> Ears:
    return Ears(on_utterance=lambda *a: None, on_chunk=published.append)


def settle(fut, timeout=5.0) -> None:
    """Wait for a future AND its done-callback (runs on the pool thread)."""
    fut.result(timeout=timeout)
    time.sleep(0.05)


AUDIO = np.zeros(CFG.SAMPLE_RATE, dtype=np.float32)  # 1s — past every length gate


# -- the generation counter ------------------------------------------------

# A chunk cut at the 400ms gap can still be inside Whisper when the 800ms
# endpoint fires. Its text must not reappear after the utterance is over.
published: list[str] = []
e = make_ears(published)
gate = threading.Event()
e.transcribe = lambda audio: (gate.wait(5), ("stale words", 0.1))[1]
e._submit_chunk(AUDIO)
fut = e._chunk_futs[0]
e._take_chunks()            # the utterance ends while the chunk is in flight
gate.set()
settle(fut)
check("late chunk after utterance end is dropped", published == [])
check("dropped chunk leaves _heard clean", e._heard == "")

# The trap a `_capturing` check would fall into: utterance N+1 has already
# started when N's straggler lands. Generation says no; capturing would say yes.
published.clear()
e = make_ears(published)
gate = threading.Event()
e.transcribe = lambda audio: (gate.wait(5), ("from utterance N", 0.1))[1]
e._submit_chunk(AUDIO)
fut = e._chunk_futs[0]
e._reset_chunks()           # N abandoned...
e._capturing = True         # ...and N+1 is already being captured
gate.set()
settle(fut)
check("straggler from N dropped even though N+1 is capturing", published == [])

# And the ordinary case still works: a chunk of the CURRENT utterance publishes.
published.clear()
e = make_ears(published)
e.transcribe = lambda audio: ("first piece", 0.1)
e._submit_chunk(AUDIO)
settle(e._chunk_futs[0])
e.transcribe = lambda audio: ("second piece", 0.1)
e._submit_chunk(AUDIO)
settle(e._chunk_futs[1])
check(
    "in-order chunks accumulate and publish",
    published[-1] == "first piece second piece",
)


# -- the rolling tail ------------------------------------------------------

# LocalAgreement-2: show only what the last two passes agree on. The first
# pass shows nothing (nothing to agree with); the unstable suffix is withheld.
published.clear()
e = make_ears(published)
e._capturing = True
hyp = {"text": ""}
e._transcribe_locked = lambda audio: hyp["text"]

hyp["text"] = "hello wor"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("first tail pass publishes nothing", published == [])

hyp["text"] = "hello world how"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("second pass shows the agreed prefix only", published == ["hello"])

hyp["text"] = "hello world how are"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("agreement extends as passes converge", published[-1] == "hello world how")

hyp["text"] = "yellow world how are you"
before = list(published)
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("a rewrite upstream never shrinks what's shown", published == before)

# A tail pass launched against audio that has since been cut (or a finished
# utterance) is dropped by the epoch/generation check.
before = list(published)
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch - 1)
e._tail_job(AUDIO, e._utt_gen - 1, e._tail_epoch)
check("stale-epoch and stale-generation tail passes are dropped", published == before)

# The model is one instance. A tail pass finding it busy skips — it must never
# queue behind a committed chunk or an end-of-turn transcription.
called = {"n": 0}


def counting(audio):
    called["n"] += 1
    return "should not run"


e._transcribe_locked = counting
with e._whisper_lock:
    e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("tail pass skips when the model is busy", called["n"] == 0)
check("tail pass under contention publishes nothing", published == before)


# -- the bridge ------------------------------------------------------------

# A gap-cut hands the tail's audio to Whisper. The agreed words must stay on
# screen for the length of that pass, then be replaced by the real text.
published.clear()
e = make_ears(published)
e._capturing = True
hyp = {"text": ""}
e._transcribe_locked = lambda audio: hyp["text"]
hyp["text"] = "we should probably ta"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
hyp["text"] = "we should probably take stock"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("tail agreed before the cut", published[-1] == "we should probably")

gate = threading.Event()
e.transcribe = lambda audio: (gate.wait(5), ("we should probably take stock", 0.1))[1]
e._submit_chunk(AUDIO)      # the gap-cut fires
check("cut carries agreed words into the bridge", list(e._tail_bridge) == ["we should probably"])
check("cut resets the tail's agreement state", e._tail_committed == [])
e._publish_partial()
check("bridge keeps words on screen during the chunk pass",
      published[-1] == "we should probably")
gate.set()
settle(e._chunk_futs[0])
check("chunk text replaces the bridge", published[-1] == "we should probably take stock")
check("bridge retired once its chunk lands", len(e._tail_bridge) == 0)

# And the tail keeps working on the audio after the cut, on top of _heard.
hyp["text"] = "of the plan be"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
hyp["text"] = "of the plan before"
e._tail_job(AUDIO, e._utt_gen, e._tail_epoch)
check("post-cut tail appends after the committed text",
      published[-1] == "we should probably take stock of the plan")


# -- config ----------------------------------------------------------------

check("chunks commit at 2s, not 7s", CFG.ASR_CHUNK_MIN_MS == 2000)
check("the tail is on by default", CFG.ASR_TAIL and 500 <= CFG.ASR_TAIL_MS <= 1000)


# -- muted: no tail ----------------------------------------------------------

# A named-only mic discards what it hears bar the name, so the rolling tail's
# whole-stretch re-transcription every ASR_TAIL_MS is pure idle CPU.
muted = [False]
e = Ears(on_utterance=lambda *a: None, on_chunk=lambda t: None,
         named_only=lambda: muted[0])
before = (CFG.INCREMENTAL_ASR, CFG.ASR_TAIL)
CFG.INCREMENTAL_ASR = CFG.ASR_TAIL = True
try:
    check("tail runs while the mic is live", e._tail_wanted())
    muted[0] = True
    check("tail does not run while muted", not e._tail_wanted())
finally:
    CFG.INCREMENTAL_ASR, CFG.ASR_TAIL = before


print()
if failures:
    print(f"{failures} failure(s)")
    sys.exit(1)
print("all good")
