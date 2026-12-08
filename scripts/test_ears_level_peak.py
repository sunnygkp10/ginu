#!/usr/bin/env python3
"""Ears keeps a peak level for the device-picker mic meter (plan B9).

No audio hardware: `Ears` is constructed bare and `_feed` gets synthetic frames.

Run:  python scripts/test_ears_level_peak.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    import numpy as np
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.ears import Ears

        def frame(v: float) -> np.ndarray:
            return np.full(512, v, dtype=np.float32)

        e = Ears(on_utterance=lambda *a, **k: None)
        loud, quiet = frame(0.5), frame(0.01)
        e._feed(loud)
        e._feed(quiet)
        e._feed(quiet)
        rms_loud = Ears._rms(loud)
        p = e.take_level_peak()
        check("peak is the loud frame's RMS", abs(p - rms_loud) < 1e-6, f"{p}")
        check("second take is 0.0", e.take_level_peak() == 0.0)
        check("input_level is still the last frame's RMS",
              abs(e.input_level - Ears._rms(quiet)) < 1e-6, f"{e.input_level}")

        e._feed(np.zeros(0, dtype=np.float32))
        check("zero-size frame: level 0, peak 0",
              e.input_level == 0.0 and e.take_level_peak() == 0.0)

        # Muted (named-only) ears still meter.
        m = Ears(on_utterance=lambda *a, **k: None, named_only=lambda: True)
        m._feed(loud)
        check("muted ears report a non-zero peak", m.take_level_peak() > 0.0)

        errs: list[BaseException] = []
        stop = threading.Event()

        def feeder() -> None:
            try:
                for i in range(2000):
                    e._feed(loud if i % 7 == 0 else quiet)
            except BaseException as x:  # noqa: BLE001
                errs.append(x)

        def taker() -> None:
            try:
                while not stop.is_set():
                    v = e.take_level_peak()
                    assert 0.0 <= v <= 1.0
            except BaseException as x:  # noqa: BLE001
                errs.append(x)

        ts = [threading.Thread(target=feeder) for _ in range(2)]
        t3 = threading.Thread(target=taker)
        t3.start()
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        stop.set()
        t3.join()
        check("concurrent feed/take never raises", not errs, repr(errs))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
