#!/usr/bin/env python3
"""The output-side twin of the headless-Windows-Server crash
(scripts/test_ears_start_failure.py): the same box's remote log
(`~/.vori/remote-log.jsonl`) shows `Mouth._plain_play_loop` never crashing
— it already caught the open failure — but never backing off either:
`output_open_failed`, device `''`, `error: 'PortAudioError: Error querying
device -1'`, `consecutive` climbing 1 -> 749 in about eleven minutes, one
attempt roughly every 0.6 s, forever. Nothing was wrong with the guard;
nothing bounded it.

This checks the bound:

  - `_run_output_stream` now asks `legacy_audio_index.has_output_device`
    before ever calling `open_output_stream`, so a box that already knows
    it has no default output device never reaches PortAudio's own
    `query_devices(-1)` at all.
  - `_plain_play_loop` retries at `_OUTPUT_OPEN_RETRY_S` for
    `_OUTPUT_OPEN_BOUND` attempts — most device losses are transient — then
    backs off to `_OUTPUT_OPEN_BACKOFF_S`, logged once crossing that line,
    not on every subsequent try.
  - `_backoff_wait` wakes early for `_reopen` (a device-change
    notification, or `reopen_output()`), `_closed`, or a `switch_sink()`
    mode change — backing off never delays noticing a device that comes
    back, or closing the session.

The three constants are monkeypatched to millisecond scale so this proves
the *shape* (bounded, then spaced) in well under a second rather than
waiting out the real 30 s ceiling.

Run:  python scripts/test_mouth_output_backoff.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        import sounddevice as sd

        from vori.config import CFG
        from vori import mouth as mouth_mod
        from vori.mouth import Mouth
        from vori.platform import legacy_audio_index

        real_has_output_device = legacy_audio_index.has_output_device
        real_open_output_stream = legacy_audio_index.open_output_stream
        real_retry_s = mouth_mod._OUTPUT_OPEN_RETRY_S
        real_bound = mouth_mod._OUTPUT_OPEN_BOUND
        real_backoff_s = mouth_mod._OUTPUT_OPEN_BACKOFF_S
        saved_local_audio = CFG.LOCAL_AUDIO

        # -- 1. bounded fast attempts, then a real back-off --------------------
        print("_plain_play_loop(): bounded attempts, then backs off")
        attempts: list[float] = []
        try:
            CFG.LOCAL_AUDIO = True
            mouth_mod._OUTPUT_OPEN_RETRY_S = 0.02
            mouth_mod._OUTPUT_OPEN_BOUND = 3
            # Big relative to the loop's own fixed 0.2s between-attempts
            # settle sleep (mouth.py's `time.sleep(0.2)` after every closed
            # stream, backoff or not) — that fixed cost rides along with
            # both cadences, so the two have to be far enough apart that it
            # can't hide the difference.
            mouth_mod._OUTPUT_OPEN_BACKOFF_S = 1.0
            legacy_audio_index.has_output_device = lambda spec: True

            def _raise_portaudio_error(**kw):
                attempts.append(time.monotonic())
                raise sd.PortAudioError("Error querying device -1")

            legacy_audio_index.open_output_stream = _raise_portaudio_error

            m = Mouth()
            th = threading.Thread(target=m._plain_play_loop, daemon=True)
            th.start()
            # 3 fast attempts (~0.22s apart, including the fixed 0.2s tail)
            # land well inside the first second; the 4th waits out the 1.0s
            # backoff first. 1.8s comfortably fits all four.
            time.sleep(1.8)
            m._closed = True
            th.join(timeout=2.0)

            check("the loop actually exited (no hang left behind)",
                  not th.is_alive())
            check("it tried at least the bounded number of times",
                  len(attempts) >= mouth_mod._OUTPUT_OPEN_BOUND, repr(attempts))
            # The old, unbounded cadence (~0.22s including the fixed tail)
            # run for 1.8s would be ~8 attempts. Bounded-then-backed-off
            # should land well short of that.
            check("...but stayed bounded rather than hot-looping for the "
                  "whole window",
                  len(attempts) <= mouth_mod._OUTPUT_OPEN_BOUND + 2,
                  f"{len(attempts)} attempts in 1.8s: {attempts}")

            check("reached the attempt that crosses into backed-off cadence",
                  len(attempts) > mouth_mod._OUTPUT_OPEN_BOUND, repr(attempts))
            if len(attempts) > mouth_mod._OUTPUT_OPEN_BOUND:
                gaps = [b - a for a, b in zip(attempts, attempts[1:])]
                fast_gaps = gaps[: mouth_mod._OUTPUT_OPEN_BOUND - 1]
                backoff_gap = gaps[mouth_mod._OUTPUT_OPEN_BOUND - 1]
                avg_fast = sum(fast_gaps) / len(fast_gaps)
                check("the fast attempts stayed close to each other",
                      max(fast_gaps) < 0.5, repr(fast_gaps))
                check("the gap after crossing the bound is far larger — "
                      "it backed off rather than continuing at the fast "
                      "cadence",
                      backoff_gap > avg_fast * 3,
                      f"backoff_gap={backoff_gap:.3f}s avg_fast={avg_fast:.3f}s")
        finally:
            legacy_audio_index.has_output_device = real_has_output_device
            legacy_audio_index.open_output_stream = real_open_output_stream
            mouth_mod._OUTPUT_OPEN_RETRY_S = real_retry_s
            mouth_mod._OUTPUT_OPEN_BOUND = real_bound
            mouth_mod._OUTPUT_OPEN_BACKOFF_S = real_backoff_s
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 2. a device-change notification wakes it early, even backed off --
        print("\n_backoff_wait(): a reopen_output() request cuts the wait short")
        m2 = Mouth()
        t0 = time.monotonic()

        def _set_reopen_soon():
            time.sleep(0.05)
            m2._reopen.set()

        threading.Thread(target=_set_reopen_soon, daemon=True).start()
        m2._backoff_wait(5.0)
        elapsed = time.monotonic() - t0
        check("woke on the reopen signal, not after the full backoff",
              elapsed < 1.0, f"elapsed={elapsed:.2f}s")

        # -- 3. the platform already knows there's no output device ----------
        print("\n_run_output_stream(): no default output device, known ahead "
              "of the open")
        output_calls: list[dict] = []
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_output_device = lambda spec: False

            def _record_and_open(**kw):
                output_calls.append(kw)
                raise AssertionError("must not be reached")

            legacy_audio_index.open_output_stream = _record_and_open

            m3 = Mouth()
            raised = None
            try:
                m3._run_output_stream()
            except Exception as exc:  # noqa: BLE001
                raised = exc
            check("refuses without ever calling open_output_stream",
                  output_calls == [], repr(output_calls))
            check("...with a plain, stated reason",
                  isinstance(raised, RuntimeError)
                  and "no default output device" in str(raised), repr(raised))
        finally:
            legacy_audio_index.has_output_device = real_has_output_device
            legacy_audio_index.open_output_stream = real_open_output_stream
            CFG.LOCAL_AUDIO = saved_local_audio

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
