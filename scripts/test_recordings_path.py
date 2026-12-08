#!/usr/bin/env python3
"""storage/recpath — the recordings root follows VORI_HOME, not the checkout.
Before this fix, `CFG.TRANSCRIPT_DIR` defaulted to a hardcoded
`~/code/ginu/recordings` — a path picked at write-time by whichever
source tree happened to be on disk at that name, never by `VORI_HOME` or
`WORKDIR` the way `STATE_DIR`, the logs and everything else under
`vori.storage.paths.home()` are. A worker booted from a worktree with
`VORI_HOME` pointed at a scratch directory (the `resumeline`
lane) still wrote its session transcripts into that one real checkout's
`recordings/`, leaving the worktree's own `recordings/` empty and 20 files
sitting where no test or purge run expected them.

This guards the fix: with a scratch `VORI_HOME`, a real session boot and a
driven turn must land under `<VORI_HOME>/recordings`, and the one true
`~/.vori/recordings` — computed independently of any override in this
process — must come out of the run with exactly the file list it had
going in.

Run:  python scripts/test_recordings_path.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The real root, computed the same way paths.home() falls back — deliberately
# not via paths.home() itself, since that's the function whose VORI_HOME
# override we're about to set for the rest of this process.
_REAL_RECORDINGS = Path.home() / ".vori" / "recordings"
_before = set(_REAL_RECORDINGS.iterdir()) if _REAL_RECORDINGS.is_dir() else None

_TMP = tempfile.mkdtemp(prefix="vori-recpath-")
os.environ["VORI_HOME"] = _TMP

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}"
          + (f"\n        {detail}" if detail and not ok else ""))


try:
    from vori.storage import paths  # noqa: E402
    from vori.config import CFG  # noqa: E402

    check("home honours the scratch VORI_HOME", paths.home() == Path(_TMP))
    check("recordings lives under home, not the checkout",
          paths.recordings() == Path(_TMP) / "recordings", str(paths.recordings()))
    check("TRANSCRIPT_DIR is that same path",
          CFG.TRANSCRIPT_DIR == str(paths.recordings()), CFG.TRANSCRIPT_DIR)
    check("...and not the old hardcoded checkout path",
          "ginu/recordings" not in CFG.TRANSCRIPT_DIR
          and "code/" not in CFG.TRANSCRIPT_DIR, CFG.TRANSCRIPT_DIR)

    from types import SimpleNamespace  # noqa: E402

    from vori.session import VoiceSession  # noqa: E402

    def _fake_turn(text: str):
        return SimpleNamespace(
            full_text=text, was_interrupted=False, is_error=False,
            superseded=False,
            tool_calls=[], cost_usd=0.0, context_tokens=0, max_call_tokens=0,
            cache_read=0, cache_creation=0, input_tokens=0, output_tokens=0)

    sess = VoiceSession(no_ears=True)
    # the real boot path makes this dir (session.py's `_work_start`
    # sequence); constructing the session directly, as this test does,
    # skips straight to driving a turn and so must make it too.
    os.makedirs(CFG.TRANSCRIPT_DIR, exist_ok=True)

    def wait_for_turn(timeout=600.0, turn=None):
        sess._emit("booted from a scratch VORI_HOME")
        return _fake_turn("booted from a scratch VORI_HOME")

    sess.bridge = SimpleNamespace(
        alive=True, send=lambda payload: None, wait_for_turn=wait_for_turn,
        stderr_tail=lambda: [], interrupt=lambda: None)
    sess._send_turn("this is a real session, booted with VORI_HOME overridden")

    check("the transcript is under the scratch VORI_HOME",
          Path(sess._transcript_path).is_relative_to(Path(_TMP)),
          sess._transcript_path)
    check("...and the file actually landed there",
          Path(sess._transcript_path).is_file(), sess._transcript_path)

    after = set(_REAL_RECORDINGS.iterdir()) if _REAL_RECORDINGS.is_dir() else None
    check("the real ~/.vori/recordings is untouched",
          after == _before, f"before={_before!r} after={after!r}")
finally:
    shutil.rmtree(_TMP, ignore_errors=True)

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} pass"
      + (f"  —  {failed} FAILED" if failed else ""))
sys.exit(1 if failed else 0)
