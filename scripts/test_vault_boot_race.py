#!/usr/bin/env python3
"""A fresh Windows box refused to boot against its own vault lock.

GitHub run 36818507273 (windows-arm64 launch smoke): one vori-desktop, one
engine spawn, no other python — and the engine's log said

    continuity: fresh (missing)
    Another vori is already running against this vault.

The "other vori" was the same process. The window's Prereqs screen sends
`onboarding_recheck` the instant it mounts (and every 5s), and
`onboarding.acts.recheck` retried `_work_boot()` on a thread whenever
`session._work` was still None. On a fresh runner it is None for seconds:
`start()` serves the socket first, then sits in `preimport.join()` while
torch imports cold. So the recheck thread took the vault lock, and when
`start()` reached its own `_work_boot()` the lock was held by a different
handle in the same process — `msvcrt.locking` is per-handle exactly as
`flock` is per open file — and the boot exited 2.

This test reproduces that against the Windows lock implementation itself
(`windows.lock._real_api()` over a fake `msvcrt` with per-handle LockFile
semantics), in a real session over a real websocket:

  1. the Windows lock's own contract: a fresh file locks, a second handle
     in the same process is refused, release hands it back
  2. a page that sends `onboarding_recheck` while `start()` is still
     waiting on the model pre-import must not cost the session its vault
  3. the real two-voris refusal still holds: a lock taken by someone else
     before boot still ends `start()` with `VaultLockHeld`

    python scripts/test_vault_boot_race.py
"""
from __future__ import annotations

import errno
import os
import pathlib
import sys
import tempfile
import threading
import time
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


# ---------------------------------------------------------------------------
# msvcrt, as far as LockFile is concerned
# ---------------------------------------------------------------------------

def fake_msvcrt() -> types.ModuleType:
    """`msvcrt.locking` with Windows' own rules: a byte-range lock belongs to
    the handle that took it, so a second handle on the same file is refused
    even inside the same process, and re-locking a held region through the
    same handle is refused too (LockFile does not nest)."""
    m = types.ModuleType("msvcrt")
    m.LK_UNLCK, m.LK_LOCK, m.LK_NBLCK, m.LK_RLCK, m.LK_NBRLCK = 0, 1, 2, 3, 4
    held: dict[tuple, int] = {}
    guard = threading.Lock()

    def locking(fd: int, mode: int, nbytes: int) -> None:
        st = os.fstat(fd)
        key = (st.st_dev, st.st_ino, os.lseek(fd, 0, os.SEEK_CUR), nbytes)
        with guard:
            if mode == m.LK_UNLCK:
                if held.get(key) != fd:
                    raise OSError(errno.EACCES, "region not locked by this handle")
                del held[key]
                return
            if key in held:
                raise OSError(errno.EACCES, "Permission denied")
            held[key] = fd

    m.locking = locking
    m.held = held
    return m


def windows_lock():
    """A `WindowsFileLock` over the real `_real_api()`, with the fake
    `msvcrt` standing in for the one this machine does not have."""
    from vori.platform.windows import lock as winlock
    saved = sys.modules.get("msvcrt")
    sys.modules["msvcrt"] = fake_msvcrt()
    try:
        return winlock.WindowsFileLock(winlock._real_api())
    finally:
        if saved is None:
            sys.modules.pop("msvcrt", None)
        else:
            sys.modules["msvcrt"] = saved


def check_windows_lock_contract() -> None:
    from vori.platform import services as S
    print("\nthe Windows lock itself (msvcrt.locking, per-handle)")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "vori", "vault.lock")
        lk = windows_lock()
        try:
            h = lk.acquire(path)
            ok = True
        except S.LockHeld as e:
            h, ok = None, False
            check(False, "a fresh file locks", str(e))
        if ok:
            check(True, "a fresh file locks")
            check(os.path.getsize(path) == 1,
                  "…after writing the one byte locking() needs",
                  str(os.path.getsize(path)))
        try:
            lk.acquire(path)
            check(False, "a second handle in the same process is refused")
        except S.LockHeld:
            check(True, "a second handle in the same process is refused")
        if h is not None:
            h.release()
        try:
            lk.acquire(path).release()
            check(True, "release hands the lock back")
        except S.LockHeld as e:
            check(False, "release hands the lock back", str(e))


# ---------------------------------------------------------------------------
# the session, raced the way the window races it
# ---------------------------------------------------------------------------

