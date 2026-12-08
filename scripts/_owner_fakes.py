"""Hermetic fakes for the per-microphone owner tests (per-mic plan §13).

No network, no audio device, no model, no real `~/.vori`. Import this
module FIRST in a test script: it points `VORI_HOME` at a scratch dir before
anything under `vori` can resolve a path off it.

- `vec_at(base, cosine, seed)`: a unit vector at an exact cosine to `base`,
  so "0.94 on its own mic, 0.62 across mics, 0.40 a stranger" is
  constructed rather than hoped for.
- `FakeDevices`: replaces `devices.in_use` with a scripted input, and
  `switch_to(ref)` moves it — the identity source every owner decision reads.
- `ref(...)`: a `DeviceRef` with the fields the owner code reads.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if "VORI_HOME" not in os.environ or not os.environ["VORI_HOME"].startswith(
        tempfile.gettempdir()):
    os.environ["VORI_HOME"] = os.path.join(
        tempfile.mkdtemp(prefix="vori-owner-fakes-home-"), "home")

import numpy as np  # noqa: E402

# These scripts stub `owner.embed` with a fixed vector; the windowed check
# would otherwise run the real encoder on their synthetic audio and score it
# against that fake print. The windowed scoring has its own script
# (test_owner_windows_and_retract.py), which turns it back on.
from vori.config import CFG as _CFG  # noqa: E402
_CFG.OWNER_WINDOWED = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def finish(title: str) -> int:
    passed = sum(results)
    print(f"\n  \033[1m{title}: {passed}/{len(results)} passed\033[0m")
    return 0 if passed == len(results) else 1


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(256).astype(np.float64)
    return (v / np.linalg.norm(v)).astype(np.float32)


def vec_at(base: np.ndarray, cosine: float, seed: int = 0) -> np.ndarray:
    """A unit vector whose cosine to `base` is exactly `cosine`."""
    b = np.asarray(base, dtype=np.float64)
    b = b / np.linalg.norm(b)
    r = np.random.default_rng(10_000 + seed).standard_normal(b.size)
    r = r - np.dot(r, b) * b
    r = r / np.linalg.norm(r)
    v = cosine * b + np.sqrt(max(0.0, 1.0 - cosine * cosine)) * r
    return (v / np.linalg.norm(v)).astype(np.float32)


def scratch_dir(prefix: str = "vori-owner-") -> str:
    return tempfile.mkdtemp(prefix=prefix)


def ref(ident: str, name: str = "", name_only: bool = False):
    from vori.devices import DeviceRef
    return DeviceRef(id=ident, name=name or ident, name_only=name_only)


BUILT_IN = None     # filled lazily: the refs need vori importable
AIRPODS = None


def standard_refs():
    global BUILT_IN, AIRPODS
    if BUILT_IN is None:
        BUILT_IN = ref("BuiltInMicrophoneDevice", "MacBook Pro Microphone")
        AIRPODS = ref("AA-BB-CC-DD:input", "AirPods Pro")
    return BUILT_IN, AIRPODS


def pin_unkeyed_mic() -> None:
    """Never this machine's real input: a name-only mic, which the per-mic
    rule cannot key on, so a single (`unknown`) print is judged at its own
    strict line — the behaviour the single-print suites were written for."""
    from vori import devices
    from vori.devices import DevicePair, DeviceRef, InUse
    devices.in_use = lambda unavailable=(): InUse(pair=DevicePair(
        input=DeviceRef(id="Test Mic", name="Test Mic", name_only=True)))


class FakeDevices:
    """`devices.in_use()` answering from a script, restorable."""

    def __init__(self, current=None) -> None:
        from vori import devices
        self._devices = devices
        self._saved = (devices.in_use, devices.listing, devices.current,
                       devices.stored_choice)
        self.current = current
        self.listed: list = []
        self.reads = 0
        devices.in_use = self._in_use
        devices.listing = self._listing
        devices.current = lambda: devices.DevicePair(input=self.current)
        devices.stored_choice = lambda: (None, None)

    def _listing(self):
        from vori.devices import DeviceListing
        return DeviceListing(supported=True, inputs=tuple(self.listed))

    def _in_use(self, unavailable=()):
        from vori.devices import DevicePair, InUse
        self.reads += 1
        return InUse(pair=DevicePair(input=self.current, output=None))

    def switch_to(self, new) -> None:
        self.current = new

    def restore(self) -> None:
        (self._devices.in_use, self._devices.listing, self._devices.current,
         self._devices.stored_choice) = self._saved
