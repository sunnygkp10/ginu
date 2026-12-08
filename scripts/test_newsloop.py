#!/usr/bin/env python3
"""Finished/failed task news must keep reaching the conversation.

  1. The outbound loop died on one TypeError and nothing restarted it. It is
     now supervised: an exception in a tick is logged and the loop carries
     on, so later news is still delivered.
  2. A failed task's note carried the default 900 s TTL and was dropped
     silently before delivery. It now lives until it has been delivered,
     like a finished one.

Run:  python scripts/test_newsloop.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_tmp = tempfile.mkdtemp(prefix="vori-newsloop-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, outbound, pause, tasks      # noqa: E402
from vori.config import CFG                              # noqa: E402
from vori.session import VoiceSession                    # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False

_ok: list[bool] = []


def check(name, got, want=True):
    ok = got == want
    _ok.append(ok)
    print(("  ok  " if ok else "FAIL  ") + name)
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Mouth(SimpleNamespace):
    def __init__(self):
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "", silent_for=float("inf"),
            has_salvage=False, cut_remaining=None, output_level=0.0,
            playback_position=None)
        self.say = lambda text: None
        self.stop = lambda salvage=False: None
        self.duck = self.unduck = lambda: None
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None
        self.mark_turn_start = lambda: None


class Bridge:
    alive = True

    def __init__(self):
        self.payloads: list[str] = []

    def send(self, payload):
        self.payloads.append(payload)

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=["ok"], tool_calls=[])


def session():
    pause.clear()
    s = VoiceSession(no_ears=True)
    s.mouth = Mouth()
    s.ears = SimpleNamespace(
        resolve_chunks=lambda f: ("", 0.0, 0), transcribe=lambda a: ("", 0.0),
        input_level=0.0, echo_floor=0.001, coupled=False, quiet_for=99.0,
        rhythm=None, turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda v: None)
    s.bridge = Bridge()
    return s


print("\n1. a tick that raises does not stop later news")
sess = session()
real = sess._bridge_restart_in_progress
calls = {"n": 0}


def boom(*a):
    calls["n"] += 1
    if calls["n"] <= 2:
        raise TypeError("injected: Mouth.say_rendered() got 5 positional args")
    return real(*a)


sess._bridge_restart_in_progress = boom
sess._outbound.push(
    "the 'later' task finished — survived", source=outbound.TASK,
    priority=10, tag="later", via_model=True, ttl=0.0, ref="finished")
sess._set_paused(True, "test")   # driving door: no quiet-room timing needed
t = threading.Thread(target=sess._outbound_loop, daemon=True)
t.start()
deadline = time.time() + 8
while time.time() < deadline and not any(
        "survived" in p for p in sess.bridge.payloads):
    time.sleep(0.1)
check("the loop thread is still alive after two injected exceptions",
      t.is_alive())
check("news pushed behind the failures was delivered",
      any("survived" in p for p in sess.bridge.payloads))
sess._shutdown.set()
t.join(timeout=3)

print("\n2. a failed task's note survives until delivered")
sess = session()
sess._pool = SimpleNamespace(store=SimpleNamespace(save=lambda r: None))
rec = tasks.TaskRecord(label="appbuild", status="failed")
sess._on_worker_event("failed", rec, "the worker ended its turn with nothing")
check("the failure was queued", len(sess._outbound), 1)
real_now = outbound.clock.now
outbound.clock.now = lambda: real_now() + 16 * 60
try:
    folded = sess._fold_pending_outbound()
finally:
    outbound.clock.now = real_now
check("16 minutes later the fold still carries it", "appbuild" in folded)

print()
sys.exit(0 if all(_ok) else 1)
