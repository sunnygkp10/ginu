#!/usr/bin/env python3
"""A committed turn reaches the model, or says on disk why it didn't.
A turn can be committed by the endpointer and still never reach the model, with
nothing anywhere on disk saying so.

Two things are guarded here, and they are different claims:
  §1  The gates judge the user's VOICE. Incremental ASR eats `captured` at every
      chunk cut, and the cut lands inside the closing pause, so the buffer
      that used to reach `_is_own_echo` and `_check_owner` was a quarter
      second of room tone. A quiet buffer doesn't merely make the verdict
      thin — it disarms the echo gate's loudness override, which is the ONLY
      thing standing between a wrong "that was us" and a silently dropped
      turn.

  §2  Every drop writes a row. Including the correct ones: "which gate fired"
      is unanswerable if only the suspicious gates log.

Run:  .venv/bin/python scripts/test_dropped_turns.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori import drops, ui                                   # noqa: F401
from vori.config import CFG
from vori.ears import Ears
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def rms(a) -> float:
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


# ---------------------------------------------------------------------------
# a scratch drop log, so the real one is never written by a test run
# ---------------------------------------------------------------------------
_tmp = tempfile.mkdtemp(prefix="vori-drops-")
# `VoiceSession.__init__` reads `pause.py`'s durable sentinel under
# `paths.home()` (`~/.vori/pause.json` unless overridden) at construction —
# a real paused session on this machine otherwise leaks into every session()
# fixture here as `sess._paused`, which is gated ahead of the named-only
# check `_on_utterance` exists to test and swallows the utterance before it
# ever reaches the queue. Scratch, like every other script that builds a
# real VoiceSession.
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
# Through the env var, so `drops._default_path` treats it as deliberate rather
# than shunting it aside the way it shunts every other script's rows.
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
# This file is about the drop mechanics, not ADDRESSING — off, so a real
# utterance doesn't pay for (or get judged by) the classifier this file
# never mocks. test_addressing.py owns that surface.
CFG.ADDRESSING = False


def rows() -> list[dict]:
    try:
        with open(drops._default_path()) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def since(n: int) -> list[dict]:
    return rows()[n:]


# ---------------------------------------------------------------------------
# §1 — what the acoustic gates are handed
# ---------------------------------------------------------------------------
print("\n\033[1m1. a long turn hands the voice gates the user's voice, not the pause\033[0m")


def long_utterance() -> dict:
    """Drive the REAL `Ears._listen_loop` over a turn long enough to be cut
    into chunks, and report both buffers it hands the session."""
    rng = np.random.default_rng(7)

    def tone(level: float):
        x = rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
        return (x / float(np.sqrt(np.mean(x ** 2))) * level).astype(np.float32)

    quiet, voiced = tone(0.002), tone(0.12)
    by_rms = {round(0.002, 6): 0.02, round(0.12, 6): 0.95}

    # Long enough that a chunk cut is guaranteed: ASR_CHUNK_MIN_MS of speech,
    # then a pause the end-of-turn floor can close on.
    speech = CFG.frames_for_ms(CFG.ASR_CHUNK_MIN_MS) + 40
    hold = CFG.frames_for_ms(4000)
    script = [quiet] * 60 + [voiced] * speech + [quiet] * hold

    seen: dict = {}
    chunks: list[int] = []

    def on_utterance(audio, during=False, ended_at=0.0, futs=(), token=0,
                     voice=None, retain=None):
        seen.setdefault("audio", audio)
        seen.setdefault("voice", voice)

    ears = Ears(on_utterance=on_utterance, is_output_active=lambda: False,
                is_busy=lambda: False, coupled=False)
    ears._speech_prob = lambda f: by_rms.get(round(rms(f), 6), 0.0)
    ears.transcribe = lambda audio: ("", 0.0)
    ears._submit_chunk = lambda audio: chunks.append(len(audio))

    stream = iter(script)
    ears._next_frame = lambda: next(stream, None)

    ears._running.set()
    t = threading.Thread(target=ears._listen_loop, daemon=True)
    t.start()
    t.join(timeout=20)
    ears._running.clear()
    seen["chunks"] = chunks
    return seen


u = long_utterance()
check("the turn closed and reached the session", u.get("audio") is not None)
check("...and incremental ASR did cut a chunk out of it",
      bool(u.get("chunks")))

audio, voice = u.get("audio"), u.get("voice")
# The bug, stated as a measurement: what Whisper's tail buffer actually is by
# the time a chunked turn ends. Asserted rather than merely commented, so a
# future change that makes it long again tells us the trim moved.
check("the tail buffer really is the closing pause — near-silent",
      audio is not None and rms(audio) < 0.01)
check("...and short: at or under the quarter-second floor",
      audio is not None and len(audio) <= CFG.SAMPLE_RATE // 4)

check("the voice buffer exists at all", voice is not None and len(voice) > 0)
check("...is longer than the tail — it survived the chunk cut",
      voice is not None and len(voice) > len(audio))
check("...and is the user's actual speech, loud enough for the level override",
      voice is not None and rms(voice) > 10 * rms(audio))


# ---------------------------------------------------------------------------
# §2 — a committed turn arrives at the model, and a dropped one says why
# ---------------------------------------------------------------------------
print("\n\033[1m2. the turn reaches the model — and every drop leaves a row\033[0m")

SAID = ("so basically the idea is that the worker should write its own "
        "summary line and the session should read it back rather than "
        "guessing at what happened while it was away")

QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(3).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


def session(transcript: str = SAID) -> tuple:
    """A real `VoiceSession` with only the audio devices stubbed out."""
    sess = VoiceSession(no_ears=True)
    # `no_ears` closes the MIC, not the speaker (modeone), and a closed mic
    # silently routes every utterance here into the named-only drop. These
    # tests are about the VOICE path; the text-mode case mutes the speaker
    # itself.
    sess._set_mic_mute(False)
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: (transcript, 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0,
        echo_floor=0.001,
        coupled=False,
        quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    logged: list = []
    sess._log = logged.append
    return sess, sent, logged


_before = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO)
CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO = False, False, False

try:
    # -- the happy path: it must arrive ------------------------------------
    n = len(rows())
    sess, sent, logged = session()
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    check("a long committed turn arrives at the model", sent, [SAID])
    check("...and nothing was recorded as dropped", since(n), [])

    # -- the gates are asked about the VOICE, not the pause ----------------
    asked: dict = {}
    sess, sent, logged = session()
    sess._is_own_echo = lambda text, a, **kw: (
        asked.setdefault("echo", a), (False, ""))[1]
    sess._check_owner = lambda a, *rest, **kw: (
        asked.setdefault("owner", a), (True, "open"))[1]
    # Opened over our playback: the echo gate is only asked while our audio
    # could be in the room (test_echo_answer_kept.py).
    sess._process_utterance(QUIET_TAIL, True, 0.0, (), 0, LOUD_VOICE)
    check("the echo gate is asked about the voice, not the closing pause",
          rms(asked.get("echo", QUIET_TAIL)) > 0.01)
    check("...and so is the owner gate",
          rms(asked.get("owner", QUIET_TAIL)) > 0.01)

    # -- the echo gate: the drop that had no trace -------------------------
    n = len(rows())
    sess, sent, logged = session()
    sess._is_own_echo = lambda text, a, **kw: (True, "our voice (timbre, 0.11)")
    sess._process_utterance(QUIET_TAIL, True, 0.0, (), 0, LOUD_VOICE)
    row = since(n)
    check("an echo-gated turn never reaches the model", sent, [])
    check("...and writes exactly one row", len(row), 1)
    check("...naming the gate", "own echo" in row[0]["reason"] if row else False)
    check("...and carrying the words it threw away",
          row[0]["text"].startswith("so basically") if row else False)
    check("...and lands in the session transcript too, where the user reads",
          any("*dropped*" in line for line in logged))

    # -- the owner gate ----------------------------------------------------
    n = len(rows())
    sess, sent, logged = session()
    sess._check_owner = lambda a, *rest, **kw: (False, "0.41")
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    row = since(n)
    check("an owner-gated turn is refused", sent, [])
    check("...and says so on disk",
          bool(row) and "not the owner" in row[0]["reason"])

    # -- nothing intelligible in it ----------------------------------------
    n = len(rows())
    sess, sent, logged = session(transcript="Thank you.")
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    row = since(n)
    check("a hallucinated transcript is discarded", sent, [])
    check("...and the discard is on disk with the text",
          bool(row) and row[0]["reason"] == "no words"
          and row[0]["text"] == "Thank you.")

    # -- named-only, and it wasn't the name --------------------------------
    # Named-only is the MIC's state (modeone), reached here the way a person
    # reaches it: the mic's own button.
    n = len(rows())
    sess, sent, logged = session()
    sess._set_mic_mute(True)
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    row = since(n)
    check("named-only swallows speech that isn't the name", sent, [])
    # the user (state/mutewrite): an ordinary mute is not a grace
    # window the absence detector is trying to catch itself out of — there
    # is no investigation a mute-period room conversation is evidence for,
    # so it is discarded outright rather than written down. Compare the
    # absence-grace round in test_wake.py, which DOES still log — that one
    # is a park the user never chose.
    check("...and nothing is recorded — muted speech is discarded, not "
          "logged", row, [])

    # -- text mode ---------------------------------------------------------
    # Since the named-only merge, text mode no longer drops blind at
    # `_on_utterance`: the audio is queued so the WORKER can check it for the
    # wake word (the 74bb742 move), and the drop happens there, named. The
    # guarantee this section holds is unchanged — speech in text mode never
    # becomes a turn, and the discard is on disk.
    n = len(rows())
    sess, sent, logged = session()
    sess._set_speaker_mute(True)          # text mode, mic carried with it
    sess._on_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    item = sess._utt_q.get_nowait()
    sess._process_utterance(*item)
    row = since(n)
    check("text mode never lets speech become a turn", sent, [])
    check("...and nothing is recorded for it either",
          row, [])

    # -- an exception on the worker thread ---------------------------------
    n = len(rows())
    sess, sent, logged = session()

    def boom(*a, **k):
        raise RuntimeError("whisper fell over")

    sess._process_utterance = boom
    sess._utt_q.put((QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE))
    sess._utt_q.put(None)
    sess._utterance_worker()
    row = since(n)
    check("a crash in the utterance worker is a logged drop, not a shrug",
          bool(row) and "whisper fell over" in row[0]["reason"])

    # -- the bridge died between the user's words and the model -------------------
    # This is a hold, not a drop: the
    # turn waits for the bridge, is parked when it does not come back, and
    # the row on disk says "held" — never "bridge is dead".
    n = len(rows())
    sess, sent, logged = session()
    sess.bridge = SimpleNamespace(alive=False, stderr_tail=lambda: [])
    sess.BRIDGE_READY_WAIT_S = 0.3       # the 60 s readiness wait, shortened
    sess.HELD_RETRY_BACKOFF_S = (3600.0,)
    del sess._send_turn
    sess._send_turn(SAID)
    row = since(n)
    check("a turn stopped at the door is recorded on disk like any drop",
          bool(row) and row[0]["text"] == SAID)
    check("...as held, not lost",
          bool(row) and row[0].get("held") is True
          and "held" in row[0]["reason"]
          and row[0]["reason"] != "bridge is dead")
    check("...and the session is not shut down under the user",
          not sess._shutdown.is_set())

finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     ) = _before


# -- the ears' own drop site -------------------------------------------------
n = len(rows())
ears = Ears(on_utterance=lambda *a, **k: None, is_output_active=lambda: False,
            is_busy=lambda: False, coupled=False)
ears._chunk_futs = [SimpleNamespace(cancel=lambda: None)]
ears._reset_chunks()
check("abandoned chunks are a logged drop too",
      bool(since(n)) and since(n)[0]["where"] == "ears._reset_chunks")


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
print(f"  drop log: {drops._default_path()}")
sys.exit(0 if all(_results) else 1)
