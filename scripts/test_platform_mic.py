#!/usr/bin/env python3
"""T2.4 — MicPermission's macOS half, and the facade that publishes it.

Two things this file proves that nothing else does:

1. `vori.platform.darwin.mic` decodes the helper's `--check-mic` answer —
   the wire protocol `native/aec_io.swift` speaks and
   `vori/platform/darwin/audio.py` names — without ever building the real
   Swift binary (no `swiftc` dependency here, and no real TCC grant to
   depend on): a small fake
   helper script stands in for `aec_io` and is driven only through
   `subprocess`, exactly as `DarwinMicPermission.state()` drives the real
   one.
2. `vori.mic.report()` asks a `MicPermission` and publishes through the
   **existing** `machinepen.note_mic_permission` writer — the obligation
   platform-independence's T2.4 row names and ADR 0036 left open.

The candidate table itself (`vori/platform/select.py:139-145`) is proven
in `scripts/test_platform_select.py`; this file only proves what the
darwin candidate does once selected.

Run:  .venv/bin/python scripts/test_platform_mic.py
"""
from __future__ import annotations

import os
import stat
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import mic as mic_facade
from vori.capability import Absent
from vori.platform import services as S
from vori.platform.darwin import audio as aec, mic

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail!r}")


# ---------------------------------------------------------------------------
# A fake `aec_io --check-mic`: any executable that writes one framed message
# to stdout and exits. The real wire format is TAG(u32 LE) + LEN(u32 LE) +
# payload — the same struct `darwin/audio.py`'s `coreaudio_vpio._send`
# writes on the other side of this pipe.
# ---------------------------------------------------------------------------

def _fake_helper(tag: int, payload: bytes, *, exit_code: int = 0,
                 truncate: int | None = None, stderr: str = "") -> str:
    frame = struct.pack("<II", tag, len(payload)) + payload
    if truncate is not None:
        frame = frame[:truncate]
    fd, path = tempfile.mkstemp(prefix="fake_aec_io_")
    script = (
        "#!/usr/bin/env python3\n"
        "import sys\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.stdout.buffer.write({frame!r})\n"
        f"sys.exit({exit_code})\n"
    )
    with os.fdopen(fd, "w") as f:
        f.write(script)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


def check_darwin_mic() -> None:
    check("the fourth tag is TAG_MIC_PERMISSION=4, TAG_AUDIO/FLUSH/PING "
          "unchanged",
          (aec.TAG_AUDIO, aec.TAG_FLUSH, aec.TAG_PING, aec.TAG_MIC_PERMISSION)
          == (1, 2, 3, 4),
          (aec.TAG_AUDIO, aec.TAG_FLUSH, aec.TAG_PING, aec.TAG_MIC_PERMISSION))

    granted_helper = _fake_helper(aec.TAG_MIC_PERMISSION, b"granted")
    st = mic.DarwinMicPermission(lambda: granted_helper).state()
    check("authorized reads as granted", st.state == S.MIC_GRANTED, st)

    denied_helper = _fake_helper(aec.TAG_MIC_PERMISSION, b"denied")
    st = mic.DarwinMicPermission(lambda: denied_helper).state()
    check("denied reads as denied, with machinepen's own hint attached — "
          "not a second string (failure path)",
          st.state == S.MIC_DENIED, st)
    from vori.state.machinepen import MIC_DENIED_HINT
    check("...and the hint is literally machinepen.MIC_DENIED_HINT",
          st.hint == MIC_DENIED_HINT, st.hint)

    undetermined_helper = _fake_helper(aec.TAG_MIC_PERMISSION, b"undetermined")
    st = mic.DarwinMicPermission(lambda: undetermined_helper).state()
    check("notDetermined reads as undetermined",
          st.state == S.MIC_UNDETERMINED, st)

    # -- failure paths: a helper that does not answer cleanly must not raise
    # out of state() — it must read as undetermined, with a detail a person
    # can act on. ------------------------------------------------------
    wrong_tag_helper = _fake_helper(aec.TAG_AUDIO, b"granted")
    st = mic.DarwinMicPermission(lambda: wrong_tag_helper).state()
    check("a response tagged as something else is undetermined, not trusted "
          "(failure path)",
          st.state == S.MIC_UNDETERMINED and "tag" in st.detail, st)

    short_helper = _fake_helper(aec.TAG_MIC_PERMISSION, b"granted", truncate=4)
    st = mic.DarwinMicPermission(lambda: short_helper).state()
    check("a truncated header is undetermined, not a crash (failure path)",
          st.state == S.MIC_UNDETERMINED, st)

    st = mic.DarwinMicPermission(lambda: "/no/such/binary-xyz").state()
    check("a helper that cannot even be found is undetermined, with the "
          "reason in the detail (failure path)",
          st.state == S.MIC_UNDETERMINED
          and "could not ask the helper" in st.detail, st)

    garbage_helper = _fake_helper(aec.TAG_MIC_PERMISSION, b"sideways")
    st = mic.DarwinMicPermission(lambda: garbage_helper).state()
    check("an unrecognised payload is undetermined by name, not guessed "
          "into granted (failure path)",
          st.state == S.MIC_UNDETERMINED
          and "sideways" in st.detail, st)

    for p in (granted_helper, denied_helper, undetermined_helper,
             wrong_tag_helper, short_helper, garbage_helper):
        os.unlink(p)

    check("available() refuses off macOS",
          not _as_platform("linux", mic.available).ok)
    check("available() accepts on macOS", _as_platform("darwin", mic.available).ok)

    real = mic.build()
    check("build() resolves the helper lazily — a checkout with no built "
          "helper still selects a MicPermission that answers 'could not ask'",
          callable(real._resolve_helper))


