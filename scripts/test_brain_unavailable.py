#!/usr/bin/env python3
"""A missing or broken engine CLI degrades the session instead of killing it
(graceful-failure audit G1).

Before this fix, `VoiceSession._wake_bridge`'s `self.bridge.start()` raising
`EngineNotFound` (no `claude`/`codex` on PATH), or a resolved-but-broken
binary raising a bare `PermissionError`/`OSError` (no execute permission, or
a wrong-architecture DLL — WinError 193/206), or a Codex handshake that never
answers (`TimeoutError`/`RuntimeError` from `codex_bridge._request`) all
unwound through `_guarded`'s `bridge_errors` box and were re-raised on the
main thread inside `with self.ui.stage("waking claude")`. `run()` turned
`EngineNotFound` into `SystemExit(2)`; anything else was a bare traceback.
Either way the whole engine died, and only *after* the full model warm-up —
the brain was the one role among ears/mouth/vault that was NOT allowed to
degrade.
It now is: `_wake_bridge` catches the same failure classes `cli_bridge.py`
and `codex_bridge.py` are documented to raise, calls
`VoiceSession._handle_brain_failure`, and returns — mirroring
`_handle_ears_failure`/`_handle_voice_failure` exactly. `session.brain =
{status: unavailable, error}` is the third sibling of `session.ears` /
`session.mouth` in `state/schema.py`. `_send_turn` reads `self._brain_error`
before it ever reaches the bridge readiness gate and instead refuses the turn
with the reason, leaving the rest of the session running. (A process that WAS
running and died used to be the still-fatal case — the
zombie session — it is not: the turn is held for replay and `_shutdown` is
set by `shutdown()` alone. scripts/test_bridge_restart_race.py owns that.)

Three parts:

  A. `_handle_brain_failure`/`_publish_brain_unavailable` in isolation —
     the same `Session.__new__` shape `scripts/test_ears_unavailable.py`
     uses. Proves the slice shape and that a session with no state layer
     doesn't crash reaching for it.
  B. `_send_turn` on a real (but unstarted) `VoiceSession`, the same
     `SimpleNamespace` bridge shape `scripts/test_dropped_turns.py`'s
     "bridge died" case uses. Proves the refusal does NOT set
     `self._shutdown` — the one thing that made this fatal before — and
     that an unrelated dead bridge (no `_brain_error`) takes the other
     road: not the spoken refusal, but a turn held for replay, still
     without `_shutdown`.
  C. A real `start()` boot with `CFG.CLAUDE_BIN` pointed at a path that does
     not exist — the same full-boot shape `scripts/test_voice_absent_
     survives.py` uses for TTS. Proves the fix end to end: boot finishes,
     nothing raises, and a typed line submitted afterward still drains.

Run:  python scripts/test_brain_unavailable.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scratch_home  # noqa: E402

_TMP = scratch_home.make("vori-brainfail-")

from vori.cli_bridge import EngineNotFound          # noqa: E402
from vori.config import CFG                          # noqa: E402
from vori.session import VoiceSession                # noqa: E402
from vori.state import runtime as state_runtime      # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.NIGHTWATCH = False   # a booted session would leave a detached watcher
CFG.REMOTE = False
CFG.TRIGGERS = False
CFG.VOICEID = False
CFG.SPOKEN_ACKS = False
CFG.DEBUG = False
CFG.KEEPWARM = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def part_a() -> None:
    print("\n\033[1mA. _handle_brain_failure in isolation\033[0m")
    CFG.STATE_STORE = True
    CFG.STATE_DIR = os.path.join(_TMP, "state-a")
    state_runtime.reset()
    rt = state_runtime.get()
    w_sess = rt.claim("session")

    sess = VoiceSession.__new__(VoiceSession)
    sess._state_session = w_sess
    sess._brain_error = None

    exc = EngineNotFound(
        "claude",
        "vori cannot start: the `claude` CLI (Claude Code) is not "
        "installed, or not on PATH.")
    try:
        VoiceSession._handle_brain_failure(sess, exc)
        raised = False
    except Exception as e:      # noqa: BLE001
        raised = True
        print(f"    raised: {e!r}")
    check("nothing raises out of the handler", not raised)
    check("self._brain_error is set to the reason",
          sess._brain_error is not None
          and "not installed" in sess._brain_error, repr(sess._brain_error))

    snap, _v = rt.snapshot("session")
    brain = (snap or {}).get("brain", {})
    check("slice says unavailable", brain.get("status") == "unavailable",
          str(brain))
    check("slice carries the real reason",
          "not installed" in brain.get("error", ""), str(brain))

    print("no _state_session pen (the layer off): still no crash")
    sess2 = VoiceSession.__new__(VoiceSession)
    sess2._state_session = None
    sess2._brain_error = None
    try:
        VoiceSession._handle_brain_failure(sess2, exc)
        ok = True
    except Exception as e:       # noqa: BLE001
        ok = False
        print(f"    raised: {e!r}")
    check("no pen to update -> no crash", ok)
    check("degradation still happens with the layer off",
          sess2._brain_error is not None)

    state_runtime.reset()


class _Mouth(SimpleNamespace):
    """The `_send_turn`-relevant subset — see `scripts/
    test_turn_error_wiring.py`'s own `Mouth` fixture, which this borrows
    the shape of."""

    def __init__(self, muted: bool) -> None:
        super().__init__(
            muted=muted, is_speaking=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None)
        self.said: list[str] = []
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.drop_salvage = lambda: None


def part_b() -> None:
    print("\n\033[1mB. _send_turn refuses without shutting the session "
          "down\033[0m")

    def new_session(brain_error: str | None) -> VoiceSession:
        sess = VoiceSession(no_ears=True)
        sess.mouth = _Mouth(muted=False)      # voice mode: refusal is spoken
        sess.bridge = SimpleNamespace(alive=False, stderr_tail=lambda: [])
        sess._brain_error = brain_error
        return sess

    sess = new_session(
        "vori cannot start: the `claude` CLI (Claude Code) is not "
        "installed, or not on PATH.")
    # The turn looks for the CLI again (scripts/test_brain_late_cli.py); with
    # none on this box it must still refuse, never launch anything.
    CFG.CLAUDE_BIN = os.path.join(_TMP, "no-such-claude-binary")
    sess._send_turn("are you there")
    check("the refusal is spoken, not silence",
          bool(sess.mouth.said), repr(sess.mouth.said))
    check("...and it names the situation rather than the generic error",
          any("think" in s.lower() or "engine" in s.lower()
              for s in sess.mouth.said), repr(sess.mouth.said))
    check("the session is NOT told to shut down",
          not sess._shutdown.is_set())

    print("an unrelated dead bridge: held for replay, never fatal "
          "")
    sess = new_session(None)     # brain never failed; the process just died
    sess.BRIDGE_READY_WAIT_S = 0.3   # the 60 s readiness wait, shortened
    sess.HELD_RETRY_BACKOFF_S = (3600.0,)
    sess._send_turn("are you there")
    check("a dead bridge with no brain failure does NOT shut the session "
          "down", not sess._shutdown.is_set())
    check("...and the turn is held for replay rather than dropped",
          [t["text"] for t in getattr(sess, "_held_turns", [])]
          == ["are you there"], repr(getattr(sess, "_held_turns", None)))
    check("...and it is not the brain-unavailable refusal",
          not any("think" in s.lower() for s in sess.mouth.said),
          repr(sess.mouth.said))


def part_c() -> None:
    print("\n\033[1mC. a full boot with no `claude` binary anywhere\033[0m")
    CFG.STATE_STORE = False    # the full-boot shape test_voice_absent_
    CFG.CLAUDE_BIN = os.path.join(_TMP, "no-such-claude-binary")
    CFG.CODEX_BIN = os.path.join(_TMP, "no-such-codex-binary")
    CFG.SAVE_AUDIO = False
    os.environ["VORI_BACKENDS"] = "tts=none"   # keep TTS load instant
    from vori.inference import select as inference_select
    inference_select.reset()

    sess = VoiceSession(text_mode=True, no_ears=True)

    errors: list[BaseException] = []

    def run() -> None:
        try:
            sess.start()
        except BaseException as e:      # noqa: BLE001 — this is the bug
            errors.append(e)

    print(f"booting with CFG.CLAUDE_BIN={CFG.CLAUDE_BIN!r} (does not exist)")
    t = threading.Thread(target=run, name="boot", daemon=True)
    t.start()
    t.join(60)

    check("start() finished (did not hang)", not t.is_alive())
    check("start() did not raise out to the caller "
          "(no SystemExit(2), no bare traceback)",
          not errors, f"raised: {errors[0]!r}" if errors else "")

    check("the session records that the brain never came up",
          bool(getattr(sess, "_brain_error", None)),
          repr(getattr(sess, "_brain_error", None)))
    if getattr(sess, "_brain_error", None):
        check("...and the reason names the missing binary",
              "claude" in sess._brain_error, sess._brain_error)

    sess._on_typed_line("hello, can you hear this")
    drained = False
    end = time.monotonic() + 5.0
    while time.monotonic() < end:
        if sess._typed_q.empty():
            drained = True
            break
        time.sleep(0.05)
    check("a typed line put on the queue after boot is actually drained "
          "(the rest of the session is still running)",
          drained, f"queue size after 5s: {sess._typed_q.qsize()}")

    os.environ.pop("VORI_BACKENDS", None)


def main() -> int:
    part_a()
    part_b()
    part_c()

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
