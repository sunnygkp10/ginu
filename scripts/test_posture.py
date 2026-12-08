#!/usr/bin/env python3
"""Posture follows the device: the halves hand off, and the verdict sticks.

The device-change handler re-measures the room and moves both halves of the
session to the posture the answer names — `Mouth.switch_sink` for output,
`Ears.rebind_source` for input, `Ears.set_coupled` to make it stick. Each of
those is a small mechanism with a specific contract, and this drives the real
ones: the actual `_play_loop` dispatcher thread, the actual `Ears` state. Only
the hardware edges are stubbed — a fake AEC sink that records what it's handed,
and a fake PortAudio leg honouring the real one's exit contract.

What each check protects:
  - plain → AEC and back: `switch_sink` must return only once the OTHER leg is
    actually running, and audio queued after the switch must come out of the
    new sink, not the old one.
  - switching while held: `close_output` parks the plain leg for a PortAudio
    refresh; a posture switch must supersede the hold rather than deadlock
    against it (the leg's hold-wait doesn't check `_mode_switch`).
  - `set_coupled` sticks: `forget_coupling` after a reprobe must fall back to
    the reprobe's answer, not the startup answer.

    .venv/bin/python scripts/test_posture.py
"""
from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"      {detail}")


class FakeSink:
    """The AEC helper, as the play loop sees it: play() and flush()."""

    def __init__(self) -> None:
        self.played: list[np.ndarray] = []

    def play(self, audio: np.ndarray) -> None:
        self.played.append(audio)

    def flush(self) -> None:
        pass


def make_mouth(sink) -> tuple[Mouth, list[np.ndarray], threading.Thread]:
    """A Mouth with only the play thread running, its plain leg stubbed.
    The stub honours the real `_run_output_stream` contract exactly:
    declare the leg up (`_stream_open` AND `_mode_ready`, together, once
    the device is open, : `switch_sink` answers for the device
    now, not for the dispatcher), drain the queue on a timeout, leave when
    `_closed`, `_reopen` or `_mode_switch` says so.
    """
    m = Mouth(sink=sink)
    plain_played: list[np.ndarray] = []

    def fake_stream() -> None:
        m._stream_open.set()
        m._mode_ready.set()
        while (not m._closed and not m._reopen.is_set()
               and not m._mode_switch.is_set()):
            try:
                item = m._audio_q.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is None:
                m._closed = True
                break
            m._speaking.set()
            plain_played.append(item)
            if m._audio_q.empty():
                m._speaking.clear()

    m._run_output_stream = fake_stream  # type: ignore[assignment]
    t = threading.Thread(target=m._play_loop, daemon=True)
    t.start()
    return m, plain_played, t


def wait_for(cond, timeout: float = 2.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    CFG.DUCK_ON_BARGE_IN = False    # AEC leg: whole items straight to sink.play

    burst = np.zeros(64, dtype=np.float32)

    # -- plain → AEC → plain, audio following the posture each time ---------
    m, plain_played, t = make_mouth(sink=None)
    m._audio_q.put(burst)
    check("plain leg plays while sink is None",
          wait_for(lambda: len(plain_played) == 1))

    fake = FakeSink()
    check("switch_sink(aec) returns once the AEC leg is up",
          m.switch_sink(fake))
    m._audio_q.put(burst)
    check("audio queued after the switch comes out of the AEC sink",
          wait_for(lambda: len(fake.played) == 1) and len(plain_played) == 1)

    check("switch_sink(None) returns once the plain leg is back",
          m.switch_sink(None))
    m._audio_q.put(burst)
    check("audio follows back to the plain leg",
          wait_for(lambda: len(plain_played) == 2) and len(fake.played) == 1)

    # -- switching while the output is held for a PortAudio refresh ---------
    check("close_output parks the plain leg", m.close_output())
    fake2 = FakeSink()
    check("switch_sink supersedes the hold instead of deadlocking",
          m.switch_sink(fake2))
    m._audio_q.put(burst)
    check("held output hands off to the AEC leg",
          wait_for(lambda: len(fake2.played) == 1))

    m.close()
    check("play thread exits on close", wait_for(lambda: not t.is_alive()))

    # -- the verdict sticks: set_coupled survives forget_coupling ------------
    ears = Ears(on_utterance=lambda *a, **k: None, coupled=True)
    ears.set_coupled(False)            # reprobe said: earphones now
    ears.forget_coupling()             # a later same-posture device shuffle
    check("set_coupled(False) survives forget_coupling", ears.coupled is False)
    ears.set_coupled(True)             # reprobe said: speakers now
    ears.forget_coupling()
    check("set_coupled(True) survives forget_coupling", ears.coupled is True)

    print()
    if all(_results):
        print(f"  \033[1mposture follows the device: {len(_results)} checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
