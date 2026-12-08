"""Shared setup for the workspace-boundaries spawn tests: a temp VORI_HOME
with a real vault and `Work`, a real `WorkerPool`, and a fake CLI bridge so
a spawn reaches a record without starting a process.

Import this BEFORE anything from `vori` — it sets VORI_HOME first.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

HOME = tempfile.mkdtemp()
os.environ["VORI_HOME"] = HOME
os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import tasklog, tasks, workers  # noqa: E402
from vori import work as work_mod  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import bootstrap, secrets  # noqa: E402
from vori.storage.index import Index  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")


class FakeBridge:
    """Same surface as the CLI bridge, no process; every turn ends the
    lane with a NEWS line."""

    instances: list["FakeBridge"] = []

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-1"
        self.alive = True
        self.proc = None
        FakeBridge.instances.append(self)

    def start(self):
        pass

    def send(self, text):
        pass

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)
        return FakeTurn("Done.\nNEWS: done")

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


class FakeTurn:
    def __init__(self, text):
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False


def git_repo(path: str, remote: str = "") -> str:
    os.makedirs(path, exist_ok=True)
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t"),
                 ("commit", "-q", "--allow-empty", "-m", "seed")):
        subprocess.run(["git", "-C", path, *args], check=True)
    if remote:
        subprocess.run(["git", "-C", path, "remote", "add", "origin", remote], check=True)
    return os.path.realpath(path)


def setup(scan_roots: list[str] | None = None):
    """(work, pool): the vault booted, `work.current()` set, the bridge
    faked, worktrees on and cut under the temp home."""
    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
    work = work_mod.Work(vault=v, writer=w, index=idx, scan_roots=scan_roots or [])
    work_mod.set_current(work)
    workers.bridge_for = lambda **kw: FakeBridge(**kw)
    workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "t.sock")
    CFG.WORKER_WORKTREES = True
    CFG.WORKER_PERMISSIONS = False
    workers.WORKTREE_ROOT = os.path.join(HOME, "worktrees")
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    return work, pool


def wait_closed(pool, label: str, timeout: float = 5.0):
    end = time.time() + timeout
    while time.time() < end:
        rec = pool.store.load(label)
        if rec is not None and rec.status in tasks.CLOSED_STATES:
            return rec
        time.sleep(0.05)
    return pool.store.load(label)
