"""What the model is told about the disk queue.

The queue of finished lanes nobody has closed out is the conversation's own
list of LOOSE ENDS. "Attention" now names one thing only: an action due on
The user (vori/attention.py). So every line the model reads about the disk
queue says loose ends and points at `taskctl loose-ends`. The old
`taskctl attention list | close | count` verbs still work as aliases, so
nothing breaks mid-session; they are simply no longer what the model is told.
"""
from __future__ import annotations

VERB = "loose-ends"
#: the only actions the new verb carries; they run the old disk-queue handlers
ACTIONS = ("list", "close", "count")


def poke_line(count: int, label: str, age: str, summary: str) -> str:
    return (f"{count} loose end(s) are sitting from finished tasks, "
            f"unclosed — oldest is '{label}', finished {age} ago: {summary}. "
            f"Check `taskctl {VERB} list` and close what's been dealt "
            f"with. These are yours to settle, not for the user.")


def briefing_pointer() -> str:
    return f"`taskctl {VERB} list` has the loose ends."


def closed_notice(label: str, detail: str) -> str:
    return f"   ✓ [{label}] loose end closed — {detail}"


def not_a_loose_end(label: str) -> str:
    return f"{label} is not a loose end (finished and unclosed)"
