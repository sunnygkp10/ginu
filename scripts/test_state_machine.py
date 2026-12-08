"""state/12 — the machine writer: devices, coupling, health, wake locks.

    python scripts/test_state_machine.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import machinepen, runtime  # noqa: E402
from vori.wakelock import WakeLock  # noqa: E402
from vori.watchdog import AudioWatchdog  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeProc:
    def poll(self):
        return None

    def terminate(self):
        pass


def main() -> int:
    print("\n\033[1mthe machine writer (state/12)\033[0m\n")
    runtime.reset()
    machinepen.reset_for_tests()
    rt = runtime.get()

    # wake locks
    wl = WakeLock(spawn=FakeProc)
    wl.acquire("voice session")
    wl.acquire("background tasks")
    data, _ = rt.snapshot("machine")
    check(data["wakelock_reasons"] == ["background tasks", "voice session"],
          "wake-lock reasons land sorted in the slice")
    wl.release("background tasks")
    data, _ = rt.snapshot("machine")
    check(data["wakelock_reasons"] == ["voice session"],
          "…and release drops one")
    wl.stop()
    data, _ = rt.snapshot("machine")
    check(data["wakelock_reasons"] == [], "stop clears them all")

    # coupling + devices via the pen directly (the session sites call these)
    machinepen.note_coupling("MacBook Speakers → MacBook Microphone",
                             True)
    machinepen.note_devices(input_device="Robin's AirPods Pro")
    data, _ = rt.snapshot("machine")
    check(data["coupled"] is True and "→" in data["device_pair"],
          "a coupling verdict carries its device pair")
    check(data["input_device"] == "Robin's AirPods Pro",
          "a device change lands")

    # watchdog verdicts publish only on change
    wd = AudioWatchdog(frames_at=lambda: 0.0,
                       signal_at=lambda: 0.0,
                       restart=lambda: True,
                       report=lambda kind, text: None)
    v_before = rt.store.version("machine")
    verdict = wd.tick(100.0)
    data, _ = rt.snapshot("machine")
    check(data["audio_health"]["watchdog"] == verdict,
          f"a watchdog verdict is visible ({verdict})")
    wd.tick(100.5)
    wd.tick(101.0)
    same = rt.store.version("machine")
    wd.tick(101.5)
    check(rt.store.version("machine") == same,
          "repeat verdicts do not spam versions")

    CFG.STATE_STORE = False
    runtime.reset()
    machinepen.reset_for_tests()
    n = 7
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
