#!/usr/bin/env python3
"""T2.3 — the Windows implementations of the platform seam's six services,
plus the declared-absent `terminal`.

Every module under `vori/platform/windows/` puts its OS-specific library
(`winreg`, `msvcrt`, `ctypes.windll`, `comtypes`) behind a small injectable
API, built lazily inside `available()`/`build()` and never touched at
module scope — that is what lets this file run on a Mac at all. Each
service class is exercised against a fake implementing that API, and
every one of the six gets its failure path checked explicitly (the
registry key absent, the lock already held, the store not running, …) —
a suite that only proved the happy path is the failure mode this project
keeps hitting.

`windows/terminal.py` is not an implementation and is tested as exactly
that: `available()` always answers no with FR-13's sentence, and
`select.choose("terminal", target="windows-x64")` reaches `Absent` rather
than raising.

Run:  python scripts/test_platform_windows.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.platform import select, services as S  # noqa: E402
from vori.platform.windows import (autostart, devices, keepawake, lock,  # noqa: E402
                                    mic, secrets, terminal)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


class _AsWin32:
    """Pretends `sys.platform == 'win32'` for one `available()` call, so
    the OS-not-reachable branch (`ctypes.windll`, `import msvcrt`) is
    exercised for real rather than short-circuited by the platform guard."""

    def __enter__(self):
        self._orig = sys.platform
        sys.platform = "win32"
        return self

    def __exit__(self, *a):
        sys.platform = self._orig


# ---------------------------------------------------------------------------
# keep_awake — SetThreadExecutionState
# ---------------------------------------------------------------------------

def check_keepawake() -> None:
    class FakeKernel32:
        def __init__(self, ok=True):
            self.calls: list[int] = []
            self.ok = ok

        def set_thread_execution_state(self, flags: int) -> int:
            self.calls.append(flags)
            return 1 if self.ok else 0

    # Hardcoded against winnt.h, not against the module's own `_HOLD_FLAGS`
    # — comparing a call log to the constant the code itself used to build
    # it would pass even if that constant were wrong.
    EXPECTED_HOLD = 0x80000000 | 0x00000001 | 0x00000002  # CONTINUOUS|SYSTEM|DISPLAY
    EXPECTED_DROP = 0x80000000  # CONTINUOUS alone

    api = FakeKernel32()
    ka = keepawake.WindowsKeepAwake(api)
    ka.hold()
    check("hold() asserts continuous+system+display",
          api.calls == [EXPECTED_HOLD], api.calls)
    ka.hold()
    check("hold() twice is still one call shape (idempotent assertion)",
          api.calls == [EXPECTED_HOLD, EXPECTED_HOLD])
    ka.drop()
    check("drop() releases with ES_CONTINUOUS alone",
          api.calls[-1] == EXPECTED_DROP, api.calls)

    failing = FakeKernel32(ok=False)
    ok, msg = raises(RuntimeError, keepawake.WindowsKeepAwake(failing).hold)
    check("hold() raises when SetThreadExecutionState refuses (failure path)",
          ok, msg)

    check("available() refuses on a non-Windows target",
          not keepawake.available().ok
          and "only runs on Windows" in keepawake.available().reason)
    with _AsWin32():
        avail = keepawake.available()
    check("...and refuses honestly when pretending to be Windows without "
          "the real kernel32 (ctypes.windll is Windows-only) — failure path",
          not avail.ok and "not reachable" in avail.reason, avail.reason)


# ---------------------------------------------------------------------------
# autostart — the Run key
# ---------------------------------------------------------------------------

class FakeRegKey:
    def __init__(self):
        self.value: str | None = None

    def read(self):
        return self.value

    def write(self, command_line: str) -> None:
        self.value = command_line

    def delete(self) -> None:
        self.value = None  # deleting an absent value is a no-op either way


def check_autostart() -> None:
    key = FakeRegKey()
    a = autostart.WindowsAutostart(key)

    st = a.status()
    check("status() with no registry value is honestly not enabled "
          "(the registry key absent — failure path)",
          st.enabled is False and st.loaded is False and st.broken_reason == "",
          st)

    st = a.enable([sys.executable, "--flag with space"], workdir="C:\\work dir")
    check("enable() quotes an argument containing a space",
          '"--flag with space"' in key.value, key.value)
    check("enable() wraps the command with the workdir via cmd.exe /c cd /d",
          key.value.startswith('cmd.exe /c "cd /d'), key.value)
    check("status() after enable() reports enabled and loaded equal",
          st.enabled and st.loaded, st)
    check("status() finds the real interpreter and reports no breakage",
          st.broken_reason == "", st.broken_reason)

    key.value = '"C:\\this\\path\\does\\not\\exist.exe" --flag'
    st = a.status()
    check("status() reports broken_reason when the recorded exe is gone",
          "no longer exists" in st.broken_reason, st.broken_reason)

    a2 = autostart.WindowsAutostart(key)
    st = a2.disable()
    check("disable() removes the value", key.value is None)
    st2 = a2.disable()
    check("disable() is idempotent when nothing is there to remove",
          st2.enabled is False)

    check("available() refuses on a non-Windows target",
          not autostart.available().ok)


# ---------------------------------------------------------------------------
# device_changes — IMMNotificationClient
# ---------------------------------------------------------------------------

class FakeImmApi:
    def __init__(self, pair):
        self._pair = pair
        self.started = 0
        self.stopped = 0
        self.callback = None

    def current_pair(self):
        return self._pair

    def start(self, on_change):
        self.started += 1
        self.callback = on_change

    def stop(self):
        self.stopped += 1


def check_devices() -> None:
    pair = S.DevicePair(
        input=S.DeviceRef(id="{mic-guid}", name="Realtek Mic"),
        output=S.DeviceRef(id="{spk-guid}", name="Speakers"))
    api = FakeImmApi(pair)
    d = devices.WindowsDeviceChanges(api)

    fired = []
    d.start(lambda: fired.append(1))
    d.start(lambda: fired.append(1))
    check("start() registers the callback exactly once", api.started == 1)
    api.callback()
    check("the registered callback is the one start() was given", fired == [1])
    d.stop()
    d.stop()
    check("stop() unregisters exactly once", api.stopped == 1)
    check("current() delegates straight through",
          d.current() is pair)

    empty = S.DevicePair(why="no default output device")
    d2 = devices.WindowsDeviceChanges(FakeImmApi(empty))
    check("a machine with nothing wired reports why, not a crash "
          "(failure path)",
          d2.current().output is None and "no default" in d2.current().why)

    check("available() refuses on a non-Windows target",
          not devices.available().ok)

    # Output posture from the endpoint's own form factor, never its name.
    ff = devices.loudspeaker_from_form_factor
    check("form factor Speakers (built-in laptop speakers) is a loudspeaker",
          ff(1) is True)
    check("form factor DigitalAudioDisplayDevice (HDMI) is a loudspeaker",
          ff(9) is True)
    check("Headphones, Headset and Handset are on the ear",
          ff(3) is False and ff(5) is False and ff(6) is False)
    check("LineLevel, SPDIF and unknown are undecided, so the room is measured",
          ff(2) is None and ff(8) is None and ff(10) is None and ff(None) is None)

    seen = []

    def fake_read(subkey, value):
        seen.append((subkey, value))
        return 1

    got = devices.endpoint_form_factor("{0.0.0.00000000}.{abc-123}", fake_read)
    check("the registry is read under the endpoint's guid",
          got == 1 and seen[0][0].endswith(r"Render\{abc-123}\Properties")
          and seen[0][1] == "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},0", repr(seen))

    def missing(subkey, value):
        raise OSError("no such key")

    check("an unreadable endpoint is undecided, not a guess",
          devices.endpoint_form_factor("{0.0.0.00000000}.{x}", missing) is None
          and devices.endpoint_form_factor("", fake_read) is None)


# ---------------------------------------------------------------------------
# secrets — keyring / WinVault
# ---------------------------------------------------------------------------

class FakeKeyringApi:
    def __init__(self, backend="keyring.Windows.WinVaultKeyring", fail=False):
        self._backend = backend
        self._store: dict[tuple, str] = {}
        self._fail = fail

    def backend_id(self):
        return self._backend

    def get(self, service, ref):
        if self._fail:
            raise RuntimeError("the Secret Service is not running")
        return self._store.get((service, ref))

    def set(self, service, ref, value):
        if self._fail:
            raise RuntimeError("the Secret Service is not running")
        self._store[(service, ref)] = value

    def delete(self, service, ref):
        if self._fail:
            raise RuntimeError("gone")
        self._store.pop((service, ref), None)


def check_secrets_legacy_migration() -> None:
    """Secrets stored under the old keyring service 'secrets' must survive."""
    api = FakeKeyringApi()
    sec = secrets.WindowsSecrets(api)
    api._store[("secrets", "ginu/a")] = "legacy-value"
    check("legacy value is returned by get()",
          sec.get("ginu/a") == "legacy-value")
    check("...and was copied under 'ginu'",
          api._store.get(("ginu", "ginu/a")) == "legacy-value")
    check("...and the legacy entry was removed",
          ("secrets", "ginu/a") not in api._store)

    api._store[("ginu", "ginu/b")] = "new-value"
    api._store[("secrets", "ginu/b")] = "old-value"
    check("a value under 'ginu' wins over the legacy one",
          sec.get("ginu/b") == "new-value")

    api._store[("ginu", "ginu/c")] = "n"
    api._store[("secrets", "ginu/c")] = "o"
    sec.delete("ginu/c")
    check("delete() clears both services",
          ("ginu", "ginu/c") not in api._store
          and ("secrets", "ginu/c") not in api._store)

    class NoWrite(FakeKeyringApi):
        def set(self, service, ref, value):
            raise RuntimeError("write refused")
    nw = NoWrite()
    nw._store[("secrets", "ginu/d")] = "keep-me"
    check("a failed migration still returns the value",
          secrets.WindowsSecrets(nw).get("ginu/d") == "keep-me")
    check("...and leaves the legacy entry in place",
          nw._store.get(("secrets", "ginu/d")) == "keep-me")


def check_secrets() -> None:
    api = FakeKeyringApi()
    sec = secrets.WindowsSecrets(api)
    check("id is the backend keyring actually discovered",
          sec.id == "keyring.Windows.WinVaultKeyring")
    sec.set("ginu/openai/key", "sk-fake")
    check("round trip through the fake vault",
          sec.get("ginu/openai/key") == "sk-fake")
    sec.delete("ginu/openai/key")
    check("delete() then get() is None, not an error",
          sec.get("ginu/openai/key") is None)
    sec.delete("vori/nothing/here")  # must not raise

    failing = secrets.WindowsSecrets(FakeKeyringApi(fail=True))
    ok, msg = raises(S.KeychainUnavailable, failing.get, "ginu/x/y")
    check("get() surfaces a dead credential store as KeychainUnavailable "
          "(the Secret Service not running — failure path)", ok, msg)
    ok, msg = raises(S.KeychainUnavailable, failing.set, "ginu/x/y", "v")
    check("...and so does set()", ok, msg)
    failing.delete("ginu/x/y")  # deleting through a dead store still no-ops

    check("available() refuses on a non-Windows target",
          not secrets.available().ok)


# ---------------------------------------------------------------------------
# file_lock — msvcrt.locking
# ---------------------------------------------------------------------------

class FakeLockApi:
    def __init__(self, already_held=False):
        self.already_held = already_held
        self.locked: list[int] = []
        self.unlocked: list[int] = []
        self._next_fd = 100

    def open_and_lock(self, path: str) -> int:
        if self.already_held:
            raise OSError("already locked")
        fd = self._next_fd
        self._next_fd += 1
        self.locked.append(fd)
        return fd

    def unlock_and_close(self, fd: int) -> None:
        self.unlocked.append(fd)


def check_lock() -> None:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sub", "vault.lock")
        api = FakeLockApi()
        fl = lock.WindowsFileLock(api)
        handle = fl.acquire(path)
        check("acquire() makes the parent directory and locks",
              os.path.isdir(os.path.dirname(path)) and api.locked)
        handle.release()
        check("release() unlocks the same fd it locked",
              api.unlocked == api.locked)

        held = lock.WindowsFileLock(FakeLockApi(already_held=True))
        ok, msg = raises(S.LockHeld, held.acquire, path)
        check("acquire() raises LockHeld when the region is already locked "
              "(failure path)", ok, msg)

    check("available() refuses on a non-Windows target",
          not lock.available().ok)
    with _AsWin32():
        avail = lock.available()
    check("...and refuses honestly without the real msvcrt module "
          "(failure path)",
          not avail.ok and "not reachable" in avail.reason, avail.reason)


# ---------------------------------------------------------------------------
# mic_permission — the ConsentStore
# ---------------------------------------------------------------------------

class FakeConsentApi:
    def __init__(self, value):
        self._value = value
        self.read_key = None

    def read(self, app_key):
        self.read_key = app_key
        return self._value


def check_mic() -> None:
    check("app key drops the drive colon and turns backslashes into #",
          mic._app_key(r"C:\Users\robin\vori.exe")
          == "C#Users#robin#vori.exe")

    granted = mic.WindowsMicPermission(FakeConsentApi("Allow"), r"C:\vori.exe")
    check("Allow reads as granted", granted.state().state == S.MIC_GRANTED)

    denied = mic.WindowsMicPermission(FakeConsentApi("Deny"), r"C:\vori.exe")
    st = denied.state()
    check("Deny reads as denied, with the settings hint attached",
          st.state == S.MIC_DENIED and st.hint == mic._SETTINGS_HINT, st)

    absent = mic.WindowsMicPermission(FakeConsentApi(None), r"C:\vori.exe")
    st = absent.state()
    check("no ConsentStore entry is undetermined, not denied "
          "(the registry key absent — failure path)",
          st.state == S.MIC_UNDETERMINED, st)

    check("available() refuses on a non-Windows target",
          not mic.available().ok)


# ---------------------------------------------------------------------------
# terminal — declared absent
# ---------------------------------------------------------------------------

def check_terminal() -> None:
    avail = terminal.available()
    check("available() always refuses with FR-13's exact sentence",
          not avail.ok
          and avail.reason == "not available on Windows in this release",
          avail.reason)
    ok, msg = raises(AssertionError, terminal.build)
    check("build() is unreachable and says so loudly if ever called", ok, msg)

    sel = select.choose(S.TERMINAL, target="windows-x64")
    check("the real selector reaches Absent for windows terminal, "
          "never an exception (FR-11, FR-12)",
          sel.absent and terminal.REASON in sel.reason, sel.reason)


# ---------------------------------------------------------------------------
# nothing OS-specific leaks into a plain import
# ---------------------------------------------------------------------------

def check_clean_import() -> None:
    forbidden = ["winreg", "msvcrt", "comtypes", "ctypes.windll"]
    probe = (
        "import sys; before=set(sys.modules);"
        "import vori.platform.windows.keepawake, "
        "vori.platform.windows.autostart, vori.platform.windows.devices, "
        "vori.platform.windows.secrets, vori.platform.windows.lock, "
        "vori.platform.windows.mic, vori.platform.windows.terminal;"
        "print(','.join(sorted((set(sys.modules)-before) "
        "& {'winreg','msvcrt','comtypes'})))"
    )
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                        text=True, env=env, timeout=60)
    check("every windows/* module imports cleanly on this Mac, with no "
          "Windows-only library reaching sys.modules",
          r.returncode == 0 and not r.stdout.strip(),
          (r.stdout + r.stderr).strip())


def main() -> int:
    check_keepawake()
    check_autostart()
    check_devices()
    check_secrets()
    check_secrets_legacy_migration()
    check_lock()
    check_mic()
    check_terminal()
    check_clean_import()

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
