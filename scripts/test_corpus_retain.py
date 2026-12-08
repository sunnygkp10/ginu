#!/usr/bin/env python3
"""The corpus-retention switch: off costs nothing, on writes a pairable clip.

The speech benchmark needs a twenty-clip audio corpus built from real
conversation, not read-aloud fixtures — and it
needs at least three clips with the far end playing, which is exactly the
case a scripted recording session cannot stage. `vori/corpus_retain.py` is
the harvesting mechanism: behind `CFG.CORPUS_RETAIN` (off by default), every
captured segment is written to disk as a wav next to a jsonl row carrying
the id that also lands in whichever decision log (`drop-log.jsonl`,
`addressing-log.jsonl`) already recorded that segment's fate — decision 0035:
bind by minted id, never by filename or timestamp guess.

This file proves, in order:

  §1  The module alone: off writes nothing at all; on writes a wav plus a
      jsonl row carrying the transcript, the endpoint timestamp, the
      far-end-playing flag and the drop verdict; the write happens off the
      calling thread, so `capture()` returns before the wav exists; and the
      size ceiling prunes the oldest clip first.

  §2  Wired into a real `VoiceSession._process_utterance`: off means the
      corpus directory is never created at all; on means a dropped
      utterance's wav and jsonl row share an id with the row `_drop` wrote
      to `drop-log.jsonl`, and an accepted utterance captured while the far
      end was playing (`during_output=True`) records that flag — the echo
      case T0.2 cannot get any other way.

Run:  .venv/bin/python scripts/test_corpus_retain.py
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

from vori import clock, corpus_retain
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


def drain_writer() -> None:
    """The writer is a background thread with a plain queue.Queue — join by
    waiting for it to go idle rather than sleeping a guessed duration."""
    q = corpus_retain._writer._q
    deadline = time.time() + 5.0
    while not q.empty() and time.time() < deadline:
        time.sleep(0.01)
    # ...and let the job actually finish running, not just leave the queue.
    time.sleep(0.05)


def index_rows(base: str) -> list[dict]:
    path = os.path.join(base, "capture-log.jsonl")
    try:
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def wav_files(base: str) -> list[str]:
    found = []
    for root, _dirs, files in os.walk(base):
        found.extend(os.path.join(root, f) for f in files if f.endswith(".wav"))
    return found


CLIP = (np.random.default_rng(7).standard_normal(CFG.SAMPLE_RATE // 2)
        .astype(np.float32) * 0.05)

_before_module = (CFG.CORPUS_RETAIN, CFG.CORPUS_RETAIN_DIR,
                   CFG.CORPUS_RETAIN_MAX_MB, CFG.INCOGNITO)

# ---------------------------------------------------------------------------
# §1 — the module alone
# ---------------------------------------------------------------------------
print("\n\033[1m1. corpus_retain.capture(): off is silent, on is "
      "pairable and off-thread\033[0m")

try:
    tmp1 = tempfile.mkdtemp(prefix="vori-corpus-retain-")
    CFG.CORPUS_RETAIN_DIR = tmp1
    CFG.INCOGNITO = False

    # -- off: nothing happens at all -----------------------------------------
    CFG.CORPUS_RETAIN = False
    corpus_retain.capture(
        CLIP, id="offid00001", text="should not be written", dropped=False,
        reason="accepted", endpoint_ts=123.0, far_end_playing=False)
    drain_writer()
    check("off: no jsonl row, no wav — nothing written at all",
          (index_rows(tmp1), wav_files(tmp1)), ([], []))

    # -- on: a wav, a pairable jsonl row -------------------------------------
    # `endpoint_ts` arrives on the DURATION clock, because the value the
    # session has is `clock.now()`. Handed one two seconds old, exactly as a
    # real endpoint would be.
    endpoint_mono = clock.now() - 2.0
    wall_then = time.time() - 2.0
    CFG.CORPUS_RETAIN = True
    corpus_retain.capture(
        CLIP, id="onid0000001", text="hey vori what's the weather",
        dropped=False, reason="accepted", endpoint_ts=endpoint_mono,
        far_end_playing=True)
    drain_writer()

    rows = index_rows(tmp1)
    check("on: exactly one jsonl row lands", len(rows), 1)
    row = rows[0] if rows else {}
    check("...with the id", row.get("id"), "onid0000001")
    check("...the transcript", row.get("text"), "hey vori what's the weather")
    # This field used to be
    # written through untouched, so it was a monotonic reading sitting beside
    # a `ts` that is the epoch — not comparable with its own row, and reset
    # by every reboot, so clips could not be ordered across sessions.
    check("...the endpoint timestamp, converted to the wall clock so it is "
          "comparable with `ts` in its own row",
          abs((row.get("endpoint_ts") or 0) - wall_then) < 1.0, True)
    check("...and it is NOT the raw monotonic value any more",
          abs((row.get("endpoint_ts") or 0) - endpoint_mono) > 1000, True)
    check("...with the raw duration-clock reading kept as endpoint_mono",
          abs((row.get("endpoint_mono") or 0) - endpoint_mono) < 0.01, True)
    check("...far_end_playing, the echo-clip flag T0.2 needs",
          row.get("far_end_playing"), True)
    check("...and dropped=False for an accepted segment",
          row.get("dropped"), False)

    wavs = wav_files(tmp1)
    check("...and one wav landed under a dated subdirectory", len(wavs), 1)
    check("...named by the id, not a timestamp guess",
          os.path.basename(wavs[0]) if wavs else "", "onid0000001.wav")
    check("...under today's date, not the flat directory root",
          os.path.dirname(wavs[0]) != tmp1 if wavs else False, True)

    # -- incognito silences it even when the flag is on ----------------------
    CFG.INCOGNITO = True
    before = len(index_rows(tmp1))
    corpus_retain.capture(
        CLIP, id="shouldnotexist", text="x", dropped=False, reason="accepted",
        endpoint_ts=0.0, far_end_playing=False)
    drain_writer()
    check("incognito overrides the flag: no new row", len(index_rows(tmp1)),
          before)
    CFG.INCOGNITO = False

    # -- async: capture() returns before the wav exists ----------------------
    import vori.corpus_retain as cr_mod
    real_write = cr_mod._write
    started = threading.Event()
    release = threading.Event()

    def slow_write(*a, **k):
        started.set()
        release.wait(timeout=5.0)
        real_write(*a, **k)

    cr_mod._write = slow_write
    try:
        t0 = time.time()
        corpus_retain.capture(
            CLIP, id="slowid000001", text="still talking", dropped=False,
            reason="accepted", endpoint_ts=1.0, far_end_playing=False)
        call_cost = time.time() - t0
        started.wait(timeout=5.0)
        check("capture() returns before the slow write even starts running",
              call_cost < 0.5, True)
        check("...and the wav genuinely hasn't landed yet",
              any("slowid000001" in w for w in wav_files(tmp1)), False)
    finally:
        release.set()
        cr_mod._write = real_write
    drain_writer()
    check("...then lands once the background write finishes",
          any("slowid000001" in w for w in wav_files(tmp1)), True)

    # -- the size ceiling prunes the oldest first -----------------------------
    tmp2 = tempfile.mkdtemp(prefix="vori-corpus-retain-prune-")
    # `_prune`'s own contract is bytes; the public knob (CORPUS_RETAIN_MAX_MB)
    # is whole MB and is exercised above via `capture()` — this drives
    # `_prune` directly against a small byte budget instead.
    day_dir = os.path.join(tmp2, time.strftime("%Y-%m-%d"))
    os.makedirs(day_dir, exist_ok=True)
    paths = []
    for i in range(4):
        p = os.path.join(day_dir, f"clip{i}.wav")
        with open(p, "wb") as fh:
            fh.write(b"0" * 1000)
        # Distinct, increasing mtimes — clip0 oldest, clip3 newest.
        stamp = time.time() - (4 - i) * 10
        os.utime(p, (stamp, stamp))
        paths.append(p)
    corpus_retain._prune(tmp2, max_bytes=2500)  # room for ~2 of the 4 clips
    survivors = {os.path.basename(p) for p in wav_files(tmp2)}
    check("pruning keeps the ceiling: at most 2 of 4 clips survive",
          len(survivors) <= 2, True)
    check("...and it is the OLDEST that were removed, not the newest",
          "clip3.wav" in survivors and "clip0.wav" not in survivors, True)

finally:
    (CFG.CORPUS_RETAIN, CFG.CORPUS_RETAIN_DIR,
     CFG.CORPUS_RETAIN_MAX_MB, CFG.INCOGNITO) = _before_module


# ---------------------------------------------------------------------------
# §2 — wired into a real session
# ---------------------------------------------------------------------------
print("\n\033[1m2. wired into VoiceSession: paired by id with the drop "
      "log, and the echo case captures far_end_playing\033[0m")

QUIET_TAIL = np.full(CFG.SAMPLE_RATE // 4, 0.0005, dtype=np.float32)
LOUD_VOICE = (np.random.default_rng(11).standard_normal(
    3 * CFG.SAMPLE_RATE).astype(np.float32) * 0.1)


def session(transcripts: list[str]) -> tuple:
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
        muted=False,
        stop=lambda salvage=False: None,
        drop_salvage=lambda: None,
        is_speaking=False,
        delivery_fault=lambda: "",
        say=lambda text: None,
        play_audio=lambda a: None,
        first_audio_at=None,
        silent_for=float("inf"),
        has_salvage=False,
        resume=lambda: None,
    )
    sess._addressing = SimpleNamespace(
        judge=lambda window, text, name=None: addressing_verdict[0])
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._log = lambda line: None
    return sess, sent


addressing_verdict = [None]  # abstain unless a test overrides it

_tmp3 = tempfile.mkdtemp(prefix="vori-corpus-retain-session-")
os.environ["VORI_HOME"] = os.path.join(_tmp3, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp3, "drop-log.jsonl")
CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
os.environ["VORI_ADDRESSING_LOG_PATH"] = os.path.join(_tmp3, "addressing-log.jsonl")
CFG.ADDRESSING_LOG_PATH = os.environ["VORI_ADDRESSING_LOG_PATH"]
CORPUS_DIR = os.path.join(_tmp3, "corpus-capture")
CFG.CORPUS_RETAIN_DIR = CORPUS_DIR


def drop_rows() -> list[dict]:
    try:
        with open(CFG.DROP_LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


_before_session = (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
                    CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS,
                    CFG.CORPUS_RETAIN)
CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO = True, False, False
CFG.TURN_DEBOUNCE_MS = 0
CFG.ADDRESSING = True

try:
    # -- off: the seam is live but the flag is off — nothing lands ----------
    CFG.CORPUS_RETAIN = False
    addressing_verdict[0] = None  # abstain -> accepted
    sess, sent = session(["what's on my calendar today"])
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    drain_writer()
    check("flag off: an ordinary accepted turn still reaches the model",
          sent, ["what's on my calendar today"])
    check("...and the corpus directory was never created",
          os.path.exists(CORPUS_DIR), False)

    CFG.CORPUS_RETAIN = True

    # -- on, dropped: id lands in both drop-log.jsonl and capture-log.jsonl -
    from vori import addressing as addressing_mod
    addressing_verdict[0] = addressing_mod.Verdict(addressed=False, kind="work")
    n_drops = len(drop_rows())
    sess, sent = session(["so then it caches the tokens right"])
    sess._process_utterance(QUIET_TAIL, False, 0.0, (), 0, LOUD_VOICE)
    drain_writer()
    check("on: a not-addressed utterance is still dropped from the model",
          sent, [])
    new_drop_rows = drop_rows()[n_drops:]
    check("...with a drop-log row", bool(new_drop_rows), True)
    drop_capture_id = (new_drop_rows[0].get("capture_id")
                        if new_drop_rows else None)
    check("...carrying a capture_id", bool(drop_capture_id), True)

    clip_rows = index_rows(CORPUS_DIR)
    matching = [r for r in clip_rows if r.get("id") == drop_capture_id]
    check("...that same id has a capture-log.jsonl row", len(matching), 1)
    check("...marked dropped=True", matching[0].get("dropped") if matching
          else None, True)
    check("...and its own wav file exists on disk",
          matching and os.path.exists(matching[0].get("wav", "")), True)

    # -- on, accepted while the far end was playing (the echo case) ---------
    addressing_verdict[0] = None  # abstain -> accepted, so it isn't dropped
    sess, sent = session(["go ahead and merge it"])
    sess._process_utterance(
        LOUD_VOICE, True, 0.0, (), 0, LOUD_VOICE)  # during_output=True
    drain_writer()
    check("accepted despite the far end playing (no echo match on the text)",
          sent, ["go ahead and merge it"])
    accepted_rows = [r for r in index_rows(CORPUS_DIR)
                      if r.get("text") == "go ahead and merge it"]
    check("...captured with far_end_playing=True — the clip T0.2 needs "
          "three of and cannot script",
          bool(accepted_rows) and accepted_rows[0].get("far_end_playing"),
          True)
    check("...and dropped=False", accepted_rows[0].get("dropped")
          if accepted_rows else None, False)

finally:
    (CFG.SEMANTIC_ENDPOINT, CFG.ACK_TONE, CFG.SAVE_AUDIO,
     CFG.TURN_DEBOUNCE_MS, CFG.ADDRESSING, CFG.SPOKEN_ACKS,
     CFG.CORPUS_RETAIN) = _before_session


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
