#!/usr/bin/env python3
"""With owner verification on, every road to the model asks who is talking.
Found on main: the ordinary utterance door already ran
`_check_owner`, but two roads in did not — the spoken overrides ("vori,
stop" is decided before any gate) and `_await_continuation` (the utterance
queue's second consumer, which transcribed and MERGED whatever it pulled).
Another voice in the room could cut vori off, or append words to the
owner's request inside the hold window.

  §1  The ordinary door: a stranger's turn never reaches the model and
      leaves a drop row; the owner's does.
  §2  Overrides: a stranger's "vori, stop" does not cut the voice; the
      owner's does; a clip too short to judge abstains (the valve is never
      refused on a guess).
  §3  The continuation window: a stranger's speech is not transcribed or
      merged; the owner's is.
  §4  Degradation: no voiceprint model, or no owner enrolled yet — speech
      is accepted exactly as with verification off, and the session says
      so once, never per turn.

No microphone, no model: the embedding is a stub keyed on the clip.

Run:  uv run scripts/test_owner_gate_all_speech.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-ownergate-all-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

import numpy as np  # noqa: E402

from vori import clock, owner, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes  # noqa: E402  — hermetic mic, per-mic plan T6
_owner_fakes.pin_unkeyed_mic()

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CFG.DROP_LOG = True
CFG.OWNER_PRINT_PATH = os.path.join(_tmp, "owner.json")
CFG.OWNER_VERIFY = True
CFG.OWNER_SHADOW = False
CFG.OWNER_GATE_PRE_ASR = False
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


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(256).astype(np.float32)
    return v / float(np.linalg.norm(v))


OWNER_VEC, STRANGER_VEC = unit(1), unit(2)


def clip(seconds: float, who: str) -> np.ndarray:
    """Positive first sample = the owner, negative = a stranger."""
    a = np.random.default_rng(5).standard_normal(int(SR * seconds)).astype(
        np.float32) * 0.1
    a[0] = 0.5 if who == "owner" else -0.5
    return a


owner.embed = lambda audio, sr: (
    OWNER_VEC if audio[0] > 0 else STRANGER_VEC)
owner.available = lambda: True


def drop_rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def make(transcripts: dict[str, str] | None = None, *, confident=True,
         speaking=False):
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)
    sess._owner.reset() if hasattr(sess._owner, "reset") else None
    if confident:
        sess._owner.install(OWNER_VEC, n=5, loo_median=0.95)
    transcripts = transcripts or {}
    transcribed: list[str] = []

    def transcribe(audio):
        who = "owner" if audio[0] > 0 else "stranger"
        transcribed.append(who)
        return transcripts.get(who, ""), 0.0

    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=transcribe,
        input_level=0.0, echo_floor=0.0, coupled=False, capturing=False,
        mark_alive=lambda: None, quiet_for=99.0, rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    stops: list[int] = []
    sess.mouth = SimpleNamespace(
        muted=False, stop=lambda salvage=False: stops.append(1),
        drop_salvage=lambda: None, is_speaking=speaking,
        delivery_fault=lambda: "", say=lambda text: None,
        play_audio=lambda a: None, first_audio_at=None,
        silent_for=0.0 if speaking else 5.0, has_salvage=False,
        resume=lambda: None,
    )
    sent: list[str] = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._resume_reply = lambda *a, **k: None
    sess._log = lambda line: None
    notes: list[str] = []
    real_event = sess.ui.event
    sess.ui.event = lambda kind, msg, *a, **k: (
        notes.append(msg), real_event(kind, msg, *a, **k))[1]
    return sess, sent, stops, transcribed, notes


def hear(sess, voice, *, during_output=False):
    before = len(drop_rows())
    sess._process_utterance(voice, during_output, clock.now(), (), 0, voice)
    return drop_rows()[before:]


# ---------------------------------------------------------------------------
print("\n\033[1m1. the ordinary door\033[0m")
sess, sent, stops, _, _ = make({"owner": "what time is it",
                                "stranger": "order me a pizza"})
rows = hear(sess, clip(2.0, "stranger"))
check("a stranger's sentence never reaches the model", sent, [])
check("...it leaves a 'not the owner' drop row with the score",
      [r["reason"].startswith("not the owner (") for r in rows], [True])
rows = hear(sess, clip(2.0, "owner"))
check("the owner's sentence does", sent, ["what time is it"])

sess, sent, *_ = make({"stranger": "order me a pizza"}, speaking=True)
hear(sess, clip(2.0, "stranger"), during_output=True)
check("...also while ginu is speaking", sent, [])

# ---------------------------------------------------------------------------
print("\n\033[1m2. spoken overrides\033[0m")
sess, sent, stops, *_ = make({"owner": "ginu stop", "stranger": "ginu stop"})
rows = hear(sess, clip(2.0, "stranger"))
check("a stranger's 'ginu, stop' does not cut the voice", stops, [])
check("...and is logged as refused for not being the owner",
      [r["reason"].startswith("override — not the owner") for r in rows],
      [True])
hear(sess, clip(2.0, "owner"))
check("the owner's 'ginu, stop' still cuts it", stops, [1])
hear(sess, clip(0.5, "stranger"))
check("a clip too short to judge abstains — the valve is not refused on a "
      "guess", stops, [1, 1])

# ---------------------------------------------------------------------------
print("\n\033[1m3. the continuation window\033[0m")
sess, sent, stops, transcribed, _ = make(
    {"owner": "and the weather", "stranger": "buy bitcoin"})
sess._utt_q.put((clip(2.0, "stranger"), False, 0.0, (), 0, clip(2.0, "stranger")))
sess._utt_q.put((clip(2.0, "owner"), False, 0.0, (), 0, clip(2.0, "owner")))
sess._utt_pending = 2
CFG.CONTINUATION_SILENCE_MS = 400
CFG.MAX_CONTINUATION_MS = 2000
before = len(drop_rows())
text, *_ = sess._await_continuation("what is the time", 0.0, clock.now(), 1.0)
check("a stranger's words are not merged into the owner's request",
      text, "what is the time and the weather")
check("...the stranger's clip was never transcribed",
      transcribed, ["owner"])
check("...and the refusal is on disk",
      [r["reason"].startswith("continuation — not the owner")
       for r in drop_rows()[before:]], [True])

# ---------------------------------------------------------------------------
print("\n\033[1m4. degradation: never block all speech\033[0m")
sess, sent, stops, _, notes = make({"stranger": "hello there"}, confident=False)
hear(sess, clip(2.0, "stranger"))
hear(sess, clip(2.0, "stranger"))
check("no voiceprint recorded: speech is accepted as before", len(sent), 2)
check("...and the session says so exactly once",
      sum("no voiceprint is recorded" in n for n in notes), 1)

sess, sent, stops, _, notes = make({"stranger": "hello there"})
owner.embed = lambda audio, sr: None
owner.available = lambda: False
hear(sess, clip(2.0, "stranger"))
hear(sess, clip(2.0, "stranger"))
check("voiceprint model missing: speech is accepted as before", len(sent), 2)
check("...and the session says so exactly once",
      sum("voiceprint model isn't available" in n for n in notes), 1)

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} passed")
sys.exit(1 if failed else 0)
