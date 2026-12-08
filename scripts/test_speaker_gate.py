#!/usr/bin/env python3
"""A stranger's sentence dies at the door; the owner's never does.

docs/input-gating-latency-spec.md §3: the pre-ASR speaker gate — the owner
print asked BEFORE Whisper, so a rejected utterance is never transcribed and
its words never exist anywhere. The failure mode that matters is the other
one, and the spec names it: the owner talking and nothing happening. So the
claims guarded here are mostly about NOT rejecting:

  §1  The policy abstains — accepts — everywhere it cannot actually judge:
      gate off, /owner opened, under the voiced-seconds floor (the
      short-utterance rule: "yes", "stop", "carry on" must never be eaten),
      print still building, embedding unavailable. Only a confident print
      refusing a long-enough clip against the LOOSE gate threshold rejects.

  §2  The ears' half: a rejection cancels the spent chunks, skips the
      handoff entirely, and leaves a row with score and duration — the
      calibration data — but no audio and no words. A gate that crashes
      fails OPEN.

Run:  .venv/bin/python scripts/test_speaker_gate.py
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
# The owner print and drop log below are scratched separately, on CFG,
# but nothing here previously stopped the session itself reading the
# real `~/.vori/pause.json` sentinel at construction.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-speakergate-home-"), "home")

import numpy as np

from vori import owner, ui  # noqa: F401
from vori.config import CFG
from vori.ears import Ears
from vori.session import VoiceSession
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes  # noqa: E402  — hermetic mic, per-mic plan T6
_owner_fakes.pin_unkeyed_mic()

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# a scratch drop log and a scratch owner print — never the real ones
_tmp = tempfile.mkdtemp(prefix="vori-speakergate-")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.OWNER_PRINT_PATH = os.path.join(_tmp, "owner.json")


def rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(256).astype(np.float32)
    return v / float(np.linalg.norm(v))


VOICE = (np.random.default_rng(11).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)

# ---------------------------------------------------------------------------
# §1 — the session's policy: abstain everywhere it can't judge
# ---------------------------------------------------------------------------
print("\n\033[1m1. the policy: only a confident print refuses, and only "
      "on enough voice\033[0m")

sess = VoiceSession(no_ears=True)

OWNER_VEC, STRANGER_VEC = unit(1), unit(2)
_saved_embed = owner.embed

_before = (CFG.OWNER_GATE_PRE_ASR, CFG.OWNER_GATE_MIN_SECONDS,
           CFG.OWNER_GATE_THRESHOLD)
try:
    CFG.OWNER_GATE_PRE_ASR = True
    CFG.OWNER_GATE_MIN_SECONDS = 1.0

    # a confident print built from synthetic unit vectors
    sess._owner.install(OWNER_VEC, n=5, loo_median=0.95)
    owner.embed = lambda audio, sr: OWNER_VEC

    ok, score, why = sess._speaker_gate(VOICE, 3.0)
    check("the owner's own voice passes", ok)
    check("...with the similarity on record", round(score, 2), 1.0)

    owner.embed = lambda audio, sr: STRANGER_VEC
    ok, score, why = sess._speaker_gate(VOICE, 3.0)
    check("a stranger is refused", not ok)
    check("...and named as such", why, "not the owner")
    check("...with a real score to tune from", score < CFG.OWNER_GATE_THRESHOLD)

    # the abstentions — each one must ACCEPT
    ok, _, why = sess._speaker_gate(VOICE, 0.4)
    check("under the voiced floor: accepted — 'yes'/'stop' are never eaten",
          ok and "short" in why)

    recorded = sess._owner
    legacy_path = recorded.path + ".legacy"
    with open(legacy_path, "w") as fh:
        fh.write('{"embedding": %s, "n": 56}' % (OWNER_VEC.tolist(),))
    sess._owner = owner.OwnerPrint(path=legacy_path)
    ok, _, why = sess._speaker_gate(VOICE, 3.0)
    check("a legacy (unguided) print never refuses", ok)
    sess._owner = recorded

    owner.embed = lambda audio, sr: None
    ok, _, why = sess._speaker_gate(VOICE, 3.0)
    check("an embedding that can't be trusted abstains",
          ok and "embedding" in why)
    owner.embed = lambda audio, sr: STRANGER_VEC

    sess._owner_open = True
    ok, _, why = sess._speaker_gate(VOICE, 3.0)
    check("/owner off opens the door to anyone", ok and why == "open")
    sess._owner_open = False

    CFG.OWNER_GATE_PRE_ASR = False
    ok, _, why = sess._speaker_gate(VOICE, 3.0)
    check("gate off: everything passes untouched", ok and why == "open")
    CFG.OWNER_GATE_PRE_ASR = True

    # ------------------------------------------------------------------
    # §2 — the ears' half: rejection means no transcription, and a row
    # ------------------------------------------------------------------
    print("\n\033[1m2. the ears: a rejection skips Whisper and leaves "
          "the tuning row\033[0m")

    cancelled: list = []
    handed: list = []

    def make_ears(gate):
        ears = Ears(on_utterance=lambda *a, **k: handed.append(a),
                    is_output_active=lambda: False, is_busy=lambda: False,
                    speaker_gate=gate, coupled=False)
        ears._drop_chunks = lambda chunks: cancelled.append(list(chunks))
        return ears

    # voiced seconds handed to the gate are measured from VAD frames
    seen: dict = {}

    def spy_gate(voice, voiced_seconds):
        seen["voiced"] = voiced_seconds
        seen["voice"] = voice
        return False, 0.41, "not the owner"

    n = len(rows())
    ears = make_ears(spy_gate)
    frames = int(2.0 * CFG.SAMPLE_RATE / CFG.VAD_FRAME)   # ~2s of voiced audio
    rejected = ears._speaker_rejects(VOICE, frames, ["chunk-future"])
    check("the gate's verdict is honoured", rejected)
    check("...the spent chunks are cancelled", cancelled, [["chunk-future"]])
    check("...voiced seconds, not clip length, reach the gate",
          abs(seen["voiced"] - 2.0) < 0.05)
    check("...and the gate judged the voice buffer", seen["voice"] is VOICE)
    row = rows()[n:]
    check("one row on disk", len(row), 1)
    check("...naming the gate", "speaker gate" in row[0]["reason"])
    check("...with the score and duration the threshold tunes from",
          row[0].get("score") == 0.41
          and abs(row[0].get("voiced_seconds", 0) - seen["voiced"]) < 0.01)
    check("...and NO text and NO audio in it",
          row[0].get("text", "") == "" and "audio" not in row[0])

    # the owner passes through untouched
    ears = make_ears(lambda v, s: (True, 0.92, "owner"))
    check("an accepted voice is not rejected",
          not ears._speaker_rejects(VOICE, frames, []))

    # no gate wired: exactly the old behaviour
    ears = make_ears(None)
    check("no gate wired: nothing changes",
          not ears._speaker_rejects(VOICE, frames, []))

    # a gate that crashes fails OPEN — the session keeps listening
    def broken(voice, voiced_seconds):
        raise RuntimeError("encoder fell over")

    ears = make_ears(broken)
    check("a crashing gate fails open, never deaf",
          not ears._speaker_rejects(VOICE, frames, []))

finally:
    owner.embed = _saved_embed
    (CFG.OWNER_GATE_PRE_ASR, CFG.OWNER_GATE_MIN_SECONDS,
     CFG.OWNER_GATE_THRESHOLD) = _before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
