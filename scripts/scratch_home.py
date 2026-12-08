"""Scratch VORI_HOME for standalone test scripts that boot a real session.

A booted `VoiceSession` launches a detached night watcher that outlives its
parent by design. A script that makes its own home must stop that watcher and
delete the home when it exits, or each run leaks one process and one folder.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile


def make(prefix: str) -> str:
    """Create the scratch dir, point VORI_HOME at `<dir>/home`, and register
    the exit cleanup. Returns the scratch dir."""
    tmp = tempfile.mkdtemp(prefix=prefix)
    os.environ["VORI_HOME"] = os.path.join(tmp, "home")
    atexit.register(_cleanup, tmp)
    return tmp


def _cleanup(tmp: str) -> None:
    try:
        from vori import nightwatch
        nightwatch.stop_if_running()
    except Exception:
        pass
    shutil.rmtree(tmp, ignore_errors=True)
