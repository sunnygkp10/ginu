#!/usr/bin/env python3
"""Which lines are the minutes, and which are the ops log.
One static table decides, and everything
downstream — the `machine` slice, the ledger on disk, the feed, the
`vori-types` mirror — reads its answer. So what this file guards is the
answer itself, not the machinery that will consult it:

  §1  The split, kind by kind, spelled out rather than derived. If a kind
      changes sides, this file has to change with it — deliberately, because
      moving a line between channels is a decision, not a refactor.

  §2  Classification is total. Every kind in the table classifies, and a kind
      nobody has ever emitted classifies as machine. That default is the whole
      safety argument: the failure that costs least is a quieter conversation,
      so an unrecognised line falls away from the minutes.

  §3  `system` is retired, and the two names that must not drift: the kinds
      are the wire contract with `vori-types`, and each one has a colour, so
      swapping a call site from `system` to its real kind changes the tag and
      nothing you can see.

Run:  python scripts/test_ui_kinds.py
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


# ---------------------------------------------------------------------------
# §1 — the split
# ---------------------------------------------------------------------------
print("\n\033[1m1. the split: ten kinds are the exchange, the rest is the work\033[0m")

CONVERSATION_KINDS = ["you", "claude", "rule", "header", "mark", "component",
                      "resumed", "divider", "unanswered", "tour"]
MACHINE_KINDS = ["notice", "tool", "gate", "device", "command", "held",
                 "error", "diff.add", "diff.remove"]

for kind in CONVERSATION_KINDS:
    check(f"{kind!r} is conversation", ui.channel_of(kind), ui.CONVERSATION)
for kind in MACHINE_KINDS:
    check(f"{kind!r} is machine", ui.channel_of(kind), ui.MACHINE)

check("the table is exactly those nineteen and nothing else",
      sorted(ui.KIND_CHANNEL), sorted(CONVERSATION_KINDS + MACHINE_KINDS))

# A component line is recorded with an empty kind today, and it is a card the user
# is being asked to answer — the one thing the machine default would get
# wrong. It reads as conversation until the emitting site names itself.
check("the legacy empty kind still reaches the conversation",
      ui.channel_of(""), ui.CONVERSATION)

# ---------------------------------------------------------------------------
# §2 — classification is total, and it fails quiet
# ---------------------------------------------------------------------------
print("\n\033[1m2. every kind classifies; the unknown one goes quiet\033[0m")

check("every kind in the table classifies",
      all(ui.channel_of(k) == want for k, want in ui.KIND_CHANNEL.items()))
check("...to one of the two channels and nothing else",
      set(ui.KIND_CHANNEL.values()), {ui.CONVERSATION, ui.MACHINE})

for unknown in ("hologram", "toolz", "Mark", "diff", "you ", "  "):
    check(f"an unknown kind {unknown!r} is machine",
          ui.channel_of(unknown), ui.MACHINE)

# The reason the default falls this way, stated as a test so the argument
# survives the next person who finds it surprising: a machine line in the
# minutes reads as something vori said to the user; a conversation line in the feed
# is still there, one pane away, in the order it happened.
check("a kind vori has not learned yet never lands in the minutes",
      ui.channel_of("some-kind-from-a-newer-backend") != ui.CONVERSATION)

# ---------------------------------------------------------------------------
# §3 — what must not drift
# ---------------------------------------------------------------------------
print("\n\033[1m3. system is retired; names and colours hold\033[0m")

check("`system` is not a channel member — it falls to the default",
      ("system" in ui.KIND_CHANNEL, ui.channel_of("system")),
      (False, ui.MACHINE))
check("...and neither are the other retired names",
      [k for k in ("live", "interrupted", "barge") if k in ui.KIND_CHANNEL],
      [])

# The constants are the names other code writes; if one drifts from the table
# key, a call site emits a kind the table has never heard of and the line goes
# quietly to the machine feed.
NAMED = {
    ui.KIND_YOU: "you", ui.KIND_CLAUDE: "claude", ui.KIND_RULE: "rule",
    ui.KIND_HEADER: "header", ui.KIND_MARK: "mark",
    ui.KIND_COMPONENT: "component", ui.KIND_NOTICE: "notice",
    ui.KIND_TOOL: "tool", ui.KIND_GATE: "gate", ui.KIND_DEVICE: "device",
    ui.KIND_COMMAND: "command", ui.KIND_HELD: "held",
    ui.KIND_ERROR: "error", ui.KIND_DIFF_ADD: "diff.add",
    ui.KIND_DIFF_REMOVE: "diff.remove",
    ui.KIND_RESUMED: "resumed", ui.KIND_DIVIDER: "divider",
    ui.KIND_UNANSWERED: "unanswered",
    ui.KIND_TOUR: "tour",
}
check("every constant is spelled the way the table keys it",
      all(name == spelling for name, spelling in NAMED.items()))
check("...and covers the whole table", sorted(NAMED), sorted(ui.KIND_CHANNEL))

# Every kind is a style class. One without a colour prints in the terminal's
# default white, so retagging a line from `system` to its real kind would be a
# visible change on a screen it is not supposed to touch.
check("every kind has a colour, so the retag shows nothing",
      [k for k in ui.KIND_CHANNEL if k not in ui.PALETTE], [])

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
