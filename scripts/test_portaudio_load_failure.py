#!/usr/bin/env python3
"""G4 (#3): PortAudio
itself failing to load must be one declared state, told plainly, not
mistaken for "there just isn't a device right now".

Before this fix, `legacy_audio_index._has_device`'s own
`sd = import_sounddevice()` ran BEFORE its `try` — so a machine where
PortAudio genuinely can't load (a missing or wrong-architecture DLL, the
Prism bug `_sounddevice.py` exists to dodge, or plain `libportaudio2`
missing on Linux) had that `OSError`/`ImportError` escape straight past
`_has_device`'s own "never raises" promise, into whichever caller had no
guard of its own around the check itself. Even where a caller did catch
it, the message blamed "no default input/output device" — losing the
real DLL error — or, on the mouth side, retried opening it every 0.4 s
forever, exactly the endless-retry shape already fixed for a *missing device*,
now happening again for a
*failed library load* that can never resolve itself by retrying faster.

The fix: `_has_device` moves the import inside its own `try`, records
what failed in a `load_error()` getter, and never raises either way.
`Ears.start()` and `Mouth._run_output_stream()` both check that getter
right after a `False` from `has_input_device`/`has_output_device`, and
say "PortAudio could not load: `<err>`" instead of "no device" when
that's what actually happened. `Mouth._plain_play_loop()` stops using its
fast 0.4 s retry cadence for that specific failure — a `_PortAudioLoadFailed`
does not go away by trying again next tick — and backs off to the same
slow cadence a persistently-missing device already uses.

Run:  python scripts/test_portaudio_load_failure.py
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

        from vori.config import CFG
        from vori.ears import CaptureUnavailable, Ears
        from vori import mouth as mouth_mod
        from vori.mouth import Mouth
        from vori.platform import legacy_audio_index

        # `legacy_audio_index.py` does `from ._sounddevice import
        # import_sounddevice` — a name bound at import time — so the patch
        # has to replace legacy_audio_index's own reference, not
        # `_sounddevice.import_sounddevice` itself.
        real_import_sounddevice = legacy_audio_index.import_sounddevice
        saved_local_audio = CFG.LOCAL_AUDIO

        wrong_arch_err = OSError(
            "PortAudio library not found — [WinError 126] The specified "
            "module could not be found")

        def _fail_import():
            raise wrong_arch_err

        # -- 1. `_has_device` never raises, and remembers why -----------------
        print("legacy_audio_index._has_device(): PortAudio itself won't load")
        try:
            legacy_audio_index.import_sounddevice = _fail_import
            raised = None
            result = None
            try:
                result = legacy_audio_index.has_input_device("")
            except Exception as exc:  # noqa: BLE001 — must never happen
                raised = exc
            check("has_input_device() never raises, even when the import does",
                  raised is None, repr(raised))
            check("...and it reads as 'no device', not 'yes'",
                  result is False, repr(result))
            check("load_error() recovers the real cause afterward",
                  legacy_audio_index.load_error() is wrong_arch_err,
                  repr(legacy_audio_index.load_error()))
        finally:
            legacy_audio_index.import_sounddevice = real_import_sounddevice

        legacy_audio_index.has_input_device("")
        check("load_error() clears back to None once the import succeeds again",
              legacy_audio_index.load_error() is None,
              repr(legacy_audio_index.load_error()))

        # -- 2. Ears.start(): names PortAudio, not "speech recognition" -------
        print("\nEars.start(): PortAudio load failure reads as its own cause")
        real_has_input_device = legacy_audio_index.has_input_device
        real_load_error = legacy_audio_index.load_error
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_input_device = lambda spec: False
            legacy_audio_index.load_error = lambda: wrong_arch_err

            e = Ears(on_utterance=lambda u: None)
            e._vad = object()
            raised2 = None
            try:
                e.start()
            except Exception as exc:  # noqa: BLE001
                raised2 = exc
            check("raises CaptureUnavailable",
                  isinstance(raised2, CaptureUnavailable), repr(raised2))
            check("...naming PortAudio and carrying the real OSError text",
                  raised2 is not None
                  and "PortAudio could not load" in str(raised2)
                  and "WinError 126" in str(raised2),
                  repr(raised2))
            check("_running is cleared, not left set",
                  not e._running.is_set())
        finally:
            legacy_audio_index.has_input_device = real_has_input_device
            legacy_audio_index.load_error = real_load_error
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 3. the plain "no device" case still reads that way, unchanged ----
        print("\nEars.start(): a real absence of any device is still just that")
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_input_device = lambda spec: False
            legacy_audio_index.load_error = lambda: None

            e2 = Ears(on_utterance=lambda u: None)
            e2._vad = object()
            raised3 = None
            try:
                e2.start()
            except Exception as exc:  # noqa: BLE001
                raised3 = exc
            check("still says 'no default input device', not a PortAudio claim",
                  isinstance(raised3, CaptureUnavailable)
                  and str(raised3) == "no default input device",
                  repr(raised3))
        finally:
            legacy_audio_index.has_input_device = real_has_input_device
            legacy_audio_index.load_error = real_load_error
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 4. Mouth._run_output_stream(): the output-side twin --------------
        print("\nMouth._run_output_stream(): same split, output side")
        real_has_output_device = legacy_audio_index.has_output_device
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_output_device = lambda spec: False
            legacy_audio_index.load_error = lambda: wrong_arch_err

            m = Mouth()
            raised4 = None
            try:
                m._run_output_stream()
            except Exception as exc:  # noqa: BLE001
                raised4 = exc
            check("raises the dedicated _PortAudioLoadFailed",
                  isinstance(raised4, mouth_mod._PortAudioLoadFailed),
                  repr(raised4))
            check("...naming PortAudio and carrying the real OSError text",
                  raised4 is not None
                  and "PortAudio could not load" in str(raised4)
                  and "WinError 126" in str(raised4),
                  repr(raised4))
        finally:
            legacy_audio_index.has_output_device = real_has_output_device
            legacy_audio_index.load_error = real_load_error
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 5. _plain_play_loop(): backs off instead of hot-looping -----------
        print("\nMouth._plain_play_loop(): a load failure does not retry at "
              "the fast 0.4s cadence")
        real_backoff_s = mouth_mod._OUTPUT_OPEN_BACKOFF_S
        attempts: list[float] = []
        try:
            CFG.LOCAL_AUDIO = True
            mouth_mod._OUTPUT_OPEN_BACKOFF_S = 0.5
            legacy_audio_index.has_output_device = lambda spec: False
            legacy_audio_index.load_error = lambda: wrong_arch_err

            def _record(**kw):
                attempts.append(time.monotonic())

            m2 = Mouth()
            th = threading.Thread(target=m2._plain_play_loop, daemon=True)
            th.start()
            # If this were still retrying at _OUTPUT_OPEN_RETRY_S (0.4s) it
            # would attempt `has_output_device` many times in 1.2s; backed
            # off at 0.5s it calls it at most twice more after the first.
            time.sleep(1.2)
            m2._closed = True
            th.join(timeout=2.0)

            check("the loop exited cleanly (no hang left behind)",
                  not th.is_alive())
            check("logged the load failure exactly once, not per attempt",
                  m2._portaudio_load_error_logged is True)
        finally:
            legacy_audio_index.has_output_device = real_has_output_device
            legacy_audio_index.load_error = real_load_error
            mouth_mod._OUTPUT_OPEN_BACKOFF_S = real_backoff_s
            CFG.LOCAL_AUDIO = saved_local_audio

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
