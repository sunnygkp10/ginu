#!/usr/bin/env python3
"""The level stream carries the microphone's own peak (plan C7).

Run:  python scripts/test_level_stream_mic.py
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeEars:
    def __init__(self, peak=0.123456789, boom=False):
        self.peak, self.boom, self.calls = peak, boom, 0

    def take_level_peak(self):
        self.calls += 1
        if self.boom:
            raise RuntimeError("x")
        return self.peak


def main() -> int:
    from vori.session import VoiceSession as Session
    from vori.transport import LocalTransport

    def stub(ears, local=True):
        s = object.__new__(Session)
        s.ears = ears
        s._active_transport = (LocalTransport.__new__(LocalTransport)
                               if local else object())
        return s

    e = FakeEars()
    p = stub(e)._level_payload({"activity": "speaking", "level": 0.5})
    check("mic rounded to 5 decimals", p["mic"] == 0.12346, repr(p["mic"]))
    check("speaking: in stays 0 while mic is non-zero",
          p["in"] == 0.0 and p["mic"] > 0 and p["out"] == 0.5, repr(p))
    p = stub(e)._level_payload({"activity": "hearing", "level": 0.25})
    check("hearing: in is the status level", p["in"] == 0.25 and p["out"] == 0.0)

    e = FakeEars()
    p = stub(e, local=False)._level_payload({"activity": "listening"})
    check("remote: mic is None", p["mic"] is None)
    check("remote: peak still taken (window resets)", e.calls == 1)

    p = stub(FakeEars(boom=True))._level_payload({"activity": "listening"})
    check("failing ears yields mic None, no raise", p["mic"] is None)
    return FAILED


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
