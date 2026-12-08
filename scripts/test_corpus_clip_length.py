#!/usr/bin/env python3
"""The corpus clip is the whole utterance — asserted at the CALLER.
This feature harvested 218 clips. The median one
was 0.25 seconds long. One carried a 284-character transcript in a quarter
second of audio. Nothing on disk disagreed with itself: `seconds` in the
session's own transcript was honest, the jsonl row was well-formed, the wav
existed — it was simply almost empty. A curator reading the log would have
seen a healthy corpus.

`scripts/test_corpus_retain.py` was green throughout, and it was right to
be: it calls `corpus_retain.capture()` directly with buffers it builds
itself, so it proves the writer — the queue hand-off, the jsonl row, the
prune — and the writer was never wrong. It was asked to write 4000 samples
and it wrote 4000 samples. What nothing tested was what the live call site
PASSES, and the live call site was passing `audio`: the buffer incremental
ASR eats as it goes, which on any chunked turn is the closing pause and
nothing else. `_on_utterance`'s own docstring had said so since August.

Hence this file, and its one rule: **assert on the audio, not on the call.**
Every check below drives the real `Ears._listen_loop` over real frames, lets
it hand the utterance to a real `VoiceSession`, and then measures the wav
that lands on disk. A test that asserted `capture()` was called would have
passed while the corpus was being destroyed.

  §1  A chunked turn — two `_submit_chunk` cuts inside one utterance — is
      written to disk at its full length, not at the length of its closing
      pause. The stub buffer is measured in the same run, so the ratio the
      bug had is visible in the output rather than asserted in the abstract.
  §2  A turn the accumulator MERGED carries every segment. `_await_
      continuation` merges a second utterance's words and seconds; it used
      to drop its audio.
  §3  The memory ceiling is real, and a clip that hits it says `capped` in
      its own row. Silent shortness is the bug; a second silent shortness
      would be the bug again.
  §4  An abandoned utterance's audio does not ride into the next clip.
  §5  Flags off costs nothing: no buffer, no parameter, no directory.

Run:  python scripts/test_corpus_clip_length.py

Red-proof:  VORI_CORPUS_OLD_WIRING=1 python scripts/test_corpus_clip_length.py
      restores the pre-fix wiring at the capture site — the session passes
      `audio` again, exactly as it did on the 22nd — and §1-§3 go red. If
      that run passes, this file is not testing what it claims to.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori import corpus_retain
from vori.config import CFG
from vori.ears import Ears
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

OLD_WIRING = os.environ.get("VORI_CORPUS_OLD_WIRING") == "1"


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def note(line: str) -> None:
    print(f"      \033[2m{line}\033[0m")


def rms(a) -> float:
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


# ---------------------------------------------------------------------------
# scratch everything: this suite must never read or write the real store
# ---------------------------------------------------------------------------
_tmp = tempfile.mkdtemp(prefix="vori-corpus-clip-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
CORPUS_DIR = os.path.join(_tmp, "corpus-capture")
CFG.CORPUS_RETAIN_DIR = CORPUS_DIR
CFG.ADDRESSING = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.INCOGNITO = False
CFG.SEMANTIC_ENDPOINT = False
CFG.TURN_DEBOUNCE_MS = 0

if OLD_WIRING:
    # The wiring as it shipped: the capture sites read `audio`, the buffer
    # Whisper was handed, and never knew a whole-utterance buffer existed.
    # Patched at the session's chooser rather than in `Ears`, so the ears
    # still build the buffer and the ONLY thing restored is the mistake.
    print("\n\033[33m  VORI_CORPUS_OLD_WIRING=1 — the capture site reads "
          "`audio` again. §1-§3 are expected to FAIL.\033[0m")
    VoiceSession._capture_clip = staticmethod(
        lambda ctx: (None, False) if ctx is None else (ctx.get("audio"), False))


# ---------------------------------------------------------------------------
# the frame stream, and the shape of a chunked turn
# ---------------------------------------------------------------------------
_rng = np.random.default_rng(7)


def tone(level: float) -> np.ndarray:
    x = _rng.standard_normal(CFG.VAD_FRAME).astype(np.float32)
    return (x / float(np.sqrt(np.mean(x ** 2))) * level).astype(np.float32)


QUIET, VOICED = tone(0.002), tone(0.12)
# The VAD, stubbed by level: the real silero model would make this test about
# silero. `_speech_prob` is the only thing replaced.
BY_RMS = {round(0.002, 6): 0.02, round(0.12, 6): 0.95}

FRAME_S = CFG.VAD_FRAME / CFG.SAMPLE_RATE
CHUNK_MIN = CFG.frames_for_ms(CFG.ASR_CHUNK_MIN_MS)
CHUNK_GAP = CFG.frames_for_ms(CFG.ASR_CHUNK_GAP_MS)
PREROLL = CFG.frames_for_ms(CFG.PREROLL_MS)

# Three bursts separated by two pauses, each pause long enough to fire a
# chunk cut (>= ASR_CHUNK_GAP_MS) and short enough that the end-of-turn floor
# does not close on it. Each burst clears ASR_CHUNK_MIN_MS on its own, which
# is what the cut needs behind it AFTER the previous cut deleted everything
# before it. Then a hold the floor can close on.
BURST = CHUNK_MIN + 20
GAP = CHUNK_GAP + 4
HOLD = CFG.frames_for_ms(4000)
# First voiced frame to last voiced frame: what a person would call "how long
# the user talked for", and the number every clip below is measured against.
SPOKEN_FRAMES = 3 * BURST + 2 * GAP
SPOKEN_S = SPOKEN_FRAMES * FRAME_S


def chunked_turn() -> list[np.ndarray]:
    return ([QUIET] * 60
            + [VOICED] * BURST + [QUIET] * GAP
            + [VOICED] * BURST + [QUIET] * GAP
            + [VOICED] * BURST + [QUIET] * HOLD)


def short_turn() -> list[np.ndarray]:
    """Under ASR_CHUNK_MIN_MS of speech — never chunked, never truncated.

    This is the shape that WAS captured correctly all along, which is why
    the corpus failed silently instead of loudly.
    """
    return ([QUIET] * 20 + [VOICED] * (CHUNK_MIN // 2) + [QUIET] * HOLD)


def drive(script: list[np.ndarray], on_utterance, ears: Ears | None = None,
          ) -> tuple[Ears, list[int]]:
    """Run the REAL listen loop over `script` and return the ears and the
    lengths of every chunk incremental ASR cut out of the turn."""
    cuts: list[int] = []
    if ears is None:
        ears = Ears(on_utterance=on_utterance, is_output_active=lambda: False,
                    is_busy=lambda: False, coupled=False)
        ears._speech_prob = lambda f: BY_RMS.get(round(rms(f), 6), 0.0)
        ears.transcribe = lambda audio: ("", 0.0)
    ears.on_utterance = on_utterance
    # Stubbed so no Whisper runs — the cut still happens, `captured` is still
    # deleted out from under the old buffer, and that is the whole mechanism.
    ears._submit_chunk = lambda a: cuts.append(len(a))
    stream = iter(script)
    ears._next_frame = lambda: next(stream, None)
    ears._running.set()
    t = threading.Thread(target=ears._listen_loop, daemon=True)
    t.start()
    t.join(timeout=30)
    ears._running.clear()
    return ears, cuts


# ---------------------------------------------------------------------------
# the session the ears hand to
# ---------------------------------------------------------------------------
def session(transcripts: list[str]) -> VoiceSession:
    feed = list(transcripts)
    sess = VoiceSession(no_ears=True)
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
    sess.mouth = SimpleNamespace(
        muted=False, stop=lambda salvage=False: None,
        drop_salvage=lambda: None, is_speaking=False,
        delivery_fault=lambda: "", say=lambda text: None,
        play_audio=lambda a: None, first_audio_at=None,
        silent_for=float("inf"), has_salvage=False, resume=lambda: None,
    )
    sess._addressing = SimpleNamespace(judge=lambda *a, **k: None)
    sess._send_turn = lambda text, *a, **k: None
    sess._log = lambda line: None
    return sess


def drain_writer() -> None:
    q = corpus_retain._writer._q
    deadline = time.time() + 5.0
    while not q.empty() and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)


def rows() -> list[dict]:
    path = os.path.join(CORPUS_DIR, "capture-log.jsonl")
    try:
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def clip_seconds(row: dict) -> float:
    """Measured off the wav on disk, not off the row that describes it.

    Deliberately not `row["seconds"]`: that field is computed from the same
    buffer the wav is written from, so it would agree with a stub exactly as
    cheerfully as with a whole utterance.
    """
    import soundfile as sf

    info = sf.info(row["wav"])
    return info.frames / info.samplerate


def capture_turn(sess: VoiceSession, script: list[np.ndarray],
                 ears: Ears | None = None) -> dict:
    """Ears → `_on_utterance` → the queue → `_process_utterance` → disk.

    The whole seam in one call, run synchronously. The queue tuple is part of
    the path on purpose: a parameter dropped between `_on_utterance` and
    `_process_utterance` is exactly the class of wiring bug this file exists
    for, and it is invisible to anything that calls `_process_utterance`
    directly.
    """
    before = len(rows())
    ears, cuts = drive(script, sess._on_utterance, ears=ears)
    item = sess._utt_q.get(timeout=5.0)
    sess._process_utterance(*item)
    drain_writer()
    new = rows()[before:]
    return {"ears": ears, "cuts": cuts, "item": item,
            "row": new[-1] if new else None, "rows": new}


# ---------------------------------------------------------------------------
# §1 — a chunked turn lands on disk whole
# ---------------------------------------------------------------------------
print("\n\033[1m1. a chunked turn is written at its full length, not at the "
      "length of its closing pause\033[0m")

CFG.CORPUS_RETAIN = True
sess = session(["can you basically check if our recording is happening"])
r1 = capture_turn(sess, chunked_turn())

# The precondition. Without two cuts this file proves nothing at all, so it
# is asserted rather than assumed — a config change that turned incremental
# ASR off would otherwise make every check below pass for the wrong reason.
check("incremental ASR cut this turn at least twice — the precondition",
      len(r1["cuts"]) >= 2, True)

stub = r1["item"][0]
stub_s = len(stub) / CFG.SAMPLE_RATE
note(f"the user talked for {SPOKEN_S:.2f}s; "
     f"the buffer Whisper is handed is {stub_s:.2f}s "
     f"({100 * stub_s / SPOKEN_S:.1f}% of it)")

# The bug, still true and still measured: `audio` really is the closing
# pause. It has to stay true — the fix adds a buffer, it does not change
# what Whisper reads.
check("the buffer handed to Whisper is still the stub it always was",
      stub_s <= 0.30, True)

check("a capture-log row landed for this turn", r1["row"] is not None, True)
clip_s = clip_seconds(r1["row"]) if r1["row"] else 0.0
note(f"the wav on disk is {clip_s:.2f}s "
     f"({100 * clip_s / SPOKEN_S:.1f}% of what the user said)")

# THE assertion this whole file exists for. Measured on the wav, against how
# long the user actually talked for — not against what `capture()` was handed, and
# not against whether it was called.
check("the wav on disk holds ALL of the speech, not the closing pause",
      clip_s >= SPOKEN_S, True)
# The other side of it: this clip is this utterance and not a buffer that
# has been accumulating since the session started.
check("...and no more than this one utterance — preroll and the closing "
      "hold, nothing older",
      clip_s <= SPOKEN_S + (PREROLL + HOLD) * FRAME_S, True)
check("...and it is not capped: a 9-second turn is nowhere near the ceiling",
      r1["row"].get("capped") if r1["row"] else None, False)
check("...with the transcript still attached to it",
      (r1["row"] or {}).get("text"),
      "can you basically check if our recording is happening")

# The shape that always worked, kept in the file so a regression that breaks
# short clips cannot hide behind §1 passing.
sess = session(["yeah go ahead"])
r_short = capture_turn(sess, short_turn())
check("a SHORT turn — never chunked — is still captured whole",
      clip_seconds(r_short["row"]) >= (CHUNK_MIN // 2) * FRAME_S
      if r_short["row"] else False, True)


# ---------------------------------------------------------------------------
# §2 — a merged turn carries every segment
# ---------------------------------------------------------------------------
print("\n\033[1m2. a turn the accumulator merged carries every segment's "
      "audio, not just the first\033[0m")

CFG.TURN_DEBOUNCE_MS = 600
try:
    sess = session(["so then it caches the tokens", "and reuses them after"])
    before = len(rows())
    # Two whole utterances through the real listen loop, both queued, before
    # either is processed — which is precisely the state `_await_continuation`
    # exists to drain.
    ears, cuts_a = drive(chunked_turn(), sess._on_utterance)
    _ears, cuts_b = drive(chunked_turn(), sess._on_utterance, ears=ears)
    check("both turns reached the queue", sess._utt_q.qsize(), 2)
    first = sess._utt_q.get(timeout=5.0)
    sess._process_utterance(*first)
    drain_writer()
    merged = rows()[before:]
    check("the merged turn wrote exactly one clip, not two",
          len(merged), 1)
    merged_s = clip_seconds(merged[-1]) if merged else 0.0
    note(f"two {SPOKEN_S:.2f}s turns merged into one clip of "
         f"{merged_s:.2f}s")
    check("...and that clip holds BOTH segments' speech",
          merged_s >= 2 * SPOKEN_S, True)
    check("...under the merged transcript, which is what claims both",
          (merged[-1] or {}).get("text") if merged else None,
          "so then it caches the tokens and reuses them after")
finally:
    CFG.TURN_DEBOUNCE_MS = 0


# ---------------------------------------------------------------------------
# §3 — the ceiling is real, and it announces itself
# ---------------------------------------------------------------------------
print("\n\033[1m3. the memory ceiling bounds one clip — and a clip that "
      "hits it SAYS it is short\033[0m")

_cap_before = CFG.CORPUS_RETAIN_MAX_MS
CFG.CORPUS_RETAIN_MAX_MS = 1000
try:
    sess = session(["this one runs past the ceiling"])
    r3 = capture_turn(sess, chunked_turn())
    capped_s = clip_seconds(r3["row"]) if r3["row"] else 0.0
    note(f"ceiling 1.00s; the clip is {capped_s:.2f}s of a "
         f"{SPOKEN_S:.2f}s turn")
    check("the clip stops at the ceiling instead of holding 9 seconds of "
          "float32", capped_s <= 1.05, True)
    check("...and it really did fill up to the ceiling", capped_s >= 0.95,
          True)
    # The whole point. A short clip is acceptable; a short clip that does not
    # know it is short is the bug that cost a night of recording.
    check("...and its row says capped=True, so a curator reading `seconds` "
          "knows the speaker is not why it is short",
          (r3["row"] or {}).get("capped"), True)
finally:
    CFG.CORPUS_RETAIN_MAX_MS = _cap_before


# ---------------------------------------------------------------------------
# §4 — an abandoned utterance does not ride into the next clip
# ---------------------------------------------------------------------------
print("\n\033[1m4. an utterance abandoned mid-sentence leaves nothing "
      "behind for the next one\033[0m")

sess = session(["only the second one"])
# A stream that dies mid-speech: no closing hold, so the turn never ends and
# `_listen_loop` takes the `_reset_chunks` exit.
cut_off = [QUIET] * 20 + [VOICED] * (3 * BURST)
ears, _cuts = drive(cut_off, sess._on_utterance)
check("the abandoned turn never reached the session at all",
      sess._utt_q.qsize(), 0)
check("...and the ears are holding no audio for it",
      (len(ears._retain), ears._retain_on), (0, False))

r4 = capture_turn(sess, short_turn(), ears=ears)
leaked_s = clip_seconds(r4["row"]) if r4["row"] else 0.0
note(f"the abandoned turn was {3 * BURST * FRAME_S:.2f}s; the next clip is "
     f"{leaked_s:.2f}s")
check("the next clip is the next utterance only — the abandoned speech is "
      "not glued to the front of it",
      leaked_s < 3 * BURST * FRAME_S, True)


# ---------------------------------------------------------------------------
# §5 — off costs nothing
# ---------------------------------------------------------------------------
print("\n\033[1m5. both recording flags off: no buffer, no parameter, no "
      "directory\033[0m")

_off_dir = os.path.join(_tmp, "never-created")
CFG.CORPUS_RETAIN = False
CFG.SAVE_AUDIO = False
_dir_before = CFG.CORPUS_RETAIN_DIR
CFG.CORPUS_RETAIN_DIR = _off_dir
try:
    sess = session(["nothing should be recorded here"])
    ears, cuts = drive(chunked_turn(), sess._on_utterance)
    item = sess._utt_q.get(timeout=5.0)
    # Asked of a freshly opened buffer rather than of `ears._retain` after
    # the turn: end-of-turn clears that either way, so reading it here would
    # pass whether the gate works or not. This opens one and feeds it.
    ears._retain_begin([QUIET, QUIET, QUIET])
    check("the ears decline to accumulate at all with both flags off",
          (len(ears._retain), ears._retain_n, ears._retain_on), (0, 0, False))
    check("...and handed the session no retain buffer", item[7], None)
    sess._process_utterance(*item)
    drain_writer()
    check("...and the corpus directory was never created",
          os.path.exists(_off_dir), False)
finally:
    CFG.CORPUS_RETAIN_DIR = _dir_before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
if OLD_WIRING:
    print("  \033[33m(old wiring: failures above are the proof, not a "
          "regression)\033[0m")
sys.exit(0 if all(_results) else 1)
