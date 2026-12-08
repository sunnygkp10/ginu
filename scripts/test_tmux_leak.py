"""No process this suite starts may outlive the run — including after `kill -9`.

This is the acceptance test for `scripts/tmux_testkit.py`. It is not a test of
teardown: teardown is the easy case and the one that was never broken. It kills
the owning Python the way a long task's timeout or an impatient `pkill -9`
kills it — with no chance for `finally`, `atexit` or a signal handler to run —
and then asserts the machine is clean anyway.
The bug it exists for: two orphaned test tmux servers were found
aged 18 h and 8 h, each rendering an infinite `yes` at 100 % of a core, beside
~200 stale `vori-test-*` socket files. tmux daemonises, so it survives its
parent by design, and nothing in the test process can promise otherwise.

    python scripts/test_tmux_leak.py
"""

from __future__ import annotations

import atexit
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from vori.config import CFG  # noqa: E402

import tmux_testkit as kit  # noqa: E402

FAILS: list[str] = []
CHECKS = [0]
_children: list[subprocess.Popen] = []


def _reap(proc: subprocess.Popen) -> None:
    """SIGKILL and wait. The child's own watchdog then takes its tmux server
    down within a second — that is the mechanism under test, used here as a
    working part."""
    try:
        proc.kill()
        proc.wait(timeout=10)
    except Exception:
        pass


@atexit.register
def _reap_all() -> None:
    for proc in _children:
        if proc.poll() is None:
            _reap(proc)


def check(ok: bool, what: str, detail: str = "") -> None:
    CHECKS[0] += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"   \033[2m{detail}\033[0m" if detail else ""))
    if not ok:
        FAILS.append(what)


