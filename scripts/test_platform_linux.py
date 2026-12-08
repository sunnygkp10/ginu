#!/usr/bin/env python3
"""T2.3 — the Linux implementations of the platform seam's six services.

Same discipline as `test_platform_windows.py`: every service class is
driven against a fake OS layer, and every one gets its failure path
checked (no systemd-inhibit, the lock already held, no secret service
running, no capture device visible, tmux missing). `linux/lock.py` is the
one module where the real mechanism — POSIX `flock` — genuinely runs on
this Mac too, so its failure path is exercised through the real syscall,
not a fake.

Run:  python scripts/test_platform_linux.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.platform import services as S  # noqa: E402
from vori.platform.linux import (autostart, devices, keepawake, lock, mic,  # noqa: E402
                                  secrets, terminal)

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


class _AsLinux:
    def __enter__(self):
        self._orig = sys.platform
        sys.platform = "linux"
        return self

    def __exit__(self, *a):
        sys.platform = self._orig


def _on_darwin(fn):
    """Call `fn` as if on a Mac -- the "non-Linux target" these refusals are
    about must be stated, not inherited from whatever host runs the suite
    (on a Linux host an unpatched call is the Linux case, and rightly accepts)."""
    orig = sys.platform
    sys.platform = "darwin"
    try:
        return fn()
    finally:
        sys.platform = orig


# ---------------------------------------------------------------------------
# keep_awake — systemd-inhibit
# ---------------------------------------------------------------------------

class FakeProc:
    def __init__(self):
        self.alive = True
        self.terminated = False

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.terminated = True
        self.alive = False

    def wait(self, timeout=None):
        return 0


def check_keepawake() -> None:
    spawned = []

    def fake_spawn():
        p = FakeProc()
        spawned.append(p)
        return p

    ka = keepawake.LinuxKeepAwake(fake_spawn)
    ka.hold()
    check("hold() spawns systemd-inhibit", len(spawned) == 1)
    ka.hold()
    check("hold() again while the child is alive spawns nothing new "
          "(idempotent assertion)", len(spawned) == 1)
    ka.drop()
    check("drop() terminates the held child", spawned[0].terminated)

    spawned[0].alive = False  # simulate the inhibitor being reaped
    ka2 = keepawake.LinuxKeepAwake(fake_spawn)
    ka2._proc = spawned[0]
    ka2.hold()
    check("hold() re-takes the assertion when the previous child died "
          "(respawn, not a silent no-op)", len(spawned) == 2)

    with _AsLinux():
        import shutil
        orig_which = shutil.which
        shutil.which = lambda name: None
        try:
            avail = keepawake.available()
        finally:
            shutil.which = orig_which
    check("available() refuses when systemd-inhibit is not installed "
          "(failure path)",
          not avail.ok and "systemd-inhibit" in avail.reason, avail.reason)

    check("available() refuses on a non-Linux target",
          not _on_darwin(keepawake.available).ok)


# ---------------------------------------------------------------------------
# autostart — an XDG autostart entry
# ---------------------------------------------------------------------------

def check_autostart() -> None:
    with tempfile.TemporaryDirectory() as d:
        autostart_dir = os.path.join(d, "autostart")
        a = autostart.LinuxAutostart(autostart_dir)

        st = a.status()
        check("status() with no .desktop file is honestly not enabled "
              "(failure path)", st.enabled is False and st.loaded is False)

        os.makedirs(autostart_dir, exist_ok=True)
        old_file = os.path.join(autostart_dir, "vori.desktop")
        open(old_file, "w").write("[Desktop Entry]\nExec=/old\n")
        st = a.enable([sys.executable, "--flag with space"], workdir=d)
        check("enable() removes the pre-rename vori.desktop",
              not os.path.exists(old_file))
        content = open(os.path.join(autostart_dir, "ginu.desktop")).read()
        check("enable() writes an Exec= line with the quoted argument",
              r"--flag\ with\ space" in content, content)
        check("enable() records the workdir as Path=",
              f"Path={d}" in content, content)
        check("status() after enable() reports enabled and loaded equal",
              st.enabled and st.loaded)
        check("status() finds the real interpreter and reports no breakage",
              st.broken_reason == "", st.broken_reason)

        with open(os.path.join(autostart_dir, "ginu.desktop"), "w") as f:
            f.write("[Desktop Entry]\nExec=/no/such/binary\n")
        st = a.status()
        check("status() reports broken_reason when the recorded exe is gone",
              "no longer exists" in st.broken_reason, st.broken_reason)

        st = a.disable()
        check("disable() removes the file", st.enabled is False)
        st2 = a.disable()
        check("disable() is idempotent when nothing is there to remove",
              st2.enabled is False)

    check("available() refuses on a non-Linux target",
          not _on_darwin(autostart.available).ok)


# ---------------------------------------------------------------------------
# device_changes — pactl / PipeWire-Pulse
# ---------------------------------------------------------------------------

class FakePactl:
    def __init__(self, sink="alsa_output.pci-0000_00.analog-stereo",
                 source="alsa_input.pci-0000_00.analog-stereo"):
        self._sink = sink
        self._source = source
        self.subscribed = 0
        self.unsubscribed = 0

    def default_sink(self):
        return self._sink

    def default_source(self):
        return self._source

    def description(self, kind, name):
        return {"sinks": "Built-in Audio Analog Stereo",
                "sources": "Built-in Audio Analog Stereo"}.get(kind, name)

    def subscribe(self, on_event):
        self.subscribed += 1
        return object()

    def unsubscribe(self, handle):
        self.unsubscribed += 1


def check_devices() -> None:
    api = FakePactl()
    d = devices.LinuxDeviceChanges(api)
    d.start(lambda: None)
    d.start(lambda: None)
    check("start() subscribes exactly once", api.subscribed == 1)
    d.stop()
    d.stop()
    check("stop() unsubscribes exactly once", api.unsubscribed == 1)

    pair = d.current()
    check("current() resolves the default sink/source into DeviceRefs",
          pair.output.id == api._sink and pair.input.id == api._source
          and pair.output.name == "Built-in Audio Analog Stereo")

    empty = devices.LinuxDeviceChanges(FakePactl(sink=None, source=None))
    pair2 = empty.current()
    check("no default sink or source reports why, not a crash "
          "(no capture device visible — failure path)",
          pair2.output is None and pair2.input is None
          and "no default sink" in pair2.why, pair2.why)

    with _AsLinux():
        import shutil
        orig_which = shutil.which
        shutil.which = lambda name: None
        try:
            avail = devices.available()
        finally:
            shutil.which = orig_which
    check("available() refuses when pactl is not installed (failure path)",
          not avail.ok and "pactl not found" in avail.reason, avail.reason)

    check("available() refuses on a non-Linux target",
          not _on_darwin(devices.available).ok)


# ---------------------------------------------------------------------------
# secrets — keyring / Secret Service
# ---------------------------------------------------------------------------

class FakeKeyringApi:
    def __init__(self, backend="keyring.backends.SecretService.Keyring", fail=False):
        self._backend = backend
        self._store: dict[tuple, str] = {}
        self._fail = fail

    def backend_id(self):
        return self._backend

    def get(self, service, ref):
        if self._fail:
            raise RuntimeError("no secret service running")
        return self._store.get((service, ref))

    def set(self, service, ref, value):
        if self._fail:
            raise RuntimeError("no secret service running")
        self._store[(service, ref)] = value

    def delete(self, service, ref):
        if self._fail:
            raise RuntimeError("gone")
        self._store.pop((service, ref), None)


def check_secrets_legacy_migration() -> None:
    """Secrets stored under the old keyring service 'secrets' must survive."""
    api = FakeKeyringApi()
    sec = secrets.LinuxSecrets(api)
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
          secrets.LinuxSecrets(nw).get("ginu/d") == "keep-me")
    check("...and leaves the legacy entry in place",
          nw._store.get(("secrets", "ginu/d")) == "keep-me")


def check_secrets() -> None:
    api = FakeKeyringApi()
    sec = secrets.LinuxSecrets(api)
    check("id is the backend keyring actually discovered",
          sec.id == "keyring.backends.SecretService.Keyring")
    sec.set("ginu/openai/key", "sk-fake")
    check("round trip through the fake vault",
          sec.get("ginu/openai/key") == "sk-fake")
    sec.delete("ginu/openai/key")
    check("delete() then get() is None, not an error",
          sec.get("ginu/openai/key") is None)

    failing = secrets.LinuxSecrets(FakeKeyringApi(fail=True))
    ok, msg = raises(S.KeychainUnavailable, failing.get, "ginu/x/y")
    check("get() surfaces a dead credential store as KeychainUnavailable "
          "(the Secret Service not running — failure path)", ok, msg)

    # `_probe()` is the real function `available()`/`build()` call; drive it
    # against keyring's own no-op fail backend to prove the module's actual
    # detection logic, not just the injected fake.
    import keyring
    from keyring.backends.fail import Keyring as FailBackend
    orig_get_keyring = keyring.get_keyring
    keyring.get_keyring = lambda: FailBackend()
    try:
        ok, msg = raises(S.KeychainUnavailable, secrets._probe)
        check("_probe() itself recognises keyring's fail backend as no "
              "secret service running (failure path, real logic)", ok, msg)
    finally:
        keyring.get_keyring = orig_get_keyring

    check("available() refuses on a non-Linux target",
          not _on_darwin(secrets.available).ok)


# ---------------------------------------------------------------------------
# file_lock — POSIX flock (the real syscall; this Mac has it too)
# ---------------------------------------------------------------------------

def check_lock() -> None:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "sub", "vault.lock")
        fl = lock.LinuxFileLock()
        handle = fl.acquire(path)
        check("acquire() makes the parent directory and the lock file",
              os.path.isfile(path))

        ok, msg = raises(S.LockHeld, lock.LinuxFileLock().acquire, path)
        check("a second acquire() on the same path raises LockHeld while "
              "the first is held (failure path, real flock)", ok, msg)

        handle.release()
        handle2 = lock.LinuxFileLock().acquire(path)
        check("after release(), the path can be acquired again", True)
        handle2.release()

    check("available() refuses on a non-Linux target",
          not _on_darwin(lock.available).ok)


# ---------------------------------------------------------------------------
# mic_permission — no_prompt
# ---------------------------------------------------------------------------

def check_mic() -> None:
    present = mic.LinuxMicPermission(lambda: ["0\talsa_input.foo\t..."])
    st = present.state()
    check("a visible capture device reports no_prompt with no detail",
          st.state == S.MIC_NO_PROMPT and st.detail == "", st)

    empty = mic.LinuxMicPermission(lambda: [])
    st2 = empty.state()
    check("no capture device visible is reported by name "
          "(failure path)",
          st2.state == S.MIC_NO_PROMPT
          and "no capture device visible" in st2.detail, st2)

    check("available() refuses on a non-Linux target",
          not _on_darwin(mic.available).ok)


# ---------------------------------------------------------------------------
# terminal — the tmux-backed ShellManager
# ---------------------------------------------------------------------------

class FakePreflight:
    def __init__(self, ok, hint=""):
        self.ok = ok
        self.hint = hint


def check_terminal() -> None:
    calls = []

    def fake_manager_factory():
        calls.append(1)
        return object()

    ok_pre = lambda: FakePreflight(True)
    t = terminal.LinuxTerminal(preflight=ok_pre, manager_factory=fake_manager_factory)
    check("available() passes through an ok preflight", t.available().ok)
    m1 = t.manager()
    m2 = t.manager()
    check("manager() builds the real object once and memoises it",
          m1 is m2 and len(calls) == 1)

    missing = FakePreflight(False, hint="tmux not found — install it: brew install tmux")
    t2 = terminal.LinuxTerminal(preflight=lambda: missing,
                                 manager_factory=fake_manager_factory)
    avail = t2.available()
    check("available() reports tmux missing by name, not a raw failure "
          "(failure path)",
          not avail.ok and "tmux not found" in avail.reason, avail.reason)

    check("available() refuses on a non-Linux target",
          not _on_darwin(terminal.available).ok)


# ---------------------------------------------------------------------------
# nothing OS-specific leaks into a plain import
# ---------------------------------------------------------------------------

def check_clean_import() -> None:
    forbidden = {"winreg", "msvcrt", "comtypes"}
    probe = (
        "import sys; before=set(sys.modules);"
        "import vori.platform.linux.keepawake, "
        "vori.platform.linux.autostart, vori.platform.linux.devices, "
        "vori.platform.linux.secrets, vori.platform.linux.lock, "
        "vori.platform.linux.mic, vori.platform.linux.terminal;"
        "print(','.join(sorted((set(sys.modules)-before) "
        "& {'winreg','msvcrt','comtypes'})))"
    )
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                        text=True, env=env, timeout=60)
    check("every linux/* module imports cleanly on this Mac, with no "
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
