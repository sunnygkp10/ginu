#!/usr/bin/env python3
"""The spoken safety valves are deterministic, and no model can veto them.

docs/input-gating-latency-spec.md §5: "vori, stop" is the guaranteed way out
— abort the generation, cut Kokoro immediately; "vori, ignore that"
additionally discards whatever the accumulator is holding. Both are string
checks that run before every probabilistic gate, in every mode, because they
are what keeps trust in the system when those gates misjudge. This file
guards three claims:

  §1  The matcher: name + whole-remainder stop/ignore word, riding the same
      phonetic name matcher as waking — the override must not be the one
      path that demands a clean transcription. "vori, stop the build" is a
      task, not an override.

  §2  The session: STOP cuts the voice, salvages nothing, aborts the turn in
      flight without asking the own-voice check's permission. Inside the
      accumulator's window, STOP keeps the buffer (the spec is explicit)
      and IGNORE discards it, with a row on disk.

  §3  The way in: a name-prefixed utterance in voice mode is addressed
      speech — the echo gate outside its playback window does not get a
      vote, and the name is stripped before the model sees the turn.

Run:  .venv/bin/python scripts/test_overrides.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-overrides-"), "home")

import numpy as np

from vori import ui, wake  # noqa: F401
from vori.config import CFG
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# a scratch drop log, so the real one is never written by a test run
_tmp = tempfile.mkdtemp(prefix="vori-overrides-")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
# This file is about the override vocabulary, not ADDRESSING — off, so a
# real utterance doesn't pay for (or get judged by) the classifier this
# file never mocks.
CFG.ADDRESSING = False


def rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


# ---------------------------------------------------------------------------
# §1 — the matcher
# ---------------------------------------------------------------------------
print("\n\033[1m1. wake.command — name + whole stop/ignore phrase\033[0m")

for text, want in [
    ("ginu, stop", wake.STOP),
    ("hey ginu stop", wake.STOP),
    ("ginu stop it", wake.STOP),
    ("ginu, cancel that", wake.STOP),
    ("ginu shut up", wake.STOP),
    ("ginu, ignore that", wake.IGNORE),
    ("ginu never mind", wake.IGNORE),
    ("hey ginu, scratch that", wake.IGNORE),
    # the phonetic matcher carries the command through a mangled name —
    # "jino" is what the recogniser actually produces for it
    ("jino stop", wake.STOP),
    # ...and the non-commands stay non-commands
    ("ginu, stop the build", None),
    ("stop", None),                      # no name: the barge path's problem
    ("hey ginu", None),                  # a wake, not an override
    ("ginu, what's the status", None),
    ("please stop", None),
]:
    check(f"{text!r} -> {want!r}", wake.command(text), want)


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------
QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(3).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


def session(transcripts: list[str]) -> tuple:
    feed = list(transcripts)
    sess = VoiceSession(no_ears=True)
    # `no_ears` closes the MIC, not the speaker (modeone) — so the session
    # is already in voice mode and what has to be undone is named-only.
    sess._set_mic_mute(False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: (feed.pop(0) if feed else "", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0,
        echo_floor=0.001,
        coupled=False,
        quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    calls: list = []
    sess.mouth = SimpleNamespace(
        stop=lambda salvage=False: calls.append("stop"),
        drop_salvage=lambda: calls.append("drop_salvage"),
        is_speaking=False,
        delivery_fault=lambda: "",
        say=lambda text: calls.append(f"say:{text}"),
        play_audio=lambda a: None,
        first_audio_at=None,
        silent_for=99.0,
        has_salvage=False,
        resume=lambda: None,
    )
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._log = lambda line: None
    return sess, sent, calls


def utterance(during_output=False):
    return (QUIET_TAIL, during_output, 0.0, (), 0, LOUD_VOICE)


_before = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
           CFG.TURN_DEBOUNCE_MS)
CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO = True, False, False

# ---------------------------------------------------------------------------
# §2 — the session acts on it
# ---------------------------------------------------------------------------
print("\n\033[1m2. STOP cuts everything; IGNORE also empties the buffer\033[0m")

try:
    CFG.TURN_DEBOUNCE_MS = 200

    # -- "ginu, stop" as its own utterance ----------------------------------
    sess, sent, calls = session(["ginu, stop"])
    aborted: list = []
    sess.bridge = SimpleNamespace(interrupt=lambda: aborted.append(1))
    sess._turn_active.set()
    # make the own-voice veto as hostile as possible: it must not matter
    sess._is_own_voice = lambda audio: True
    sess._process_utterance(*utterance())
    check("no turn reaches the model", sent, [])
    check("the voice is cut, nothing salvaged",
          calls, ["stop", "drop_salvage"])
    check("the generation is aborted — own-voice check overridden",
          aborted, [1])
    check("the turn is marked interrupted", sess._interrupted.is_set())

    # -- STOP inside the accumulator window: buffer survives ----------------
    sess, sent, calls = session(["Look at the auth file.", "ginu, stop"])
    sess._utt_q.put(utterance())
    sess._process_utterance(*utterance())
    check("STOP mid-window still flushes the held task",
          sent, ["Look at the auth file."])
    check("...but cut the voice on the way", "stop" in calls)

    # -- IGNORE inside the window: buffer dies, with a row ------------------
    n = len(rows())
    sess, sent, calls = session(["Look at the auth file.", "ginu, ignore that"])
    sess._utt_q.put(utterance())
    sess._process_utterance(*utterance())
    check("IGNORE mid-window discards the whole buffer", sent, [])
    row = rows()[n:]
    check("...and the discard is on disk, named",
          bool(row) and "discarded on request" in row[0]["reason"])
    check("...carrying the text that died",
          bool(row) and row[0]["text"] == "Look at the auth file.")

    # ------------------------------------------------------------------
    # §3 — the way in: name-prefixed speech bypasses the gates
    # ------------------------------------------------------------------
    print("\n\033[1m3. name-prefixed speech is addressed speech\033[0m")

    # an echo gate that would eat everything — and must not get a vote
    sess, sent, calls = session(["ginu, check the auth router."])
    sess._is_own_echo = lambda text, a, **kw: (True, "timbre")
    sess._process_utterance(*utterance())
    check("the name carries the turn past a hostile echo gate",
          sent, ["check the auth router."])

    # the same hostile gate, no name: the gate rules as before
    sess, sent, calls = session(["check the auth router."])
    sess._is_own_echo = lambda text, a, **kw: (True, "timbre")
    # opened over our playback: the echo gate is only asked while our audio
    # could be in the room (test_echo_answer_kept.py)
    sess._process_utterance(*utterance(during_output=True))
    check("...which without the name it still may", sent, [])

finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     CFG.TURN_DEBOUNCE_MS) = _before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
