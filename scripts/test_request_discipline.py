#!/usr/bin/env python3
"""Continuous speech becomes one coherent request, never a queue of them.

Every utterance used to cancel the in-flight CLI request and fire a new one,
abandoned generations piled up server-side, and time-to-first-token
different claims:
  §1  The accumulator. A COMPLETE sentence still holds for TURN_DEBOUNCE_MS,
      and speech arriving inside the window is appended and the timer
      restarted — "look at the auth file… actually the router bit" reaches
      the model as ONE turn, and the original task survives being followed
      by more speech. The dangling-sentence continuation net keeps its own
      rhythm semantics (a continuation there means the floor cut the user off);
      the debounce must NOT burn the first sample, because nobody was cut
      off.

  §2  The bridge sends at most one request at a time. If the previous turn
      never produced its `result`, the only legal sequence is abort, then
      send — never send alongside, which is what built the server-side queue.

Run:  .venv/bin/python scripts/test_request_discipline.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-requestdiscipline-"), "home")

import numpy as np

from vori import ui  # noqa: F401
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
_tmp = tempfile.mkdtemp(prefix="vori-discipline-")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
# This file is about request discipline, not ADDRESSING — off, so a real
# utterance doesn't pay for (or get judged by) the classifier this file
# never mocks.
CFG.ADDRESSING = False

QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(3).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


def session(transcripts: list[str]) -> tuple:
    """A real `VoiceSession` with the audio devices stubbed out.

    `transcripts` are consumed one per utterance, through the chunk-prefix
    path the way `test_dropped_turns` feeds them — the final `transcribe`
    pass returns nothing, so each queued utterance carries exactly one line.
    """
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
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._log = lambda line: None
    cutoffs: list = []
    sess._cutoff_rhythm = lambda token=0, **kw: cutoffs.append(token)
    return sess, sent, cutoffs


def utterance():
    return (QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)


_before = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
           CFG.TURN_DEBOUNCE_MS, CFG.TURN_DEBOUNCE_MAX_MS)
CFG.ACK_TONE, CFG.SAVE_AUDIO = False, False
CFG.SEMANTIC_ENDPOINT = True

# ---------------------------------------------------------------------------
# §1 — the accumulator
# ---------------------------------------------------------------------------
print("\n\033[1m1. the accumulator: fragments become one request\033[0m")

try:
    CFG.TURN_DEBOUNCE_MS = 200
    CFG.TURN_DEBOUNCE_MAX_MS = 3000

    # -- a complete sentence plus a follow-on merges ------------------------
    sess, sent, cutoffs = session(
        ["Look at the auth file.", "Actually the router bit instead."])
    sess._utt_q.put(utterance())          # the follow-on, already waiting
    sess._process_utterance(*utterance())
    check("one request reaches the model, not two", len(sent), 1)
    check("...carrying both fragments in order",
          sent and sent[0] ==
          "Look at the auth file. Actually the router bit instead.")
    check("...and the first turn's rhythm sample was NOT burnt as a cutoff",
          cutoffs, [])

    # -- the timer restarts: three fragments, still one request -------------
    sess, sent, cutoffs = session([
        "Look at the auth file.",
        "Actually the router bit instead.",
        "And check the tests too.",
    ])
    sess._utt_q.put(utterance())
    sess._utt_q.put(utterance())
    sess._process_utterance(*utterance())
    check("three fragments still flush as one request", len(sent), 1)
    check("...all present",
          bool(sent) and sent[0].endswith("And check the tests too."))

    # -- debounce off restores send-on-complete -----------------------------
    CFG.TURN_DEBOUNCE_MS = 0
    sess, sent, cutoffs = session(
        ["Look at the auth file.", "Actually the router bit instead."])
    sess._process_utterance(*utterance())
    sess._process_utterance(*utterance())
    check("with the debounce off, complete sentences send immediately",
          len(sent), 2)

    # -- the dangling-sentence net keeps its cutoff semantics ---------------
    CFG.TURN_DEBOUNCE_MS = 200
    sess, sent, cutoffs = session(
        ["so I was thinking about the", "auth router refactor."])
    sess._utt_q.put(utterance())
    sess._process_utterance(*utterance())
    check("a dangling sentence merges with its continuation", len(sent), 1)
    check("...and DOES burn the first sample — the floor cut the user off",
          len(cutoffs), 1)

finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     CFG.TURN_DEBOUNCE_MS, CFG.TURN_DEBOUNCE_MAX_MS) = _before


# ---------------------------------------------------------------------------
# §2 — the bridge: abort, then send; never alongside
# ---------------------------------------------------------------------------
print("\n\033[1m2. single in-flight: abort-then-send at the bridge\033[0m")

from vori.cli_bridge import ClaudeBridge  # noqa: E402


class FakeStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False

    def write(self, s: str) -> None:
        self.lines.append(s.strip())

    def flush(self) -> None:
        pass


def bridge_with_fake() -> tuple[ClaudeBridge, FakeStdin]:
    b = ClaudeBridge(on_text=lambda t: None)
    stdin = FakeStdin()
    b.proc = SimpleNamespace(stdin=stdin, poll=lambda: None)
    return b, stdin


import json  # noqa: E402

b, stdin = bridge_with_fake()
check("a fresh bridge is idle — nothing in flight", b._turn_done.is_set())

b.send("first")
check("send marks a turn in flight", not b._turn_done.is_set())
check("...and wrote exactly the user turn",
      [json.loads(l)["type"] for l in stdin.lines], ["user"])

# the result lands; the turn is over
b._handle({"type": "result", "subtype": "success", "is_error": False})
b.send("second")
check("an idle bridge sends without interrupting",
      [json.loads(l)["type"] for l in stdin.lines], ["user", "user"])

# now the dangerous case: the previous turn never resulted
b, stdin = bridge_with_fake()
b.send("first")
first_turn = b._current


def late_result():
    time.sleep(0.15)
    b._handle({"type": "result", "subtype": "error_during_execution",
               "is_error": True})


threading.Thread(target=late_result, daemon=True).start()
t0 = time.monotonic()
b.send("second")            # must interrupt, wait for the result, then send
took = time.monotonic() - t0
kinds = [json.loads(l)["type"] for l in stdin.lines]
check("send over a live turn goes abort-then-send",
      kinds, ["user", "control_request", "user"])
check("...the abort is the interrupt control request",
      json.loads(stdin.lines[1])["request"]["subtype"], "interrupt")
check("...and it WAITED for the result rather than racing it",
      0.1 < took < 5.0)
check("...the aborted turn is marked interrupted, not failed",
      first_turn.was_interrupted and not first_turn.is_error)


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
