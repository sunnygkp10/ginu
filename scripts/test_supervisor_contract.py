"""onboarding 5.9 — the Python half of the supervisor contract (design §3).

    python scripts/test_supervisor_contract.py

The shell's half is tested in Rust (`vori-desktop/src-tauri/src/supervisor.rs`,
`#[cfg(test)]`). This is the other end of the same two promises, and they are
promises rather than implementation details because a supervisor that gets
either one wrong is a session that will not come back:

1. The **`restart` verb** acknowledges before it signals, and writes
   `run/restart-requested` before either — that marker is the only thing that
   stops the shell's crash-loop guard counting a restart somebody asked for as
   the session falling over.
2. A **held vault lock** refuses, by name, with a non-zero exit, so the shell
   can show the reason instead of "no answer on 8765 after 60 s".
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

REPO = pathlib.Path(__file__).resolve().parent.parent

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


# --------------------------------------------------------------------------
# 1. the restart verb
# --------------------------------------------------------------------------

def test_restart_verb(home: pathlib.Path) -> None:
    """Drive `VerbServer` directly against a scratch home.

    The server is the unit under test, not the session: `_restart` signals its
    own process, and a test that let it do that would kill the test runner. So
    the signal is caught here and the ordering — marker, then ack, then signal
    — is what gets asserted.
    """
    print("\n\033[1mthe restart verb (design §3.5)\033[0m\n")

    os.environ["VORI_HOME"] = str(home)
    from vori import ipc, workers  # noqa: E402  (after VORI_HOME)
    from vori.storage import paths  # noqa: E402

    # `SOCKET_PATH` is resolved at import time from the home, so point the
    # server at this run's scratch copy explicitly.
    sock_path = str(home / "run" / "session.sock")
    workers.SOCKET_PATH = sock_path

    fired: list[float] = []
    original = os.kill

    def fake_kill(pid: int, sig: int) -> None:
        if pid == os.getpid() and sig == signal.SIGINT:
            fired.append(time.time())
            return
        original(pid, sig)

    workers.os.kill = fake_kill
    try:
        server = workers.VerbServer(pool=None)  # the verb never touches it
        server.start()
        time.sleep(0.1)

        marker = paths.home() / "run" / "restart-requested"
        check(not marker.exists(), "no restart marker before the verb")

        s = ipc.connect(sock_path, timeout=5)
        s.sendall(json.dumps({"verb": "restart"}).encode() + b"\n")
        raw = s.makefile("r").readline()
        reply = json.loads(raw)

        check(reply.get("ok") is True, f"the verb acks: {reply}")
        # The ack has to arrive first. If the signal went first, a caller
        # would see its connection drop and have to guess whether that meant
        # the restart was accepted or the session crashed being asked.
        check(not fired, "the ack arrives before the signal")
        check(marker.exists(),
              "run/restart-requested is written before the signal")

        deadline = time.time() + 3
        while not fired and time.time() < deadline:
            time.sleep(0.05)
        check(bool(fired), "SIGINT is delivered to the session's own pid")

        server.stop()
    finally:
        workers.os.kill = original


# --------------------------------------------------------------------------
# 2. a held vault lock
# --------------------------------------------------------------------------

def test_held_lock(home: pathlib.Path) -> None:
    """A second session on a locked vault must refuse in words, at exit
    code 2 exactly (design §3.3, §5.4; onboarding task 1.4).

    The contract lives in `VoiceSession.run()` (`session.py`), which catches
    `VaultLockHeld` and raises `SystemExit(2)` with the reason as the last
    line — that is what lets the supervisor show the reason instead of
    "no answer on 8765 after 60 s". A bare `bootstrap.start()` call raises
    the same exception uncaught, which Python turns into exit code 1 and a
    traceback; that would test the wrong door, so this spawns a real
    session the same way `test_vault_refusal_exit.py` already proves exit
    2 for, and holds the lock from this process rather than a subprocess so
    the lock is guaranteed held before the session starts.
    """
    print("\n\033[1ma held vault lock (design §3.3, §13)\033[0m\n")

    import fcntl

    lock_path = home / "vault.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        env = dict(os.environ)
        env["VORI_HOME"] = str(home)
        env["PYTHONPATH"] = str(REPO)
        env["VORI_TRIGGERS"] = "0"
        runner = (
            "import sys; sys.path.insert(0, %r)\n"
            "from vori.session import VoiceSession\n"
            "VoiceSession(text_mode=True, no_ears=True).run()\n" % str(REPO)
        )
        proc = subprocess.run(
            [sys.executable, "-c", runner],
            capture_output=True, text=True, env=env, timeout=120,
        )
        output = (proc.stdout + proc.stderr).strip()
        check(proc.returncode == 2,
              f"a held lock exits with code 2 exactly (got {proc.returncode})")
        check("already running" in output.lower(),
              "the refusal names the reason, so the log tail carries it")
    finally:
        os.close(fd)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="vori-supcontract-") as tmp:
        home = pathlib.Path(tmp) / "home"
        home.mkdir(parents=True)
        test_restart_verb(home)
        test_held_lock(home)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall good\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
