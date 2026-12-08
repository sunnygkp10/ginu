#!/usr/bin/env python3
"""Which slice a recorded line actually lands in (A3, `machine-channel.md` §4.2).
`test_ui_kinds.py` pins the table `channel_of` reads; this file pins what
`Interface._record` — the one writer — does with that answer: a
conversation-kind line lands in `iface.conversation.lines` and nowhere else,
a machine-kind line lands in `iface.machine.lines` and nowhere else. The one
case worth naming explicitly is the legacy empty kind a component line rides
in on (`show_ansi`, permission cards): it must land in `conversation`, not
`machine` — a permission card silently demoted into the ops log is a card the user
is being asked to answer that the user never sees.

Run:  python scripts/test_record_routing.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import ui

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def fresh() -> "ui.Interface":
    return ui.Interface(on_line=lambda t: None)


# ---------------------------------------------------------------------------
# §1 — one entry per kind, one slice each
# ---------------------------------------------------------------------------
print("\n\033[1m1. one entry per kind, exactly one slice each\033[0m")

CONVERSATION_KINDS = ["you", "claude", "rule", "header", "mark", "component"]
MACHINE_KINDS = ["notice", "tool", "gate", "device", "command", "held",
                 "error", "diff.add", "diff.remove"]

for kind in CONVERSATION_KINDS:
    iface = fresh()
    iface._record(kind, f"a {kind} line")
    check(f"{kind!r} lands in conversation.lines",
          [e["kind"] for e in iface.conversation.lines], [kind])
    check(f"{kind!r} does not land in machine.lines",
          iface.machine.lines, [])

for kind in MACHINE_KINDS:
    iface = fresh()
    iface._record(kind, f"a {kind} line")
    check(f"{kind!r} lands in machine.lines",
          [e["kind"] for e in iface.machine.lines], [kind])
    check(f"{kind!r} does not land in conversation.lines",
          iface.conversation.lines, [])

# ---------------------------------------------------------------------------
# §2 — the legacy empty kind: a component line, e.g. a permission card
# ---------------------------------------------------------------------------
print("\n\033[1m2. the legacy empty kind: a card the user has to answer\033[0m")

iface = fresh()
card = {"type": "permission", "boxes": ["allow?"]}
iface._record("", "  allow this tool?", component=card)
check("an empty-kind component line lands in conversation.lines",
      [e["kind"] for e in iface.conversation.lines], [""])
check("...carrying its component object",
      iface.conversation.lines[0].get("component"), card)
check("...and never in machine.lines — a card the user never sees is worse than none",
      iface.machine.lines, [])

# An unknown kind, by contrast, is exactly the "fail quiet" case: machine.
iface = fresh()
iface._record("some-kind-from-a-newer-backend", "text")
check("an unrecognised kind still falls to machine.lines, not conversation",
      (iface.conversation.lines, [e["kind"] for e in iface.machine.lines]),
      ([], ["some-kind-from-a-newer-backend"]))

# ---------------------------------------------------------------------------
# §3 — mixed traffic: each stays in its own lane
# ---------------------------------------------------------------------------
print("\n\033[1m3. mixed traffic doesn't cross lanes\033[0m")

iface = fresh()
iface._record("you", "how far along is the auth refactor?")
iface._record("tool", "  ├─ ran pytest")
iface._record("claude", "  The worker finished the token path.")
iface._record("notice", "✔ [worker] finished")
check("conversation.lines holds only the conversation kinds, in order",
      [e["kind"] for e in iface.conversation.lines], ["you", "claude"])
check("machine.lines holds only the machine kinds, in order",
      [e["kind"] for e in iface.machine.lines], ["tool", "notice"])

# ---------------------------------------------------------------------------
# §4 — bounds: 200 for conversation, 300 for machine
# ---------------------------------------------------------------------------
print("\n\033[1m4. bounded, at the sizes the design calls for\033[0m")

iface = fresh()
for i in range(250):
    iface._record("claude", f"line {i}")
check("conversation.lines is bounded at 200",
      len(iface.conversation.lines), 200)
check("...and keeps the newest, not the oldest",
      iface.conversation.lines[-1]["text"], "line 249")

iface = fresh()
for i in range(350):
    iface._record("tool", f"line {i}")
check("machine.lines is bounded at 300",
      len(iface.machine.lines), 300)
check("...and keeps the newest, not the oldest",
      iface.machine.lines[-1]["text"], "line 349")

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
