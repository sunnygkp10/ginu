#!/usr/bin/env python3
"""`/recording` — the runtime twin of the launch-only `CORPUS_RETAIN` /
`SESSION_TAP` flags (`vori/session.py`'s `_cmd_recording`).

Both flags used to be launch-flag-only: set them at boot or not at all, and
`SessionTap`'s open wav was only ever closed in `Ears.stop()` at shutdown —
there was no way to start or stop capture from inside a live session, and
turning `SESSION_TAP` off mid-session (by editing `CFG` directly, say) left
its wav open with no valid header until the process finally exited.
`/recording on|off|status` is the command surface for that: `on` arms both
flags, `off` disarms them AND closes whatever tap wav is open — on the
writer thread, so the header is valid straight away — and `status` reports
whether it is on, how many corpus-retain clips this session has captured,
and the tap file currently open (if any). `on <minutes>` arms a timer that
turns itself off exactly as an explicit `off` would; an explicit `off`
before it fires cancels it instead of racing it.

Every check below drives frames through the REAL `Ears._feed` (never
`session_tap` directly) and calls the REAL `corpus_retain.capture()` (never
its writer directly) — the command is only proven right if the caller it
actually flips (`_cmd_recording`) changes what those two already-tested
paths do, not just what `CFG` says.

This file proves, in order:

  §1  on: frames through `_feed` land in a tap wav; off mid-session closes
      it with a valid header whose frame count matches what was fed.
  §2  on-off-on: two separate wav files, not one resumed.
  §3  the command is what `corpus_retain.capture()` sees too: off
      suppresses a real capture call, on allows it, off again suppresses
      the next one — three calls, one row.
  §4  `on <minutes>` turns itself off unattended, closing the tap file the
      same way an explicit `off` does.
  §5  an explicit `off` cancels a pending timer instead of leaving it to
      fire later.
  §6  `status` reports on/off, the clip count, and the open tap path — and
      says so when incognito means nothing is actually landing.

Run:  python scripts/test_recording_toggle.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A real VoiceSession below reads (and can write) VORI_HOME; scratch it before
# any vori import so the run never touches this machine's real ~/.vori.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-recording-toggle-home-")

import numpy as np
import soundfile as sf

from vori import corpus_retain, session_tap, ui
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


def wav_files(base: str) -> list[str]:
    found = []
    for root, _dirs, files in os.walk(base):
        found.extend(os.path.join(root, f) for f in files if f.endswith(".wav"))
    return sorted(found)


def tap_rows(base: str) -> list[dict]:
    path = os.path.join(base, "session-log.jsonl")
    try:
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def corpus_rows(base: str) -> list[dict]:
    path = os.path.join(base, "capture-log.jsonl")
    try:
        with open(path) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


def make_frames(seconds: float, seed: int = 0) -> list[np.ndarray]:
    """`seconds` worth of VAD_FRAME-sized frames — the exact shape `_feed`
    receives from the sounddevice callback."""
    n_frames = max(1, round(seconds * CFG.SAMPLE_RATE / CFG.VAD_FRAME))
    rng = np.random.default_rng(seed)
    return [
        (rng.standard_normal(CFG.VAD_FRAME).astype(np.float32) * 0.02)
        for _ in range(n_frames)
    ]


def feed_through_ears(sess: VoiceSession, frames: list[np.ndarray]) -> None:
    for frame in frames:
        sess.ears._feed(frame)


def drain_tap(timeout: float = 5.0) -> None:
    q = session_tap._writer._q
    deadline = time.time() + timeout
    while not q.empty() and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)


def drain_corpus(timeout: float = 5.0) -> None:
    q = corpus_retain._writer._q
    deadline = time.time() + timeout
    while not q.empty() and time.time() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)


REAL_VORI_HOME = os.path.realpath(os.path.expanduser("~/.vori"))


def _refuse_real_home(label: str, path: str) -> None:
    """A run armed `CFG.CORPUS_RETAIN` (via `/recording on`)
    in §1 before ever pointing `CORPUS_RETAIN_DIR` away from its real
    default, and left canned test phrases sitting in the real
    `capture-log.jsonl`. Every place this file points `CFG.CORPUS_RETAIN_DIR`
    or `CFG.SESSION_TAP_DIR` at anything goes through this guard first, so
    that mistake fails loudly instead of writing quietly.
    """
    resolved = os.path.realpath(os.path.expanduser(path))
    if resolved == REAL_VORI_HOME or resolved.startswith(
            REAL_VORI_HOME + os.sep):
        raise AssertionError(
            f"refusing to run: {label} ({path!r}) resolves under the real "
            f"{REAL_VORI_HOME} — point it at a temp dir first")


def set_tap_dir(path: str) -> None:
    _refuse_real_home("CFG.SESSION_TAP_DIR", path)
    CFG.SESSION_TAP_DIR = path


def set_corpus_dir(path: str) -> None:
    _refuse_real_home("CFG.CORPUS_RETAIN_DIR", path)
    CFG.CORPUS_RETAIN_DIR = path


def new_session() -> tuple[VoiceSession, list[str]]:
    """A `VoiceSession` with no audio hardware (`no_ears=True`, the same
    knob `test_corpus_retain.py` uses) and a REAL `Ears` wired in — `_feed`
    touches no model, so this is fast and offline, same as
    `test_session_tap.py`'s own `new_ears()`.

    `ui.event` is captured into the returned list instead of only printing,
    so `status`'s wording can be asserted on directly.
    """
    sess = VoiceSession(no_ears=True)
    sess.ears = Ears(on_utterance=lambda *a, **k: None)
    printed: list[str] = []
    sess.ui.event = (
        lambda kind, text, level=ui.NORMAL, status=None: printed.append(text))
    return sess, printed


CLIP = (np.random.default_rng(9).standard_normal(CFG.SAMPLE_RATE // 2)
        .astype(np.float32) * 0.05)

_before = (CFG.CORPUS_RETAIN, CFG.CORPUS_RETAIN_DIR, CFG.CORPUS_RETAIN_MAX_MB,
           CFG.SESSION_TAP, CFG.SESSION_TAP_DIR, CFG.SESSION_TAP_MAX_MB,
           CFG.INCOGNITO)

try:
    CFG.INCOGNITO = False
    CFG.CORPUS_RETAIN = False
    CFG.SESSION_TAP = False
    # Both dirs are pointed at temp dirs BEFORE anything below can arm
    # CFG.CORPUS_RETAIN — §1 and §2 never touch CORPUS_RETAIN_DIR of their
    # own accord, and used to leave it at its real ~/.vori default for the
    # whole time /recording was armed on. This base dir is what closes that
    # window; sections below still point each flag at its own tmpN when a
    # section cares about its own files, but neither flag is ever armed
    # against anything but a temp dir.
    _base_tmp = tempfile.mkdtemp(prefix="vori-recording-toggle-base-")
    set_corpus_dir(_base_tmp)
    set_tap_dir(_base_tmp)

    # -------------------------------------------------------------------
    # §1 — on: frames land; off mid-session closes with a valid header
    # -------------------------------------------------------------------
    print("\n\033[1m1. /recording on feeds a tap wav; /recording off closes "
          "it mid-session with a valid header\033[0m")
    tmp1 = tempfile.mkdtemp(prefix="vori-recording-basic-")
    set_tap_dir(tmp1)
    CFG.SESSION_TAP_MAX_MB = 2000

    sess, printed = new_session()
    check("starts off", (CFG.CORPUS_RETAIN, CFG.SESSION_TAP), (False, False))

    sess._cmd_recording("on")
    check("/recording on arms CORPUS_RETAIN", CFG.CORPUS_RETAIN, True)
    check("...and SESSION_TAP", CFG.SESSION_TAP, True)

    frames = make_frames(2.0, seed=1)
    feed_through_ears(sess, frames)
    expected_frames = sum(len(f) for f in frames)

    sess._cmd_recording("off")   # closes synchronously (SessionTap.close())
    check("/recording off disarms CORPUS_RETAIN", CFG.CORPUS_RETAIN, False)
    check("...and SESSION_TAP", CFG.SESSION_TAP, False)

    wavs = wav_files(tmp1)
    check("exactly one wav landed", len(wavs), 1)
    info = sf.info(wavs[0]) if wavs else None
    check("...header frame count matches frames actually written",
          info.frames if info else None, expected_frames)
    rows = tap_rows(tmp1)
    check("...and one session-log row, not capped",
          (len(rows), rows[0].get("capped") if rows else None), (1, False))

    # -------------------------------------------------------------------
    # §2 — on-off-on: two files, not one resumed
    # -------------------------------------------------------------------
    print("\n\033[1m2. on-off-on yields two separate wav files\033[0m")
    tmp2 = tempfile.mkdtemp(prefix="vori-recording-twofiles-")
    set_tap_dir(tmp2)

    sess._cmd_recording("on")
    feed_through_ears(sess, make_frames(0.5, seed=2))
    sess._cmd_recording("off")
    first = wav_files(tmp2)
    check("first cycle: one wav", len(first), 1)

    # the wav name only carries second resolution — space the two cycles
    # out so the second gets its own filename instead of colliding.
    time.sleep(1.1)

    sess._cmd_recording("on")
    check("on again after off starts fresh rather than refusing",
          CFG.SESSION_TAP, True)
    feed_through_ears(sess, make_frames(0.5, seed=3))
    sess._cmd_recording("off")
    second = wav_files(tmp2)
    check("second cycle: two wavs total", len(second), 2)
    check("...and they are different files, not one appended to",
          len(set(second)), 2)

    # -------------------------------------------------------------------
    # §3 — the command is what corpus_retain.capture() sees too
    # -------------------------------------------------------------------
    print("\n\033[1m3. the command path — not a direct CFG poke — is what "
          "corpus_retain.capture() honours\033[0m")
    tmp3 = tempfile.mkdtemp(prefix="vori-recording-corpus-")
    set_corpus_dir(tmp3)
    CFG.CORPUS_RETAIN_MAX_MB = 2000

    sess._cmd_recording("off")   # explicit: start from a known-off state
    corpus_retain.capture(
        CLIP, id="before-on", text="x", dropped=False, reason="accepted",
        endpoint_ts=0.0, far_end_playing=False)
    drain_corpus()
    check("off: a real capture() call writes nothing", corpus_rows(tmp3), [])

    sess._cmd_recording("on")
    corpus_retain.capture(
        CLIP, id="while-on", text="x", dropped=False, reason="accepted",
        endpoint_ts=0.0, far_end_playing=False)
    drain_corpus()
    rows = corpus_rows(tmp3)
    check("on: the same call now lands", len(rows), 1)
    check("...with the right id", rows[0].get("id") if rows else None,
          "while-on")

    sess._cmd_recording("off")
    corpus_retain.capture(
        CLIP, id="after-off", text="x", dropped=False, reason="accepted",
        endpoint_ts=0.0, far_end_playing=False)
    drain_corpus()
    check("off again: still just the one row from while it was on",
          len(corpus_rows(tmp3)), 1)

    # -------------------------------------------------------------------
    # §4 — a duration turns recording off unattended
    # -------------------------------------------------------------------
    print("\n\033[1m4. /recording on <minutes> turns itself off, closing "
          "the tap the same way an explicit off does\033[0m")
    tmp4 = tempfile.mkdtemp(prefix="vori-recording-timer-")
    set_tap_dir(tmp4)

    sess._cmd_recording("on 0.008")   # 0.008 * 60 = 0.48s
    check("armed with a timer", sess._recording_timer is not None, True)
    frames4 = make_frames(0.2, seed=4)
    feed_through_ears(sess, frames4)
    expected4 = sum(len(f) for f in frames4)

    deadline = time.time() + 3.0
    while CFG.SESSION_TAP and time.time() < deadline:
        time.sleep(0.02)
    check("the timer turned SESSION_TAP off on its own", CFG.SESSION_TAP,
          False)
    check("...and CORPUS_RETAIN too", CFG.CORPUS_RETAIN, False)
    check("...and cleared its own handle", sess._recording_timer, None)

    wavs4 = wav_files(tmp4)
    check("the tap file the timer closed exists", len(wavs4), 1)
    info4 = sf.info(wavs4[0]) if wavs4 else None
    check("...with a valid header matching what was fed before it fired",
          info4.frames if info4 else None, expected4)

    # -------------------------------------------------------------------
    # §5 — an explicit off cancels a pending timer instead of racing it
    # -------------------------------------------------------------------
    print("\n\033[1m5. an explicit /recording off cancels the timer\033[0m")
    tmp5 = tempfile.mkdtemp(prefix="vori-recording-cancel-")
    set_tap_dir(tmp5)

    sess._cmd_recording("on 5")   # long enough it would never fire in-test
    timer_obj = sess._recording_timer
    check("a timer is running", timer_obj.is_alive() if timer_obj else False,
          True)

    sess._cmd_recording("off")
    time.sleep(0.1)
    check("off cancelled it — the old timer handle is dead",
          timer_obj.is_alive(), False)
    check("...and the session holds no timer any more",
          sess._recording_timer, None)
    check("...flags are off", (CFG.CORPUS_RETAIN, CFG.SESSION_TAP),
          (False, False))

    # -------------------------------------------------------------------
    # §6 — status: on/off, clip count, tap path, and incognito's veto
    # -------------------------------------------------------------------
    print("\n\033[1m6. /recording status reports on/off, the clip count, "
          "the tap path, and incognito overriding both\033[0m")
    tmp6 = tempfile.mkdtemp(prefix="vori-recording-status-")
    set_tap_dir(tmp6)
    set_corpus_dir(tmp6)

    sess, printed = new_session()
    sess._cmd_recording("on")
    feed_through_ears(sess, make_frames(0.3, seed=5))
    drain_tap()
    sess._note_capture(CLIP)
    sess._note_capture(CLIP)

    printed.clear()
    sess._cmd_recording("status")
    joined = "\n".join(printed)
    check("status says it's on", "on" in joined, True)
    check("status counts the clips this session", "2 clip" in joined, True)
    live_path = sess.ears._session_tap.current_path()
    check("a tap file is actually open while on", bool(live_path), True)
    check("...and status names it", (live_path in joined) if live_path
          else False, True)

    sess._cmd_recording("off")

    CFG.INCOGNITO = True
    sess._cmd_recording("on")
    feed_through_ears(sess, make_frames(0.3, seed=6))
    drain_tap()
    check("incognito wins: no new wav appears even with recording armed",
          len(wav_files(tmp6)), 1)   # only the one from before incognito

    printed.clear()
    sess._cmd_recording("status")
    joined = "\n".join(printed)
    check("status says incognito is why nothing is landing",
          "incognito" in joined.lower(), True)
    sess._cmd_recording("off")
    CFG.INCOGNITO = False

finally:
    (CFG.CORPUS_RETAIN, CFG.CORPUS_RETAIN_DIR, CFG.CORPUS_RETAIN_MAX_MB,
     CFG.SESSION_TAP, CFG.SESSION_TAP_DIR, CFG.SESSION_TAP_MAX_MB,
     CFG.INCOGNITO) = _before


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
