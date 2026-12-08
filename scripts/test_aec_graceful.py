#!/usr/bin/env python3
"""Selecting an echo canceller cannot crash boot (graceful-failure audit G8).

`VoiceSession._start_aec` called `platform_select.reselect(AUDIO)` with no
`try` around it. `capability.import_implementation` turns any import
exception into `SelectionRefused` on purpose ("a broken build"), but
`_apm.available()`'s own guard was narrower than that — `except ImportError`
only — so a compiled binding whose shared library fails to load (an
`OSError` from a missing or wrong-architecture DLL, the common shape on
Windows) escaped both `available()` and `_start_aec` and took the whole
boot down for what is, by design, an optional role: speaker mode falls back
to earphones every day already, for a device that just doesn't have a
usable canceller.

Two things are guarded here, and a third is checked by source:

  1. `_start_aec` now wraps the whole selection attempt: any exception
     becomes the same declared fallback (`FALLBACK_MESSAGE`, `None`) a
     normal "nothing passed self-check" refusal already produces, not a
     re-raise.
  2. `_apm.available()` now catches `Exception`, not just `ImportError`,
     when probing a binding module.
  3. The device watcher's construction and `start()` (`session.py`,
     "Started after both directions are up") — a Windows COM registration
     failure (`windows/devices.py`) reaching this the same way the remote
     controller a few hundred lines up is already guarded.

Run:  python scripts/test_aec_graceful.py
"""
from __future__ import annotations

import inspect
import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-aecgraceful-"), "home")

from vori.config import CFG                  # noqa: E402
from vori.session import VoiceSession        # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.REMOTE = False
CFG.STATE_STORE = False
CFG.LOCAL_AUDIO = True

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def part_start_aec_survives_a_raise() -> None:
    print("\n\033[1m_start_aec: reselect() raising doesn't escape\033[0m")
    sess = VoiceSession(no_ears=True)

    logged: list[str] = []
    from vori import ui
    orig_event = ui.event
    ui.event = lambda kind, text, level=None: logged.append(text)

    def boom(service, **kw):
        raise OSError("libwebrtc_apm.so: wrong ELF class: ELFCLASS32")

    try:
        with mock.patch("vori.platform.select.reselect", boom):
            result = None
            raised = None
            try:
                result = sess._start_aec()
            except Exception as e:      # noqa: BLE001 — this is the bug
                raised = e
    finally:
        ui.event = orig_event

    check("_start_aec does not raise", raised is None,
          repr(raised))
    check("...and falls back to None (earphones), not a live canceller",
          result is None, repr(result))
    check("the fallback is declared on the log, naming the real exception",
          any("OSError" in t and "ELFCLASS32" in t for t in logged), logged)


def part_apm_available_survives_a_raise() -> None:
    print("\n\033[1m_apm.available(): a non-ImportError load failure is "
          "still 'not present', not a crash\033[0m")
    from vori.platform import _apm

    class FakeBinding:
        module = "fake_apm_binding"
        permissive = True
        spdx = "BSD-3-Clause"

    def boom(name):
        raise OSError(f"{name}: wrong ELF class: ELFCLASS32")

    old_bindings = _apm.BINDINGS
    _apm.BINDINGS = [FakeBinding()]
    try:
        with mock.patch("vori.platform._apm.importlib.import_module", boom):
            raised = None
            result = None
            try:
                result = _apm.available()
            except Exception as e:      # noqa: BLE001 — this is the bug
                raised = e
    finally:
        _apm.BINDINGS = old_bindings

    check("available() does not raise on a non-ImportError load failure",
          raised is None, repr(raised))
    check("...and reports 'no' rather than crashing the caller",
          result is not None and not result.ok, repr(result))
    check("...naming the real exception in the reason",
          "ELFCLASS32" in (result.reason or ""), repr(result))


def part_device_watcher_guarded_by_source() -> None:
    print("\n\033[1msession.VoiceSession.start(): the device watcher's "
          "construction is wrapped\033[0m")
    src = inspect.getsource(VoiceSession.start)
    # Locate the device-watcher paragraph specifically, not just "try"
    # anywhere in this 600-line method.
    idx = src.index("DEVICE_WATCH")
    window = src[idx: idx + 900]
    check("a try precedes the DeviceWatcher construction",
          "try:" in window and "DeviceWatcher(" in window)
    check("...and an except around it logs instead of propagating",
          "except Exception" in window)


def main() -> int:
    part_start_aec_survives_a_raise()
    part_apm_available_survives_a_raise()
    part_device_watcher_guarded_by_source()

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