def section(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m")


# ---------------------------------------------------------------------------
# process bookkeeping — by PID, never by pattern
# ---------------------------------------------------------------------------
# `pgrep -f <token>` is the obvious way to look for a stray `yes` and it is
# wrong here: this file's own argv and the shells around it contain the token
# too, so the pattern matches the watcher as well as the watched. Everything
# below identifies processes by PID, walked down from the pane's own pid.

def _proc_table() -> list[tuple[int, int, str]]:
    r = subprocess.run(["ps", "-eo", "pid=,ppid=,comm="],
                       capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out.append((int(parts[0]), int(parts[1]), parts[2]))
    return out


def descendants(root: int) -> list[tuple[int, str]]:
    table = _proc_table()
    kids: dict[int, list[tuple[int, str]]] = {}
    for pid, ppid, comm in table:
        kids.setdefault(ppid, []).append((pid, comm))
    found, queue = [], [root]
    while queue:
        for pid, comm in kids.get(queue.pop(), []):
            found.append((pid, comm))
            queue.append(pid)
    return found


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def server_up(sock: str) -> bool:
    r = subprocess.run([CFG.TMUX_BIN, "-L", sock, "list-sessions"],
                       capture_output=True, timeout=5.0)
    return r.returncode == 0


def wait_for(pred, timeout: float, step: float = 0.25) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def pane_pid(sock: str, session: str) -> int:
    r = subprocess.run([CFG.TMUX_BIN, "-L", sock, "list-panes",
                        "-t", session, "-F", "#{pane_pid}"],
                       capture_output=True, text=True, timeout=5.0)
    return int(r.stdout.split()[0])


# ---------------------------------------------------------------------------
# the child — a stand-in for any test that starts the busy-shell fixture
# ---------------------------------------------------------------------------

def send_keys(sock: str, session: str, text: str) -> None:
    subprocess.run([CFG.TMUX_BIN, "-L", sock, "send-keys", "-t", session,
                    text, "Enter"], check=True, timeout=15.0)


def pane_text(sock: str, session: str) -> str:
    r = subprocess.run([CFG.TMUX_BIN, "-L", sock, "capture-pane", "-p",
                        "-t", session], capture_output=True, text=True,
                       timeout=5.0)
    return r.stdout


def await_prompt(sock: str, session: str) -> bool:
    """Wait until the pane's shell is actually reading its tty.

    A freshly created session is not ready the instant `new-session` returns:
    zsh is still sourcing rc files, and until it reads the tty the keys are
    only *echoed* by the line discipline, never run. Measured — it made the
    flood fail to start about a third of the time, with the pane showing the
    command sitting there unexecuted. "Sleep a bit and hope" is what produces
    flaky tests, so this is a real handshake.

    The quoting is the load-bearing part. A naive `echo VORIRDY0` matches its
    own echoed command line and reports ready while the shell is still asleep
    — the first version of this function did exactly that. Splitting the
    marker with `''` means the typed line and the shell's output are different
    strings, so a match can only come from a shell that actually ran it."""
    for n in range(40):
        marker = f"VORIRDY{n}"
        send_keys(sock, session, f"echo VORI''RDY{n}")
        if wait_for(lambda: marker in pane_text(sock, session), 1.0, step=0.05):
            return True
    return False


def child_main() -> int:
    """Arm the kit exactly as a real test does, start the busy shell, report
    the PIDs it created on stdout, then block forever waiting to be killed."""
    sock = kit.private_socket()
    session = f"vori-leakprobe{os.getpid()}"
    subprocess.run(
        [CFG.TMUX_BIN, "-L", sock, "-f",
         os.path.join("vori", "shell", "vori.tmux.conf"),
         "new-session", "-d", "-s", session, "-x", "80", "-y", "24", "-c", "/tmp"],
        check=True, timeout=15.0)
    ppid = pane_pid(sock, session)
    ready = await_prompt(sock, session)
    send_keys(sock, session, kit.busy_command(token="vorileak"))
    yeses: list[int] = []
    deadline = time.time() + 10.0
    while time.time() < deadline and not yeses:
        yeses = [p for p, comm in descendants(ppid) if comm.endswith("yes")]
        time.sleep(0.05)
    print(json.dumps({
        "sock": sock, "session": session, "pane_pid": ppid, "yes": yeses,
        # Only read when something went wrong, and worth every byte then: an
        # empty `yes` list is otherwise indistinguishable between "the keys
        # were dropped", "the shell never started" and "ps lied".
        "ready": ready, "kids": descendants(ppid),
        "pane": pane_text(sock, session).strip().splitlines()[-3:],
    }), flush=True)
    while True:
        time.sleep(3600)


def start_child() -> tuple[subprocess.Popen, dict]:
    """Spawn a child that owns a private socket and a flooding pane.

    The `finally` is not decoration. This file is itself a test that starts
    processes, and an early `raise` here once left a child — and its tmux
    server — running after the run had failed and exited, which is exactly
    the class of bug being fixed. A test for a leak may not leak."""
    proc = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--child"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        cwd=str(pathlib.Path(__file__).resolve().parent.parent))
    _children.append(proc)
    ok = False
    try:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("the child never reported a socket")
        info = json.loads(line)
        if not info["yes"]:
            # Not tolerated: an empty PID list would make every "no `yes` left"
            # assertion below vacuously true, which is the one way this test
            # could pass while the leak it exists for is wide open.
            raise RuntimeError(f"the child never started its flood: {info}")
        ok = True
        return proc, info
    finally:
        if not ok:
            _reap(proc)


def assert_clean(info: dict, *, within: float, label: str) -> None:
    """The whole requirement, in one place: no server, no `yes`, no socket."""
    sock, yeses = info["sock"], info["yes"]
    path = kit.socket_path(sock)
    gone = wait_for(
        lambda: not server_up(sock) and not any(alive(p) for p in yeses)
        and not path.exists(),
        within)
    took = "within" if gone else "NOT within"
    check(not server_up(sock), f"{label}: no tmux server on the test socket")
    check(not any(alive(p) for p in yeses),
          f"{label}: no `yes` process left", f"pids {yeses}")
    check(not path.exists(), f"{label}: no stale socket file",
          str(path))
    check(gone, f"{label}: clean {took} {within:.0f}s")


def main() -> int:
    print("\n\033[1mtest processes do not outlive the run "
          "(scripts/tmux_testkit.py)\033[0m")

    # ---- the case the whole design exists for --------------------------------
    section("SIGKILL of the owner — no teardown of any kind runs")
    proc, info = start_child()
    ppid = info["pane_pid"]
    check(server_up(info["sock"]), "the child's tmux server is up",
          info["sock"])
    check(bool(info["yes"]) and all(alive(p) for p in info["yes"]),
          "the busy shell is flooding the pane", f"yes pids {info['yes']}")
    check(kit.socket_path(info["sock"]).exists(), "its socket file exists")
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=10)
    check(not alive(proc.pid), "the owning Python is gone, with no teardown")
    # Before the fix this server lived for 18 h. 20 s is chosen so the byte
    # bound cannot quietly satisfy the assertion on the watchdog's behalf:
    # the default 800 MB takes ~28 s to drain, so anything passing inside
    # 20 s was killed by layer 2, not by layer 1 running out of `yes`.
    assert_clean(info, within=20.0, label="after kill -9")
    check(not descendants(ppid), "and nothing is left under the pane pid",
          str(descendants(ppid)))

    # ---- the ordinary signal, which must still take the fast path ------------
    section("SIGTERM of the owner — the handler turns it into a clean exit")
    proc, info = start_child()
    check(server_up(info["sock"]), "the child's tmux server is up",
          info["sock"])
    proc.terminate()
    proc.wait(timeout=15)
    assert_clean(info, within=15.0, label="after SIGTERM")

    # ---- layer 1 on its own, with nothing helping it -------------------------
    section("the busy command is bounded even if the server survives")
    sock = kit.private_socket()
    session = f"vori-leakbound{os.getpid()}"
    subprocess.run([CFG.TMUX_BIN, "-L", sock, "-f",
                    os.path.join("vori", "shell", "vori.tmux.conf"),
                    "new-session", "-d", "-s", session,
                    "-x", "80", "-y", "24", "-c", "/tmp"],
                   check=True, timeout=15.0)
    try:
        ppid = pane_pid(sock, session)
        check(await_prompt(sock, session), "the probe pane reaches a prompt")
        send_keys(sock, session, kit.busy_command(token="voribound",
                                                 megabytes=150))
        started = wait_for(
            lambda: any(c.endswith("yes") for _p, c in descendants(ppid)), 10.0,
            step=0.05)
        check(started, "the flood starts")
        # Nothing is killed here: the server stays up on purpose, which is
        # exactly the orphan's situation. Only the fixture's own bound applies.
        # 150 MB at the ~28 MB/s an unattached pane sustains is a few seconds.
        stopped = wait_for(
            lambda: not any(c.endswith("yes") for _p, c in descendants(ppid)), 30.0)
        check(stopped, "and stops by itself at its own bound, server untouched")
        check(server_up(sock), "the server really was still up the whole time")
    finally:
        kit.release(sock)

    # ---- the guardrail that keeps the user's real shells alive ---------------
    section("the sweep cannot touch anything that is not vori-test-*")
    d = kit.socket_dir()
    check(kit._sweepable(d / "default", now=time.time()) is None,
          "the default socket is never sweepable")
    check(kit._sweepable(d / "probetest", now=time.time()) is None,
          "nor is an unrelated hand-made socket")
    raised = None
    try:
        kit._kill_server("default")
    except AssertionError as e:
        raised = e
    check(raised is not None,
          "and kill-server on `default` is an assertion, not a mistake")

    # ---- the sweep does not eat a sibling worktree's live run ----------------
    section("a sweep leaves another run's live socket alone")
    proc, info = start_child()
    try:
        taken = [n for n, _why in kit.sweep()]
        check(info["sock"] not in taken,
              "a live PID-named socket survives a concurrent sweep",
              info["sock"])
        check(server_up(info["sock"]), "...and its server is still running")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
    assert_clean(info, within=15.0, label="after the sweep test")

    n = CHECKS[0]
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    for f in FAILS:
        print(f"    \033[31m✗\033[0m {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.exit(child_main())
    sys.exit(main())
