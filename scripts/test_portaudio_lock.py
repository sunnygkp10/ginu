#!/usr/bin/env python3
"""PortAudio calls are serialised: a device-table refresh never overlaps an open.
SIGSEGV inside `Pa_OpenStream`, 38 ms after another thread began
`refresh_device_table()`. Nothing
serialised the two. Hermetic: a fake `sounddevice` records when each call
enters and leaves, and sleeps inside it so an overlap cannot hide. No real
device is touched and every wait is capped.

  1. A refresh in one thread and an open in another never overlap.
  2. A lock held past `PORTAUDIO_LOCK_WAIT_S` makes the opener raise an
     ordinary exception inside that wait plus half a second.
  3. The wrapped stream still behaves as a stream (context manager, passthrough).

Run:  uv run scripts/test_portaudio_lock.py
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.platform import legacy_audio_index as lai  # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong or good)
        print(f"  {RED}✗{OFF} {wrong or good}")
    return bool(cond)


class FakeSD:
    """Records (name, start, end) for every host-API call, sleeping inside."""

    def __init__(self, nap: float = 0.15):
        self.nap = nap
        self.calls: list[tuple[str, float, float]] = []
        self._mu = threading.Lock()
        self.default = type("D", (), {"device": (0, 0)})()

    def _do(self, name: str):
        t0 = time.monotonic()
        time.sleep(self.nap)
        with self._mu:
            self.calls.append((name, t0, time.monotonic()))

    def _terminate(self):
        self._do("terminate")

    def _initialize(self):
        self._do("initialize")

    def query_devices(self, idx=None):
        self._do("query")
        row = {"name": "Fake", "max_input_channels": 1, "max_output_channels": 1}
        return row if idx is not None else [row]

    class _Stream:
        def __init__(self, outer, kind):
            outer._do(f"open_{kind}")
            self.outer, self.kind, self.samplerate = outer, kind, 24000

        def start(self):
            self.outer._do("start")

        def stop(self):
            self.outer._do("stop")

        def close(self):
            self.outer._do("close")

        def __enter__(self):
            self.start()
            return self

        def __exit__(self, *exc):
            self.stop()
            self.close()

    def InputStream(self, **kw):
        return self._Stream(self, "in")

    def OutputStream(self, **kw):
        return self._Stream(self, "out")


def overlaps(calls, a_names, b_names) -> list:
    bad = []
    for n1, s1, e1 in calls:
        for n2, s2, e2 in calls:
            if n1 in a_names and n2 in b_names and s1 < e2 and s2 < e1:
                bad.append((n1, n2))
    return bad


def main() -> int:
    fake = FakeSD()
    lai.import_sounddevice = lambda: fake  # the seam under test calls this

    print("1. refresh vs open never overlap")
    out: dict = {}

    def refresher():
        out["refresh"] = lai.refresh_device_table()

    def opener():
        time.sleep(0.05)            # land inside the refresh, as
        try:
            s = lai.open_output_stream(samplerate=24000, blocksize=512, device=None)
            with s:
                pass
            out["open"] = "ok"
        except Exception as e:      # noqa: BLE001
            out["open"] = repr(e)

    ts = [threading.Thread(target=refresher, daemon=True),
          threading.Thread(target=opener, daemon=True)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    check(not any(t.is_alive() for t in ts), "both threads finished")
    check(out.get("open") == "ok", "the open succeeded (queued, not refused)",
          f"open result {out.get('open')!r}")
    check(out.get("refresh") == (None, None), "refresh reported no errors")
    bad = overlaps(fake.calls, {"terminate", "initialize"},
                   {"open_out", "open_in", "start", "stop", "close", "query"})
    check(not bad, "no open/start/stop/close/query interval overlaps terminate/initialize",
          f"overlapping calls: {bad}")
    names = [c[0] for c in fake.calls]
    check(names.count("terminate") == 1 and names.index("terminate") + 1
          == names.index("initialize"),
          "terminate and initialize ran back to back (nothing between them)",
          f"order was {names}")

    print("2. a held lock makes the opener fail fast, not hang")
    fake.calls.clear()
    old = CFG.PORTAUDIO_LOCK_WAIT_S
    CFG.PORTAUDIO_LOCK_WAIT_S = 0.4
    release = threading.Event()
    held = threading.Event()

    def holder():
        with lai._PA_LOCK:
            held.set()
            release.wait(5)

    h = threading.Thread(target=holder, daemon=True)
    h.start()
    held.wait(2)
    t0 = time.monotonic()
    err = None
    try:
        lai.open_input_stream(samplerate=16000, blocksize=512,
                              callback=lambda *a: None, device=None)
    except Exception as e:          # noqa: BLE001
        err = e
    took = time.monotonic() - t0
    release.set()
    h.join(2)
    CFG.PORTAUDIO_LOCK_WAIT_S = old
    check(isinstance(err, RuntimeError) and "audio is busy" in str(err),
          "opener raised RuntimeError('audio is busy …')", f"got {err!r}")
    check(took < 0.4 + 0.5, f"…within the wait + 0.5 s ({took:.2f}s)",
          f"took {took:.2f}s")
    check(not any(n.startswith("open_") for n, *_ in fake.calls),
          "PortAudio was never entered while the lock was held")

    print("3. the wrapper is still a stream")
    s = lai.open_input_stream(samplerate=16000, blocksize=512,
                              callback=lambda *a: None, device=None)
    check(s.samplerate == 24000, "unknown attributes pass through")
    s.start(); s.stop(); s.close()
    check([c[0] for c in fake.calls][-3:] == ["start", "stop", "close"],
          "start/stop/close reach the underlying stream")

    print()
    if _fails:
        print(f"{RED}FAILED{OFF}: {len(_fails)}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
