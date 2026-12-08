#!/usr/bin/env python3
"""remote-build-plan.md remote/22: the capability flag reaches the model.

Pure — no server, no phone, no threads: `_remote_marker` (the real unbound
session method) against a fake controller, `mode_marker` composing the
final string, and the cached-prefix check. The plan's Verify clause:

- marker text for the display / audio-only / no-remote states;
- the switch turn flags itself (connect, and the first turn back);
- the cached prefix (MODES) is byte-identical across capability changes —
  the fact rides the suffix, per attention-model §13.1.

Run:  uv run scripts/test_remote_marker.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import prompts  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FakeRemote:
    def __init__(self) -> None:
        self.fact = ""

    def remote_fact(self) -> str:
        return self.fact


class Stub:
    _remote_marker = VoiceSession._remote_marker

    def __init__(self) -> None:
        self._remote = FakeRemote()
        self._last_remote_fact = ""


print("\n  the remote marker\n")

s = Stub()
check("no remote, steady state: the marker says nothing",
      s._remote_marker(), "")

s._remote.fact = "phone, display"
check("the connect turn flags itself",
      s._remote_marker(), "remote: phone, display — just connected")
check("the next turn is the steady display state",
      s._remote_marker(), "remote: phone, display")

s._remote.fact = ""
check("the first turn back names the return",
      s._remote_marker(), "back at the desk — the remote session ended")
check("...and then silence again", s._remote_marker(), "")

audio = Stub()
audio._remote.fact = "phone, audio only"
check("audio-only flags its own connect",
      audio._remote_marker(), "remote: phone, audio only — just connected")
check("...then reads steady",
      audio._remote_marker(), "remote: phone, audio only")

none_stub = Stub()
none_stub._remote = None
check("no controller at all is the same silence",
      none_stub._remote_marker(), "")

print("\n  the composed marker\n")

check("the remote fact rides the marker between mode and session fact",
      prompts.mode_marker("voice", remote="remote: phone, audio only",
                          fact="2h 05m in, evening"),
      "[mode: voice · remote: phone, audio only · 2h 05m in, evening]")
check("no remote fact, no extra slot",
      prompts.mode_marker("voice", fact="evening"),
      "[mode: voice · evening]")
check("a switch and the remote fact coexist",
      prompts.mode_marker("text", switched_from="voice",
                          remote="remote: phone, display"),
      "[mode: text — just switched from voice · remote: phone, display]")

print("\n  the cached prefix\n")

before = prompts.MODES
s2 = Stub()
s2._remote.fact = "phone, display"
s2._remote_marker()
s2._remote.fact = "phone, audio only"
s2._remote_marker()
check("MODES is byte-identical across capability changes — the fact rides "
      "the suffix, never the prefix", prompts.MODES, before)
check("the walking-mode rules live in the cached prefix",
      "Audio only means" in prompts.MODES
      and "Permissions are UNCHANGED remotely" in prompts.MODES, True)
check("...and the marker vocabulary the prefix teaches matches what the "
      "session emits",
      "remote: phone, display" in prompts.MODES
      and "remote: phone, audio only" in prompts.MODES, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
