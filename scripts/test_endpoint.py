"""Replay every recorded utterance through the endpointer.

There's no labelled dataset, but there is a corpus: every `**you**` line ever
logged. Run it and read the "dangling" list — those are the turns that would now
buy extra patience. A good result is a short list full of obvious trail-offs and
nothing that reads like a finished thought.

    python scripts/test_endpoint.py
"""

from __future__ import annotations

import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.endpoint import endpoint_state, turn_state  # noqa: E402

REC = pathlib.Path(__file__).resolve().parent.parent / "recordings"
LINE = re.compile(r"^\*\*you\*\* \([\d.]+s\): (.*)$")

CASES = [
    # (text, expected) — the cases that must never regress.
    ("Yeah, uh...", "dangling"),
    ("Yeah, sure, sure, sure. Okay, so...", "dangling"),
    ("So basically I was thinking we should", "dangling"),
    ("this like", "dangling"),
    ("uh", "dangling"),
    ("Go ahead.", "done"),
    ("What is your recommendation?", "done"),
    ("Yeah, you're right, man.", "done"),
    ("it's not very heavy on my local machine right", "done"),
    ("Okay.", "done"),
]


def main() -> int:
    failures = 0
    for text, expected in CASES:
        got = endpoint_state(text)
        if got != expected:
            failures += 1
            print(f"FAIL  expected {expected:8} got {got:8}  {text!r}")
    print(f"fixed cases: {len(CASES) - failures}/{len(CASES)} passed\n")

    # The three-way layer on top: continue / backchannel / turn-change. A
    # backchannel looks complete to the binary test ("Okay." ends cleanly),
    # so these cases pin the ordering that recognises it first.
    THREE_WAY = [
        ("Okay.", "backchannel"),
        ("got it", "backchannel"),
        ("mm-hm", "backchannel"),
        ("Yeah, sure.", "backchannel"),
        ("Right?", "turn-change"),          # a question demands the floor
        ("Go ahead.", "turn-change"),
        ("What is your recommendation?", "turn-change"),
        ("So basically I was thinking we should", "continue"),
        ("Yeah, uh...", "continue"),
        ("", "continue"),
    ]
    for text, expected in THREE_WAY:
        got = turn_state(text)
        if got != expected:
            failures += 1
            print(f"FAIL  expected {expected:12} got {got:12}  {text!r}")
    print(f"three-way cases: {len(THREE_WAY)} run\n")

    utterances = []
    for f in sorted(REC.glob("session-*.md")):
        for line in f.read_text().splitlines():
            m = LINE.match(line)
            if m:
                utterances.append(m.group(1))

    if not utterances:
        print("no recorded utterances found")
        return 1 if failures else 0

    dangling = [u for u in utterances if endpoint_state(u) == "dangling"]
    print(f"corpus: {len(utterances)} utterances, "
          f"{len(dangling)} would be held ({len(dangling) / len(utterances):.0%})\n")
    for u in dangling:
        print(f"  HOLD  {u[:88]}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
