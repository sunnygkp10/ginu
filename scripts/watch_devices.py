"""Watch the default audio devices change, without a session running.

Run it, then do the thing that broke the session: take a call on your phone so
the AirPods hop away, unplug a dock, switch output in Control Centre. Every
change should print here within about a second.

    python scripts/watch_devices.py

If nothing prints when a device visibly changes, the watcher won't fire in a
real session either, and the reconnect logic never gets a chance to run.
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, __file__.rsplit("/scripts/", 1)[0])

from vori.devices import DeviceWatcher, current

def main() -> None:
    watcher = DeviceWatcher(
        lambda before, after: print(
            f"  changed: in/out {before} → {after}", flush=True
        )
    )
    if not watcher.available:
        print("no device service on this machine — the watcher is inert.")
        return

    print(f"watching. current (input / output) = {current()}")
    print("change your audio device now; ctrl-c to stop.\n")
    watcher.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        watcher.stop()
        print("\nstopped.")


if __name__ == "__main__":
    main()
