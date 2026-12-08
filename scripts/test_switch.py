#!/usr/bin/env python3
"""Switching the model mid-session must not cost you the conversation.

The whole runtime-settings feature rests on one claim: respawning the CLI with
--resume and a different --model keeps the same session and its history. That
was verified by hand once; this is the version that stays verified.

Costs two CLI startups and two cheap turns.

Run:  .venv/bin/python scripts/test_switch.py
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.cli_bridge import ClaudeBridge
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def ask(bridge: ClaudeBridge, text: str, timeout: float = 120.0) -> str:
    bridge.send(text)
    turn = bridge.wait_for_turn(timeout=timeout)
    return turn.full_text.strip() if turn else ""


print("\n  runtime model switch\n")

CFG.MODEL = "sonnet"
CFG.PERMISSION_MODE = "plan"          # nothing here needs to touch the disk

bridge = ClaudeBridge(on_text=lambda t: None)
bridge.start()

first = ask(bridge, "Remember this codeword: PELICAN-42. Reply with just: OK")
sid = bridge.session_id
check("first turn answered", bool(first), f"got {first!r}")
check("session id recorded from the init event", bool(sid), f"got {sid!r}")
print(f"        model={CFG.MODEL} sid={sid}")

# The switch itself: a different model, same conversation.
CFG.MODEL = "haiku"
bridge.restart()
time.sleep(0.5)

check("bridge came back alive", bridge.alive)
check("session id survived the restart", bridge.session_id == sid,
      f"{bridge.session_id!r} != {sid!r}")

second = ask(bridge, "What was the codeword? Reply with just the word.")
print(f"        model={CFG.MODEL} → {second!r}")
check("the conversation survived a model change", "PELICAN" in second.upper(),
      f"got {second!r}")

# And it is still usable afterwards — a restart that leaves a half-dead process
# would pass everything above and fail on the next real turn.
third = ask(bridge, "Reply with just: STILL HERE")
check("still usable after the switch", "STILL" in third.upper(), f"got {third!r}")

bridge.stop()

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
