#!/usr/bin/env python3
"""`session.weights` mirrors `download-state.json` exactly (T3.3).

    python scripts/test_weights_session_publish.py

`VoiceSession._publish_weights` no longer takes fields — it is a poller
that reads `weights.read_state()` and republishes it in the shape
`SessionSlice.weights` has always had (`state/schema.py:125`, unchanged by
this row). Exercised directly against an uninitialized `VoiceSession`
(`__new__`, no `__init__`), the same way `test_state_session.py` and
`test_onboarding_acts.py` avoid booting the audio stack just to prove a
state-publishing method.
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


class Pen:
    """A `_state_session` stand-in that records what was published."""

    def __init__(self):
        self.data: dict = {}
        self.kinds: list[str] = []

    def update(self, fn, kind="", **kw):
        fn(_Dict(self.data))
        self.kinds.append(kind)


class _Dict:
    def __init__(self, target):
        self.target = target

    def update(self, **kw):
        self.target.update(kw)


def make_stub(session_cls):
    """A real, uninitialized `VoiceSession` — `__new__` skips `__init__`
    (and the audio stack it would otherwise boot), but leaves `self`
    genuinely of the class, so `self._weights_eta(...)` resolves through
    normal attribute lookup instead of needing a hand-rolled duck type."""
    s = session_cls.__new__(session_cls)
    s._state_session = Pen()
    s._weights_started = None
    return s


def no_pen(session_cls) -> None:
    print("\n\033[1mno _state_session at all\033[0m\n")
    s = make_stub(session_cls)
    s._state_session = None
    try:
        session_cls._publish_weights(s)
        check(True, "publishing with no pen is a no-op, not a crash")
    except Exception as e:  # noqa: BLE001
        check(False, "publishing with no pen is a no-op, not a crash", repr(e))


def idle_default(session_cls, weights_mod) -> None:
    print("\n\033[1mno state file written yet\033[0m\n")
    path = weights_mod.state_path()
    if path.exists():
        path.unlink()
    s = make_stub(session_cls)
    session_cls._publish_weights(s)
    check(s._state_session.data.get("weights") == {
        "stage": "idle", "file": "", "done": 0, "total": 0,
        "eta_s": 0, "total_bytes": 0, "error": ""},
        "with nothing on disk, the slice reads exactly the idle default",
        str(s._state_session.data.get("weights")))


def mirrors_the_file(session_cls, weights_mod) -> None:
    print("\n\033[1mthe slice mirrors an in-progress download-state.json"
          "\033[0m\n")
    payload = {
        "files": [
            {"role": "stt", "backend": "fx", "tier": "base",
             "url": "https://weights.test/stt.bin",
             "path": "/home/models/stt/fx/base/stt.bin",
             "done_bytes": 1000, "total_bytes": 1000,
             "sha256": "a" * 64, "state": "done"},
            {"role": "tts", "backend": "fx", "tier": "base",
             "url": "https://weights.test/tts.bin",
             "path": "/home/models/tts/fx/base/tts.bin",
             "done_bytes": 4000, "total_bytes": 9000,
             "sha256": "b" * 64, "state": "downloading"},
        ],
        "done_bytes": 5000, "total_bytes": 10000,
        "stage": "downloading", "error": "",
    }
    weights_mod._write_state(payload)

    s = make_stub(session_cls)
    s._weights_started = time.monotonic() - 10.0   # 10s of "elapsed" run
    session_cls._publish_weights(s)
    got = s._state_session.data.get("weights")

    on_disk = weights_mod.read_state()
    check(on_disk == payload,
          "the sanity check: read_state() returns exactly what was written",
          str(on_disk))

    check(got is not None, "something was published")
    check(got["stage"] == payload["stage"], "stage matches the file",
          str(got))
    check(got["done"] == payload["done_bytes"],
          "done matches the file's done_bytes", str(got))
    check(got["total"] == payload["total_bytes"]
          and got["total_bytes"] == payload["total_bytes"],
          "total and total_bytes both match the file's total_bytes",
          str(got))
    check(got["file"] == "tts.bin",
          "file names the one record in state 'downloading', by basename",
          str(got))
    check(got["error"] == "", "no error while healthy", str(got))
    check(got["eta_s"] > 0,
          "eta_s is a positive estimate once a run has been going",
          str(got))
    check("weights" in s._state_session.kinds
          and s._state_session.kinds[-1] == "weights",
          "published under the 'weights' kind, not folded into another",
          str(s._state_session.kinds))


def error_and_done_bytes(session_cls, weights_mod) -> None:
    print("\n\033[1man error stage carries its message through\033[0m\n")
    weights_mod._write_state({
        "files": [], "done_bytes": 500, "total_bytes": 2000,
        "stage": "error", "error": "stt.bin: sha256 mismatch",
    })
    s = make_stub(session_cls)
    session_cls._publish_weights(s)
    got = s._state_session.data.get("weights")
    check(got["stage"] == "error" and got["error"] == "stt.bin: sha256 mismatch",
          "the error and its message both reach the slice", str(got))
    check(got["file"] == "",
          "…and no file is 'downloading' any more, so none is named",
          str(got))


def corrupt_file_reads_as_idle(session_cls, weights_mod) -> None:
    print("\n\033[1ma corrupt state file is refused, not half-read"
          "\033[0m\n")
    weights_mod.state_path().write_text("{not json", encoding="utf-8")
    s = make_stub(session_cls)
    session_cls._publish_weights(s)
    got = s._state_session.data.get("weights")
    check(got == {"stage": "idle", "file": "", "done": 0, "total": 0,
                  "eta_s": 0, "total_bytes": 0, "error": ""},
          "a corrupt file publishes the idle default rather than crashing "
          "or half-applying it", str(got))


def eta_edge_cases(session_cls) -> None:
    print("\n\033[1m_weights_eta's edge cases\033[0m\n")
    s = make_stub(session_cls)
    check(session_cls._weights_eta(s, 0, 0) == 0, "0/0 is 0, not a ZeroDivisionError")
    check(session_cls._weights_eta(s, 5, 10) == 0,
          "no run started yet (_weights_started is None) is 0")
    s._weights_started = time.monotonic() - 5.0
    check(session_cls._weights_eta(s, 0, 10) == 0,
          "nothing done yet is 0, not an infinite ETA")


def main() -> int:
    print("\n\033[1msession.weights mirrors download-state.json (T3.3)"
          "\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-session-") as td:
        os.environ["VORI_HOME"] = str(pathlib.Path(td) / "home")
        from vori.session import VoiceSession
        from vori.inference import weights as weights_mod

        no_pen(VoiceSession)
        idle_default(VoiceSession, weights_mod)
        mirrors_the_file(VoiceSession, weights_mod)
        error_and_done_bytes(VoiceSession, weights_mod)
        corrupt_file_reads_as_idle(VoiceSession, weights_mod)
        eta_edge_cases(VoiceSession)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
