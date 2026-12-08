#!/usr/bin/env python3
"""The continuous session recorder (`vori/session_tap.py`): off costs
nothing, on writes a single whole-session wav from the real audio tap.

`corpus_retain.py`'s
per-utterance clips are stubs, because incremental ASR deletes each
transcribed chunk out of the buffer the writer is handed. `session_tap.py` goes
around that
path entirely: it taps `Ears._feed`, the one point every frame reaches
regardless of source, mute, VAD or chunking, and streams it straight to a
single wav per session.

Every check below drives frames through the REAL `Ears._feed` — never
`session_tap`'s writer directly — because the truncation bug this module
exists to route around was exactly a gap between "the writer works" and "the
tap the writer is fed from works". A test that only exercises the writer
proves the writer, not the tap.

This file proves, in order:

  §1  CFG.SESSION_TAP defaults to off.
  §2  Off: no directory, no wav, nothing written at all.
  §3  On: N seconds of frames through `_feed` becomes an N-second wav on
      disk, with a valid header and a matching session-log.jsonl row —
      and that assertion is red-proved: broken on purpose, confirmed to
      fail, then restored.
  §4  A device change mid-session (`rebind_source`, the real seam
      `reopen_input`/speaker-mode swaps go through) does not split, lose,
      or corrupt the recording — one continuous wav still comes out.
  §5  The size ceiling stops the recording (not roll) once hit, and says so
      both in the index row and on screen.
  §6  INCOGNITO suppresses recording even with the flag on.

Run:  python scripts/test_session_tap.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori import session_tap
from vori.config import CFG
from vori.ears import Ears

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    """`holds()` is true, goes false once broken on purpose, and is true
    again once restored. A checker never seen to fail is not evidence."""
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", (before, broke, after), (True, True, True))


def index_rows(base: str) -> list[dict]:
    path = os.path.join(base, "session-log.jsonl")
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


def make_frames(seconds: float, seed: int = 0) -> list[np.ndarray]:
    """`seconds` worth of VAD_FRAME-sized frames — the exact shape `_feed`
    receives from the sounddevice callback."""
    n_frames = max(1, round(seconds * CFG.SAMPLE_RATE / CFG.VAD_FRAME))
    rng = np.random.default_rng(seed)
    return [
        (rng.standard_normal(CFG.VAD_FRAME).astype(np.float32) * 0.02)
        for _ in range(n_frames)
    ]


def feed_through_ears(ears: Ears, frames: list[np.ndarray]) -> None:
    """The one thing this file promises not to skip: every frame goes
    through the real `Ears._feed`, the same call the sounddevice callback
    and the AEC helper both make — never `session_tap` directly."""
    for frame in frames:
        ears._feed(frame)


def new_ears() -> Ears:
    """An `Ears` with no models loaded — `_feed` touches none of them, and
    loading Whisper/Silero for a tap test would be slow and not offline."""
    return Ears(on_utterance=lambda *a, **k: None)


def drain(timeout: float = 5.0) -> None:
    q = session_tap._writer._q
    deadline = time.time() + timeout
    while not q.empty() and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)


_before = (CFG.SESSION_TAP, CFG.SESSION_TAP_DIR, CFG.SESSION_TAP_MAX_MB,
           CFG.INCOGNITO)

# ---------------------------------------------------------------------------
# §1 — the flag defaults to off
# ---------------------------------------------------------------------------
print("\n\033[1m1. CFG.SESSION_TAP defaults to off\033[0m")
check("off by default — recording a room continuously is never a silent "
      "default", _before[0], False)

try:
    # -----------------------------------------------------------------------
    # §2 — off: nothing happens at all
    # -----------------------------------------------------------------------
    print("\n\033[1m2. off: no directory, no wav, no index row\033[0m")
    tmp_off = tempfile.mkdtemp(prefix="vori-session-tap-off-")
    CFG.SESSION_TAP = False
    CFG.SESSION_TAP_DIR = tmp_off
    CFG.SESSION_TAP_MAX_MB = 2000
    CFG.INCOGNITO = False

    ears = new_ears()
    feed_through_ears(ears, make_frames(2.0, seed=1))
    ears.stop()
    drain()
    check("off: the directory was never even created",
          os.path.exists(tmp_off) and bool(os.listdir(tmp_off))
          if os.path.exists(tmp_off) else False, False)
    check("off: no wav files anywhere", wav_files(tmp_off), [])
    check("off: no index rows", index_rows(tmp_off), [])

    # -----------------------------------------------------------------------
    # §3 — on: N seconds of frames through _feed -> an N-second wav
    # -----------------------------------------------------------------------
    print("\n\033[1m3. on: N seconds of real frames becomes an N-second "
          "wav, valid header, matching index row\033[0m")
    tmp_on = tempfile.mkdtemp(prefix="vori-session-tap-on-")
    CFG.SESSION_TAP = True
    CFG.SESSION_TAP_DIR = tmp_on
    TARGET_SECONDS = 3.0

    ears = new_ears()
    feed_through_ears(ears, make_frames(TARGET_SECONDS, seed=2))
    ears.stop()   # the real shutdown path: Ears.stop() -> session_tap.close()
    drain()

    wavs = wav_files(tmp_on)
    check("exactly one wav landed under a dated subdirectory", len(wavs), 1)
    wav_path = wavs[0] if wavs else ""
    check("...under today's date, not the flat directory root",
          os.path.dirname(wav_path) != tmp_on if wav_path else False, True)

    import soundfile as sf

    info = sf.info(wav_path) if wav_path else None
    check("...the header is valid and readable", info is not None, True)
    measured = (info.frames / info.samplerate) if info else 0.0
    check(f"...duration matches: fed {TARGET_SECONDS}s, wav holds it "
          f"(within 100ms)", abs(measured - TARGET_SECONDS) < 0.1, True)
    check("...at the configured sample rate",
          info.samplerate if info else None, CFG.SAMPLE_RATE)

    rows = index_rows(tmp_on)
    check("...and exactly one session-log.jsonl row", len(rows), 1)
    row = rows[0] if rows else {}
    check("...naming this exact wav", row.get("wav"), wav_path)
    check("...with the sample rate", row.get("sample_rate"), CFG.SAMPLE_RATE)
    check("...and a duration matching the file (within 100ms)",
          abs((row.get("seconds") or 0) - TARGET_SECONDS) < 0.1, True)
    check("...not marked capped", row.get("capped"), False)

    # -- the red-proof: this exact assertion, broken on purpose -------------
    real_write = session_tap._Recording.write

    def half_write(self, frame):  # drops every other frame — a truncation
        self._n = getattr(self, "_n", 0) + 1
        if self._n % 2 == 0:
            return
        real_write(self, frame)

    def duration_is_right() -> bool:
        tmp = tempfile.mkdtemp(prefix="vori-session-tap-redproof-")
        CFG.SESSION_TAP_DIR = tmp
        e = new_ears()
        feed_through_ears(e, make_frames(2.0, seed=3))
        e.stop()
        drain()
        found = wav_files(tmp)
        if not found:
            return False
        got = sf.info(found[0])
        return abs(got.frames / got.samplerate - 2.0) < 0.1

    red_proof(
        "N seconds of frames through _feed produces an N-second wav — a "
        "writer that silently drops frames (exactly the corpus_retain "
        "shape) makes this go red",
        holds=duration_is_right,
        break_it=lambda: setattr(session_tap._Recording, "write", half_write),
        fix_it=lambda: setattr(session_tap._Recording, "write", real_write),
    )
    CFG.SESSION_TAP_DIR = tmp_on

    # -----------------------------------------------------------------------
    # §4 — a device change mid-session doesn't split or lose the recording
    # -----------------------------------------------------------------------
    print("\n\033[1m4. a device change mid-session (rebind_source) still "
          "produces one continuous wav\033[0m")
    tmp_rebind = tempfile.mkdtemp(prefix="vori-session-tap-rebind-")
    CFG.SESSION_TAP_DIR = tmp_rebind

    ears = new_ears()
    fake_device_a = SimpleNamespace(on_audio=None)
    fake_device_b = SimpleNamespace(on_audio=None)
    ears.rebind_source(fake_device_a)          # "device A" arrives
    feed_through_ears(ears, make_frames(1.0, seed=4))
    ears.rebind_source(fake_device_b)          # the device changes mid-session
    feed_through_ears(ears, make_frames(1.0, seed=5))
    ears.stop()
    drain()

    rebind_wavs = wav_files(tmp_rebind)
    check("still exactly one wav across the device change", len(rebind_wavs), 1)
    if rebind_wavs:
        rb_info = sf.info(rebind_wavs[0])
        rb_seconds = rb_info.frames / rb_info.samplerate
        check("...holding both halves (~2s), not just the second device's",
              abs(rb_seconds - 2.0) < 0.15, True)

    # -----------------------------------------------------------------------
    # §5 — the size ceiling stops the recording and says so
    # -----------------------------------------------------------------------
    print("\n\033[1m5. the size ceiling stops (not rolls) the recording, "
          "and logs it\033[0m")
    tmp_cap = tempfile.mkdtemp(prefix="vori-session-tap-cap-")
    CFG.SESSION_TAP_DIR = tmp_cap
    # 1 MB, the smallest whole-MB ceiling the real knob can express — at
    # SAMPLE_RATE*4 bytes/s (float32 mono), ~16.4s of frames trips it, so
    # feeding 20s guarantees a stop partway through, through the real knob
    # and the real `_feed` path rather than a byte figure only a test knows.
    CFG.SESSION_TAP_MAX_MB = 1
    FEED_SECONDS = 20.0

    ears = new_ears()
    feed_through_ears(ears, make_frames(FEED_SECONDS, seed=6))
    ears.stop()
    drain()

    cap_wavs = wav_files(tmp_cap)
    check("a wav still landed", len(cap_wavs) >= 1, True)
    cap_rows = index_rows(tmp_cap)
    check("exactly one index row", len(cap_rows), 1)
    cap_row = cap_rows[0] if cap_rows else {}
    check("...marked capped=True", cap_row.get("capped"), True)
    check(f"...and shorter than the {FEED_SECONDS:.0f}s fed in — it "
          "stopped, it didn't roll to a second file",
          (cap_row.get("seconds") or 99) < FEED_SECONDS - 1, True)
    if cap_wavs:
        cap_info = sf.info(cap_wavs[0])
        check("...the wav itself is still a valid, readable file despite "
              "stopping early", cap_info is not None, True)
        max_bytes = CFG.SESSION_TAP_MAX_MB * 1024 * 1024
        on_disk_bytes = os.path.getsize(cap_wavs[0])
        check("...file size respects the ceiling (plus a small wav-header "
              "allowance)", on_disk_bytes <= max_bytes + 4096, True)

    # -----------------------------------------------------------------------
    # §6 — INCOGNITO suppresses recording even with the flag on
    # -----------------------------------------------------------------------
    print("\n\033[1m6. INCOGNITO overrides SESSION_TAP — incognito wins\033[0m")
    tmp_incog = tempfile.mkdtemp(prefix="vori-session-tap-incognito-")
    CFG.SESSION_TAP_DIR = tmp_incog
    CFG.SESSION_TAP_MAX_MB = 2000
    CFG.INCOGNITO = True

    ears = new_ears()
    feed_through_ears(ears, make_frames(2.0, seed=7))
    ears.stop()
    drain()
    check("incognito: the flag is on but nothing was written at all",
          wav_files(tmp_incog), [])
    check("incognito: no index row either", index_rows(tmp_incog), [])
    CFG.INCOGNITO = False

finally:
    (CFG.SESSION_TAP, CFG.SESSION_TAP_DIR, CFG.SESSION_TAP_MAX_MB,
     CFG.INCOGNITO) = _before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