def boot_racing_recheck(tmp: str, *, foreign_lock: bool = False,
                        past_the_gate: bool = False) -> dict:
    """Start a real session whose model pre-import is held open, send the
    page's `onboarding_recheck` while it is, then let it go.

    Returns what happened: the exception `start()` ended with (or None),
    every thread that took the vault lock, and whether Work came up.

    `past_the_gate` lets the recheck through as though `start()` had
    already made its attempt, so the boot it starts really does overlap
    `start()`'s — the second line of defence, `_work_boot`'s mutex, is
    then the only thing standing between the two."""
    from test_fresh_home_boot import Client

    from vori import session as session_mod
    from vori.config import CFG
    from vori.platform import services as S
    from vori.state import memmeta, runtime
    from vori.storage import bootstrap

    CFG.VAULT = True
    CFG.STATE_STORE = True
    CFG.STATE_SERVER = True
    CFG.STATE_PORT = 0
    CFG.TRIGGERS = False
    CFG.WORKERS = False
    CFG.REMOTE = False
    CFG.VERIFY = False
    CFG.STATE_DIR = os.path.join(tmp, "state")
    CFG.TRANSCRIPT_DIR = os.path.join(tmp, "recordings")
    CFG.WORKDIR = tmp
    memmeta.NOTES_DIR = os.path.join(tmp, "notes")
    memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
    runtime.reset()

    # The Windows lock under the bootstrap, instead of this Mac's flock.
    lk = windows_lock()
    real_use = bootstrap.platform_select.use
    bootstrap.platform_select.use = (
        lambda svc: lk if svc == S.FILE_LOCK else real_use(svc))

    took: list[str] = []
    handles: list = []
    lock_taken = threading.Event()
    main_attempting = threading.Event()
    real_take = bootstrap._take_lock

    def take(path):
        name = threading.current_thread().name
        if name.startswith("boot"):
            main_attempting.set()
        handle = real_take(path)
        took.append(name)
        handles.append(handle)
        lock_taken.set()
        if not name.startswith("boot"):
            # Hold the boot open the way a cold import holds it on a fresh
            # runner, so `start()` arrives while this one is mid-flight.
            main_attempting.wait(10)
            time.sleep(0.5)
        return handle
    bootstrap._take_lock = take

    gate = threading.Event()
    real_preload = session_mod.preload_model_stack
    session_mod.preload_model_stack = lambda: gate.wait(60)

    foreign = None
    if foreign_lock:
        foreign = lk.acquire(str(pathlib.Path(os.environ["VORI_HOME"])
                                 / "vault.lock"))

    out: dict = {"raised": None, "took": took, "work": False,
                 "recheck_acked": False}
    sess = session_mod.VoiceSession(text_mode=True, no_ears=True)
    if past_the_gate:
        sess._vault_boot_attempted = True

    def run():
        try:
            sess.start()
        except BaseException as e:      # noqa: BLE001 — the result
            out["raised"] = e

    t = threading.Thread(target=run, name="boot-race", daemon=True)
    client = None
    try:
        t.start()
        deadline = time.time() + 120
        while time.time() < deadline and t.is_alive():
            srv = getattr(sess, "_state_server", None)
            # The port is live from the constructor; the act the page sends
            # is registered a few calls later. Landing in that gap gets
            # "no such act" with no rid, which is not the race under test.
            if (srv is not None and getattr(srv, "port", 0)
                    and "onboarding_recheck" in getattr(srv, "_acts", {})):
                break
            time.sleep(0.05)
        srv = getattr(sess, "_state_server", None)
        if srv is not None and t.is_alive():
            client = Client(srv.port)
            client.send({"type": "have", "versions": {}})
            client.until(lambda m: m.get("type") == "hello", timeout=15)
            ack = client.act("onboarding_recheck")
            out["recheck_acked"] = bool(ack and ack.get("ok"))
            # On the broken build the recheck thread has the lock within
            # moments; on the fixed one it never boots early, so this just
            # times out.
            lock_taken.wait(3)
        gate.set()
        t.join(240)
        out["alive"] = t.is_alive()
        out["work"] = getattr(sess, "_work", None) is not None
    finally:
        gate.set()
        if client is not None:
            client.close()
        try:
            sess.shutdown()
        except Exception:       # noqa: BLE001
            pass
        for h in handles:
            try:
                h.release()
            except OSError:
                pass
        if foreign is not None:
            foreign.release()
        bootstrap._take_lock = real_take
        bootstrap.platform_select.use = real_use
        session_mod.preload_model_stack = real_preload
    return out


def main() -> int:
    print("\n\033[1ma fresh Windows box booting against its own lock\033[0m")
    check_windows_lock_contract()

    from vori.storage import bootstrap

    with tempfile.TemporaryDirectory() as scratch:
        fake_home = os.path.join(scratch, "home")
        os.makedirs(fake_home)
        os.environ["HOME"] = fake_home

        print("\nthe page's recheck lands while start() is still importing")
        vori_home = os.path.join(scratch, "vori-race")
        os.environ["VORI_HOME"] = vori_home
        r = boot_racing_recheck(vori_home)
        check(r["recheck_acked"], "the page's recheck was acked")
        check(not r.get("alive"), "start() finished")
        check(r["raised"] is None,
              "start() did not refuse against its own lock",
              repr(r["raised"]))
        check(r["work"], "…and the vault and Work came up")
        check(r["took"] == ["boot-race"],
              "the vault lock was taken exactly once, by start()'s own boot "
              "rather than the page's recheck", str(r["took"]))

        print("\n…and if a recheck boot does overlap start()'s, they queue")
        vori_home = os.path.join(scratch, "vori-overlap")
        os.environ["VORI_HOME"] = vori_home
        r = boot_racing_recheck(vori_home, past_the_gate=True)
        check(r["raised"] is None,
              "start() waits for the boot in flight instead of refusing",
              repr(r["raised"]))
        check(r["work"], "…and the vault and Work came up")
        check(r["took"] == ["onboarding-recheck"],
              "the lock was taken once, by the boot that got there first",
              str(r["took"]))

        print("\na real second vori is still refused")
        vori_home = os.path.join(scratch, "vori-held")
        os.environ["VORI_HOME"] = vori_home
        r = boot_racing_recheck(vori_home, foreign_lock=True)
        check(isinstance(r["raised"], bootstrap.VaultLockHeld),
              "start() ends with VaultLockHeld when another handle holds "
              "the lock", repr(r["raised"]))
        check(not r["work"], "…and no Work against a vault it does not hold")

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
