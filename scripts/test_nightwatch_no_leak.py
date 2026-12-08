"""A test run leaves no night watcher behind, and a watcher cannot outlive
its home or its pid file; a new session does not adopt a watcher from
another install.

    python scripts/test_nightwatch_no_leak.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

_results: list[bool] = []


def check(name: str, cond, detail: str = "") -> None:
    _results.append(bool(cond))
    print(("\033[32m  ok\033[0m" if cond else "\033[31mFAIL\033[0m") + f"  {name}"
          + (f" — {detail}" if detail and not cond else ""))


def alive(pid: int) -> bool:
    return subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0


def wait_gone(pid: int, secs: float = 10.0) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def run_py(code: str, home: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, VORI_HOME=home, PYTHONPATH=ROOT)
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT,
                          capture_output=True, text=True, timeout=60)


# 1. A script that makes a scratch home, starts the watcher and exits
#    normally leaves neither a process nor a folder.
child = (
    "import sys; sys.path.insert(0, 'scripts'); import scratch_home, os;"
    "tmp = scratch_home.make('vori-noleak-');"
    "from vori import nightwatch as nw; print(tmp, nw.ensure_running())"
)
r = run_py(child, os.environ.get("VORI_HOME", tempfile.gettempdir()))
tmp, pid = r.stdout.split()[:2] if r.stdout.split()[:2:] else ("", "0")
pid = int(pid)
check("the script started a watcher", pid > 0, r.stderr[-300:])
check("...which is gone once the script exits", wait_gone(pid))
check("...and its scratch folder is deleted", tmp and not os.path.exists(tmp))

# The tick is shortened so the self-exit checks below finish quickly.
home = tempfile.mkdtemp(prefix="vori-noleak-")
os.environ["VORI_HOME"] = home
from vori import nightwatch as nw  # noqa: E402


def spawn(tick: str = "0.3") -> int:
    os.makedirs(nw.nightwatch_dir(), exist_ok=True)
    p = subprocess.Popen([sys.executable, "-m", "vori.nightwatch", "run", "--tick", tick],
                         cwd=ROOT, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p.pid


try:
    # 2. Home deleted -> watcher exits.
    pid = spawn()
    time.sleep(0.5)
    shutil.rmtree(nw.nightwatch_dir())
    check("a watcher exits once its nightwatch dir is gone", wait_gone(pid))

    # 3. Pid file seen, then removed -> exits.
    pid = spawn()
    nw.disk.write_text_atomic(nw.pid_path(), str(pid))
    time.sleep(1.0)
    os.remove(nw.pid_path())
    check("a watcher exits once its pid file is removed", wait_gone(pid))

    # 4. Pid file naming another process -> exits.
    pid = spawn()
    nw.disk.write_text_atomic(nw.pid_path(), str(pid))
    time.sleep(1.0)
    nw.disk.write_text_atomic(nw.pid_path(), str(os.getpid()))
    check("a watcher exits once the pid file names another process", wait_gone(pid))
    os.remove(nw.pid_path())

    # 5. Hand-started watcher (no pid file ever) keeps running.
    pid = spawn()
    time.sleep(1.5)
    check("a watcher with no pid file ever written keeps running", alive(pid))
    os.kill(pid, 15)
    wait_gone(pid)

    # 6. Adoption: a live watcher with another code root is replaced.
    old = spawn("30")
    nw.disk.write_text_atomic(nw.pid_path(), str(old))
    nw.disk.write_text_atomic(nw.root_path(), "/somewhere/else")
    new = nw.ensure_running()
    check("a watcher from another code root is not adopted", new and new != old)
    check("...and the old one was stopped", wait_gone(old))
    check("...the new one records this install's root",
          nw._read_text(nw.root_path()) == nw._PROJECT_ROOT)
    check("a watcher from this root IS adopted", nw.ensure_running() == new)
    nw.stop_if_running()
    check("stop_if_running stops it", wait_gone(new))
finally:
    shutil.rmtree(home, ignore_errors=True)

sys.exit(0 if all(_results) else 1)