class _AsPlatform:
    def __init__(self, name: str):
        self._name = name
        self._real = sys.platform

    def __enter__(self):
        sys.platform = self._name
        return self

    def __exit__(self, *a):
        sys.platform = self._real


def _as_platform(name: str, fn):
    with _AsPlatform(name):
        return fn()


# ---------------------------------------------------------------------------
# vori.mic.report() — the facade ADR 0036 asked for: the writer
# `machine.mic_permission` lost.
# ---------------------------------------------------------------------------

class _FakeService:
    def __init__(self, state):
        self._state = state

    def state(self):
        return self._state


def check_facade() -> None:
    from vori.config import CFG
    from vori.state import machinepen, runtime

    CFG.STATE_STORE = True
    runtime.reset()
    machinepen.reset_for_tests()
    rt = runtime.get()

    granted = mic_facade.report(service=_FakeService(
        S.MicState(S.MIC_GRANTED, detail="AVCaptureDevice: authorized")))
    data, _ = rt.snapshot("machine")
    check("report() hands the native result to onboarding via the "
          "existing writer",
          granted is not None and granted.state == S.MIC_GRANTED
          and data["mic_permission"]["state"] == "granted",
          data["mic_permission"])

    denied = mic_facade.report(service=_FakeService(
        S.MicState(S.MIC_DENIED, hint="open settings")))
    data, _ = rt.snapshot("machine")
    check("...and the denied hint travels with it (failure path)",
          denied.state == S.MIC_DENIED
          and data["mic_permission"] == {"state": "denied", "hint": "open settings"},
          data["mic_permission"])

    absent = mic_facade.report(service=Absent(S.MIC_PERMISSION, "no implementation"))
    data, _ = rt.snapshot("machine")
    check("an absent service publishes nothing and leaves the last known "
          "state alone (failure path)",
          absent is None
          and data["mic_permission"] == {"state": "denied", "hint": "open settings"},
          data["mic_permission"])

    # -- the row's third done-clause: the page's mic-denied is a transport
    # diagnosis now, not the desktop signal. A stale native "granted" must
    # survive a browser page reporting mic-denied untouched. -------------
    from vori.browser_audio import BrowserAudio
    ba = BrowserAudio(None)
    ba._set_state("mic-denied", "the capture stream is silent")
    data, _ = rt.snapshot("machine")
    check("the browser transport's mic-denied no longer overwrites the "
          "native machine.mic_permission (failure path — this is the "
          "exact conflation ADR 0036 flagged)",
          data["mic_permission"] == {"state": "denied", "hint": "open settings"},
          data["mic_permission"])
    check("...it lands in audio_health instead, as a transport diagnosis",
          data["audio_health"]["aec"]
          == "browser: mic-denied (the capture stream is silent)",
          data["audio_health"])

    CFG.STATE_STORE = False
    runtime.reset()
    machinepen.reset_for_tests()


def main() -> int:
    print("\n  MicPermission — darwin, and the facade that publishes it\n")
    check_darwin_mic()
    print()
    check_facade()
    n = len(_results)
    passed = sum(_results)
    print(f"\n  {passed}/{n} checks passed"
          + ("" if passed == n else f" — \033[31m{n - passed} FAILED\033[0m")
          + "\n")
    return 0 if passed == n else 1


if __name__ == "__main__":
    sys.exit(main())
