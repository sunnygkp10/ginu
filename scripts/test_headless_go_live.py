#!/usr/bin/env python3
"""No window attached at go-live -> vori boots listening and says so.
Windows Surface: the desktop window failed to connect, and every
session sat on the landing (named-only, `[paused — the user is not listening]`
for any turn) with no screen to say so and no Start button to leave it.
`_go_live_headless` waits a bounded grace for a surface; if none has
attached it opens the mic, drops a pause left on disk, and speaks one line.
With a surface attached it must do nothing at all — the landing is theirs.

Offline: no models, no audio. Run:  python3 scripts/test_headless_go_live.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-headless-"), "home")

from vori.config import CFG                                   # noqa: E402
from vori import cli_discovery                                # noqa: E402
from vori.session import VoiceSession                         # noqa: E402

cli_discovery.auth_for = lambda *a, **kw: {"auth": "authenticated"}
CFG.LANDING = True

_ok: list[bool] = []


def check(name, got, want):
    ok = got == want
    _ok.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def session(*, attached: bool, paused: bool = False):
    s = VoiceSession()
    s._paused = paused
    s.ears = SimpleNamespace(submit_owner_embed=lambda v: None)
    said: list[str] = []
    s.mouth.say = said.append
    s._calibrate_own_timbre = lambda: None
    s._set_paused = lambda on, door="": (setattr(s, "_paused", on), True)[1]
    s._surface_attached = lambda: attached
    return s, said


def spoke(said, n=1, wait=3.0):
    end = time.monotonic() + wait
    while len(said) < n and time.monotonic() < end:
        time.sleep(0.02)
    return list(said)


print("\n  headless go-live\n")

s, said = session(attached=False)
check("premise: booted on the landing, mic shut",
      (s._landing, s._mic_dictating()), (True, False))
t0 = time.monotonic()
acted = s._go_live_headless(grace_s=0.3)
check("no surface: acted", acted, True)
check("no surface: landing left, mic open",
      (s._landing, s._mic_dictating()), (False, True))
check("no surface: one ready line spoken",
      spoke(said), [VoiceSession.HEADLESS_READY_LINE])
check("no surface: waited no longer than the grace",
      time.monotonic() - t0 < 2.0, True)

s, said = session(attached=False, paused=True)
s._landing = False
check("paused sentinel with no surface: acted", s._go_live_headless(grace_s=0.2), True)
check("paused sentinel with no surface: unpaused and told",
      (s._paused, spoke(said)), (False, [VoiceSession.HEADLESS_READY_LINE]))

s, said = session(attached=True)
check("surface attached: does nothing", s._go_live_headless(grace_s=0.2), False)
check("surface attached: still on the landing, silent",
      (s._landing, s._mic_dictating(), said), (True, False, []))

s, said = session(attached=False)
calls = {"n": 0}


def late():
    calls["n"] += 1
    return calls["n"] > 3          # a window that opens during the grace


s._surface_attached = late
check("window attaches within the grace: does nothing",
      (s._go_live_headless(grace_s=2.0), s._landing, said), (False, True, []))

s, said = session(attached=False)
s._surface_attached = lambda: (_ for _ in ()).throw(RuntimeError("relay gone"))
check("unreadable attach state reads as absent",
      s._go_live_headless(grace_s=0.2), True)

# -- launch-mode and ever-attached guards (task/golive) ----------------------
from vori.state import runtime                                # noqa: E402
from vori.state.relay import Relay                            # noqa: E402


def refused(name, **cfg):
    saved = {k: getattr(CFG, k) for k in cfg}
    for k, v in cfg.items():
        setattr(CFG, k, v)
    try:
        s, said = session(attached=False)
        calls = []
        s._voice_enter = lambda **kw: calls.append(kw) or (True, "")
        got = s._go_live_headless(grace_s=0.2)
        check(f"{name}: does not act",
              (got, calls, said, s._landing), (False, [], [], True))
    finally:
        for k, v in saved.items():
            setattr(CFG, k, v)


refused("CFG.HEADLESS", HEADLESS=True)
refused("LOCAL_AUDIO off", LOCAL_AUDIO=False)

# The real latch, real relay: a vscode-kind client attaches, then drops.
s, said = session(attached=False)
del s._surface_attached                     # use the class method, not the seam
relay = Relay(runtime.Runtime())
s._state_relay = relay
s.screen.browser_attached = lambda: bool(relay.client_count())
check("no client ever: latch reads absent", s._surface_attached(), False)
h = relay.attach(lambda f: None, versions={}, proto=2)   # vscode `have`
relay.detach(h)
check("premise: client dropped, live count is 0", relay.client_count(), 0)
check("attached then detached: latch still set", s._surface_attached(), True)
check("attached then detached: go-live does not act",
      (s._go_live_headless(grace_s=0.2), s._landing, said), (False, True, []))

s, said = session(attached=False)
del s._surface_attached
s._state_relay = Relay(runtime.Runtime())
s.screen.browser_attached = lambda: False
check("normal launch, local audio, no client ever: acts",
      s._go_live_headless(grace_s=0.2), True)

s, said = session(attached=False)
del s._surface_attached
s._state_relay = None
s.screen.browser_attached = lambda: True
check("no relay: falls back to the live client count", s._surface_attached(), True)

print()
sys.exit(0 if all(_ok) else 1)
