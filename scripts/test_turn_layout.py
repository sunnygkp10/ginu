#!/usr/bin/env python3
"""Vori's turn: one header, indented lines, tool calls as a tree — not a
label reprinted on every sentence.

Every spoken sentence used to call `Ui.speaker('claude', text)`, so a
three-sentence reply printed the word "claude" three times — the wrong
name, repeated for no reason. This checks the replacement: `_emit_claude`
opens a header once, lazily, on the first real content of the turn; tool
calls bundle behind a one-line lookahead so a run of them reads as ├─/└─
branches of one group instead of unrelated rows; and both halves of the
conversation are named for real, `_display_name` reusing `_greeting_name()`
rather than a second way to resolve who you are.

Run:  .venv/bin/python scripts/test_turn_layout.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import ui
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def edit(path: str) -> dict:
    return {"filePath": path, "structuredPatch": [{"lines": ["+line"]}]}


def is_header(t: str) -> bool:
    # vori's turn header: the ▌ gutter (same shape as your turns), the face
    # snapshot, then the bold product name closing the line.
    return t.startswith("▌") and t.endswith(ui.PRODUCT)


print("\n  turn layout\n")

# -- naming: both halves, for real -------------------------------------------
# `_greeting_name()` reads `CFG.OWNER_NAME` now, not the environment directly
# (config.py's `_env` pattern, alongside CFG.WAKE_WORD) — so this drives the
# same CFG field `owner.py`'s identity check has no name to offer, mutated
# directly the way `CFG.MUTE` already is in scripts/test_wake.py, rather than
# the environment variable that only seeds it once at import time.
_saved_name = CFG.OWNER_NAME

CFG.OWNER_NAME = "Robin"
i = ui.Interface(on_line=lambda t: None)
i.speaker("you", "check the thresholds")
you_line = next(t for c, t in i.lines if c == "you")
check("the user's label is their real name", "robin" in you_line, True)
check("...lowercase, unlike the greeting's capitalised form",
      "Robin" in you_line, False)

i._emit_claude("Right.")
shown = "".join(t for _, t in i.lines)
check("Ginu's header says Ginu", "Ginu" in shown, True)
check("...never the literal word claude", "claude" in shown.lower(), False)

# A long name truncates to a sane cap rather than blowing past it — and the
# message text after the label must still come through intact.
CFG.OWNER_NAME = "alexandra-jean-catherine"
j = ui.Interface(on_line=lambda t: None)
j.speaker("you", "hello")
label = j._display_name("you")
check("a very long name truncates to the label cap",
      len(label) <= j._LABEL_MAX, True)
check("...rather than being silently dropped",
      label, "alexandra-jean-catherine".lower()[: j._LABEL_MAX])
row = next(t for c, t in j.lines if c == "you")
check("the message text still follows the label intact",
      row.endswith("hello"), True)
check("...separated by at least one space even at the truncation cap",
      row.endswith(" hello"), True)

# A short name keeps the old fixed column's breathing room, unchanged.
CFG.OWNER_NAME = "al"
k = ui.Interface(on_line=lambda t: None)
k.speaker("you", "hi")
row = next(t for c, t in k.lines if c == "you")
check("a short name still gets the old 7-column minimum",
      row, f"▌ {'al':<7}hi")

CFG.OWNER_NAME = _saved_name

# -- header: once per turn, lazily, never orphaned ---------------------------
i = ui.Interface(on_line=lambda t: None)
i.status = lambda: {"activity": "speaking"}
for text in ("First.", "Second.", "Third."):
    i.mark_spoken(text)
headers = [t for _, t in i.lines if is_header(t)]
check("three sentences of one turn print exactly one header", len(headers), 1)
check("...and all three sentences still made it to the transcript",
      sum(1 for _, t in i.lines if t.strip() in ("First.", "Second.", "Third.")), 3)

# A turn that never produces real content — interrupted before a word was
# spoken — must not leave a header stranded with nothing under it.
i = ui.Interface(on_line=lambda t: None)
i.queue_pending("would have said this")
i.clear_pending()
check("an interrupted, never-spoken turn prints no header",
      any(is_header(t) for _, t in i.lines), False)

# Session shutdown calls flush_pending() as its own backstop — it has to
# close out a still-waiting tool branch too, or a turn that was pure tool
# calls loses its last call's display entirely rather than merely delaying it.
i = ui.Interface(on_line=lambda t: None)
i.note_activity(edit("shutdown.py"))
check("nothing shown yet — still waiting to see if a sibling arrives",
      len(i.lines), 0)
i.flush_pending()
check("flush_pending (the shutdown path) closes a waiting branch too",
      any(t.strip().startswith(ui.Interface._BRANCH_END.strip())
          for _, t in i.lines), True)

# A turn that is pure tool calls with no spoken summary still gets exactly
# one header, opened by the first call once it's actually flushed.
i = ui.Interface(on_line=lambda t: None)
check("nothing prints while a tool call waits on its verdict",
      len(i.lines), 0)
i.note_activity(edit("only_call.py"))
check("...still nothing — it might yet gain a sibling", len(i.lines), 0)
i._flush_branch(closing=True)
check("flushing a pure-tool-call turn prints one header",
      sum(1 for _, t in i.lines if is_header(t)), 1)

# The header is a snapshot of state at that moment, not a fixed glyph — the
# same live-face rendering the inline indicator uses, so it can say
# `thinking` or `muted` as honestly as it says `listening`.
for activity, eye in (("thinking", "◕"), ("muted", "✕")):
    i = ui.Interface(on_line=lambda t: None)
    i.status = lambda a=activity: {"activity": a}
    i._emit_claude("Content.")
    header = next(t for t in (t for _, t in i.lines) if is_header(t))
    check(f"a turn opening while {activity} shows that eye in its header",
          eye in header, True)

# -- tool calls as a tree, not unrelated lines --------------------------------
i = ui.Interface(on_line=lambda t: None)
i.note_activity(edit("a.py"))
i.note_activity(edit("b.py"))
i.note_activity(edit("c.py"))
i._flush_branch(closing=True)          # nothing else followed — end of turn
tool_rows = [t for c, t in i.lines if c == "tool"]
check("three consecutive calls: exactly one header for the whole run",
      sum(1 for _, t in i.lines if is_header(t)), 1)
check("...the first two get the tee (a sibling follows)",
      all(r.strip().startswith(ui.Interface._BRANCH_MID.strip())
          for r in tool_rows[:2]), True)
check("...and the last gets the elbow (closes the run)",
      tool_rows[2].strip().startswith(ui.Interface._BRANCH_END.strip()), True)
check("a diff line under a mid-run call continues the vertical stroke",
      any(t.strip().startswith(ui.Interface._BRANCH_CONT.strip())
          for c, t in i.lines if c == "diff.add"), True)

# A single isolated call — no sibling ever arrives — closes with the elbow,
# never the tee: there's no run to be a member of.
i = ui.Interface(on_line=lambda t: None)
i.note_activity(edit("solo.py"))
i._flush_branch(closing=True)
tool_rows = [t for c, t in i.lines if c == "tool"]
check("a lone call gets the elbow, not the tee",
      tool_rows[0].strip().startswith(ui.Interface._BRANCH_END.strip()), True)
check("...never the mid-run tee",
      ui.Interface._BRANCH_MID.strip() in tool_rows[0], False)

# A spoken sentence always closes whatever run of calls preceded it — it's
# never itself part of one, so it forces the pending branch's hand.
i = ui.Interface(on_line=lambda t: None)
i.note_activity(edit("only.py"))
i.mark_spoken("Done.")
tool_rows = [t for c, t in i.lines if c == "tool"]
check("a sentence right after one call closes it with the elbow",
      tool_rows[0].strip().startswith(ui.Interface._BRANCH_END.strip()), True)
check("...and the sentence itself follows, plainly indented",
      any(t == "  Done." for _, t in i.lines), True)

# You speaking again closes out the previous turn's branch too, and it
# appears BEFORE your new ruled line — chronological order preserved even
# though the print was deliberately delayed.
i = ui.Interface(on_line=lambda t: None)
i.note_activity(edit("pending.py"))
i.speaker("you", "next thing")
order = [c for c, _ in i.lines]
tool_idx = order.index("tool")
you_idx = order.index("you")
check("an unflushed branch prints before your interrupting turn, not after",
      tool_idx < you_idx, True)

# -- ASCII fallback, consistent with every other glyph in this module -------
_term = os.environ.get("TERM")
os.environ["TERM"] = "dumb"
try:
    j = ui.Interface(on_line=lambda t: None)
    j.note_activity(edit("a.py"))
    j.note_activity(edit("b.py"))
    j._flush_branch(closing=True)
    ascii_shown = "".join(t for _, t in j.lines)
finally:
    os.environ["TERM"] = _term if _term is not None else "xterm"
check("a dumb terminal groups tool calls with ASCII, not box-drawing",
      "|-" in ascii_shown, True)
check("...and closes the run with the ASCII elbow",
      "`-" in ascii_shown, True)
check("...no unicode branch glyphs leak in",
      any(c in ascii_shown for c in "├─└│"), False)

# -- the transcript stays readable: kinds are unchanged by the reshuffle ----
i = ui.Interface(on_line=lambda t: None)
i._emit_claude("A sentence.")
kinds = [c for c, _ in i.lines]
check("the header records as the header kind", kinds[0], "header")
check("the sentence itself keeps the claude kind, just unlabelled",
      kinds[1], "claude")
check("...and the text is still there to read, just not re-labelled",
      i.lines[1][1].strip(), "A sentence.")

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
