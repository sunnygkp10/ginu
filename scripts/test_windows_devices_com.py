"""Windows device identity: the guards everywhere, the COM binding where
there is real Windows with comtypes.

comtypes now ships in both Windows requirement sets, which turns the
`IMMNotificationClient` service on for the first time. A COM failure must
cost the device identity and nothing else: the service is rejected at
`verify()` (absent, as before), `current()` never raises, `start()` without
notifications still answers the pair.

The second half talks to the real Core Audio API — this machine's default
endpoints, a call from a second thread, registering and unregistering the
notification client — and is skipped, by name, off Windows or without
comtypes.

    python scripts/test_windows_devices_com.py
"""

from __future__ import annotations

import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.platform.services import DevicePair, DeviceRef  # noqa: E402
from vori.platform.windows import devices as wd  # noqa: E402

FAILS: list[str] = []
N = 0


def check(ok: bool, what: str, detail: str = "") -> None:
    global N
    N += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)
        if detail:
            print(f"      {detail}")


class Raising:
    def current_pair(self):
        raise OSError(-2147221008, "CoInitialize has not been called")

    def start(self, on_change):
        raise OSError("register failed")

    def stop(self):
        raise OSError("unregister failed")


class Fine:
    def __init__(self) -> None:
        self.started = 0

    def current_pair(self):
        return DevicePair(input=DeviceRef(id="{in}", name="Mic"),
                          output=DeviceRef(id="{out}", name="Speakers"))

    def start(self, on_change):
        self.started += 1

    def stop(self):
        pass


def guards() -> None:
    print("\n\033[1ma COM failure costs the identity, not the session\033[0m\n")
    svc = wd.WindowsDeviceChanges(Raising())
    v = svc.verify()
    check(not v and "IMMDeviceEnumerator failed" in v.reason,
          "verify() says no, with the reason, so the selector leaves the service absent",
          repr(v))
    pair = svc.current()
    check(pair.input is None and pair.output is None and "failed" in pair.why,
          "current() answers a raise with an empty pair and the reason", repr(pair))
    svc.start(lambda: None)
    check(svc._started is False, "start() that fails leaves no watch running, and does not raise")
    svc._started = True
    svc.stop()
    check(svc._started is False, "stop() that fails still stops, and does not raise")

    ok = wd.WindowsDeviceChanges(Fine())
    check(bool(ok.verify()), "a working binding verifies")
    ok.start(lambda: None)
    ok.start(lambda: None)
    check(ok._api.started == 1, "start() is idempotent")


def real() -> None:
    print("\n\033[1mthe binding, against this machine's Core Audio\033[0m\n")
    if sys.platform != "win32":
        print(f"  - skipped: not Windows ({sys.platform})")
        return
    try:
        import comtypes  # noqa: F401
    except ImportError:
        print("  - skipped: comtypes is not installed in this interpreter")
        return
    check(bool(wd.available()), "available() says yes with comtypes present",
          repr(wd.available()))
    svc = wd.build()
    v = svc.verify()
    check(bool(v), "build() and verify() succeed", repr(v))
    pair = svc.current()
    print(f"      input : {pair.input}")
    print(f"      output: {pair.output}")
    check(pair.input is not None and pair.input.id.startswith("{0.0.1."),
          "the default input has a capture endpoint id", repr(pair))
    check(pair.output is not None and pair.output.id.startswith("{0.0.0."),
          "the default output has a render endpoint id", repr(pair))
    check(pair.input is not None and pair.input.name
          and pair.input.name != pair.input.id,
          "the input carries its friendly name, not just the id", repr(pair.input))

    seen: list[DevicePair] = []
    t = threading.Thread(target=lambda: seen.append(svc.current()))
    t.start()
    t.join(10)
    check(bool(seen) and seen[0].input is not None
          and seen[0].input.id == (pair.input.id if pair.input else None),
          "current() from a second thread gives the same pair", repr(seen))

    svc.start(lambda: None)
    check(svc._started, "the notification client registers")
    svc.stop()
    check(not svc._started, "...and unregisters")

    from vori.platform import select as platform_select
    from vori.platform import services as platform_services
    chosen = platform_select.use(platform_services.DEVICE_CHANGES)
    check(getattr(chosen, "id", "") == "immnotification",
          "the selector now picks immnotification", repr(chosen))


def main() -> int:
    guards()
    real()
    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
