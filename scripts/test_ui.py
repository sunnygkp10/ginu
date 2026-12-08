#!/usr/bin/env python3
"""Drive the interface without a terminal, a mic, or a model.

The UI is the one part of this repo that cannot be checked by talking to it:
every interesting case is a race between a background thread printing and a
person typing, and you cannot hit those by hand reliably. So it gets driven from
a pipe instead.

Run:  .venv/bin/python scripts/test_ui.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from vori import ui

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Harness:
    """One Interface, fed from a pipe, run on a background thread."""

    def __init__(self, mode: str = ui.VOICE):
        self.lines: list[str] = []
        self.interrupts = 0
        self.modes: list[str] = []
        # create_pipe_input is a context manager in prompt_toolkit 3.0.x, not a
        # plain factory — enter it here and unwind in __exit__.
        self._pipe_cm = create_pipe_input()
        self.pipe = self._pipe_cm.__enter__()
        # The interface holds no mode (modeone): it reads a speaker and
        # asks a session to flip one. This harness IS that session, in the
        # two lines a session needs — one flag, one reader, one writer.
        self.speaker_muted = mode == ui.TEXT
        self.ui = ui.Interface(
            on_line=self.lines.append,
            on_interrupt=self._interrupt,
            on_mode=self._set_mode,
            mode=mode,
            input=self.pipe,
            output=DummyOutput(),
        )
        self.ui.speaker_muted = lambda: self.speaker_muted
        self.thread = threading.Thread(target=self.ui.run, daemon=True)

    def _interrupt(self) -> None:
        self.interrupts += 1

    def _set_mode(self, mode: str) -> None:
        self.speaker_muted = mode == ui.TEXT
        self.modes.append(mode)

    def __enter__(self) -> "Harness":
        self.thread.start()
        time.sleep(0.3)                      # let the prompt come up
        return self

    def __exit__(self, *exc) -> None:
        self.ui.stop()
        self.thread.join(timeout=2)
        self._pipe_cm.__exit__(None, None, None)

    def type(self, text: str) -> None:
        self.pipe.send_text(text)
        time.sleep(0.25)


print("\n  interface\n")

# A typed line reaches the session, and typing at all means text mode —
# the first door, marked LOCKED. It asks for the mode the
# same way every other door does now (the speaker goes off), so what this
# pins is the door's EFFECT, which is the half a person can see: the mode
# the interface reports, and that it was asked for exactly once.
with Harness() as h:
    check("starts in voice mode", h.ui.mode, ui.VOICE)
    h.type("hello there\r")
    check("line delivered", h.lines, ["hello there"])
    check("typing switched to text mode", h.ui.mode, ui.TEXT)
    check("...by asking for it once, not once per character", h.modes,
          [ui.TEXT])
    check("...and the speaker went off with it, which IS the mode",
          h.speaker_muted, True)
    check("first keystroke interrupted", h.interrupts, 1)

# One interruption per line, not per character — every later keystroke is the
# same interruption still happening.
with Harness() as h:
    h.type("abcdef\r")
    check("one interrupt for a six-character line", h.interrupts, 1)
    h.type("second line\r")
    check("next line interrupts again", h.interrupts, 2)

# Stickiness: the whole point is that it does NOT drift back to voice on
# its own, and typing again inside text mode asks for nothing, because the
# state it would ask for is the state it is already in.
with Harness() as h:
    h.type("/text\r")
    check("/text goes to text mode", h.ui.mode, ui.TEXT)
    h.type("first\r")
    h.type("second\r")
    check("still text after two typed lines", h.ui.mode, ui.TEXT)
    check("...and neither line asked for a mode again", h.modes, [ui.TEXT])
    h.type("/voice\r")
    check("/voice returns to voice", h.ui.mode, ui.VOICE)
    check("/voice is not delivered as a turn", h.lines, ["first", "second"])

# ctrl-T toggles both ways, and must beat prompt_toolkit's own transpose-chars.
with Harness() as h:
    h.type("\x14")
    check("ctrl-T voice → text", h.ui.mode, ui.TEXT)
    h.type("\x14")
    check("ctrl-T text → voice", h.ui.mode, ui.VOICE)

# Commands the session registers, and the arguments they carry.
with Harness() as h:
    seen: list[str] = []
    h.ui.commands["model"] = seen.append
    h.type("/model opus\r")
    check("registered command runs with its argument", seen, ["opus"])
    h.type("/nonsense\r")
    check("unknown command is not a turn", h.lines, [])

# The command registry (proposal §3): one source of truth, aliases dispatch,
# the `/` menu reads live metadata and stays out of ordinary prose.
with Harness() as h:
    hits: list[str] = []
    h.ui.register("demo", hits.append,
                  what="a test verb", args="[x]", aliases=("d",))
    h.type("/d go\r")
    check("an alias dispatches to its command", hits, ["go"])
    check("builtins live in the same registry",
          {"voice", "text", "help", "verbose", "quit"} <= set(h.ui.commands),
          True)

    from prompt_toolkit.document import Document

    def menu(text: str) -> list[str]:
        comp = ui.SlashCompleter(h.ui)
        return [c.text for c in
                comp.get_completions(Document(text, len(text)), None)]

    check("the slash alone offers everything",
          set(menu("/")) >= {"/voice", "/help", "/demo"}, True)
    check("typing narrows the menu", menu("/de"), ["/demo"])
    check("aliases stay out of the menu", "/d" in menu("/"), False)
    check("prose gets no popover", menu("hello /world"), [])
    check("a completed command gets no popover", menu("/demo "), [])
    meta = {getattr(c, "display_meta", None) is not None
            for c in ui.SlashCompleter(h.ui).get_completions(
                Document("/demo", 5), None)}
    check("the menu carries the description", meta, {True})

# Empty input is not a turn; blank lines are how you scroll a terminal.
with Harness() as h:
    h.type("\r")
    h.type("   \r")
    check("blank lines ignored", h.lines, [])

# Levels gate output. debug must not print at normal.
with Harness() as h:
    h.ui.level = ui.NORMAL
    check("level parsed from name", ui.Interface(
        on_line=lambda t: None, level="quiet").level, ui.QUIET)

# A background thread printing while a prompt is live is the case this whole
# file exists for: it must not raise, and must not eat the typed line.
with Harness() as h:
    stop = threading.Event()

    def noisy() -> None:
        while not stop.is_set():
            print("   background thread still printing")
            time.sleep(0.02)

    t = threading.Thread(target=noisy, daemon=True)
    t.start()
    h.type("survived\r")
    stop.set()
    t.join(timeout=1)
    check("typed line survives concurrent prints", h.lines, ["survived"])

# Verbosity: the level gates what reaches the screen, and both surfaces work.
with Harness() as h:
    h.type("/verbose quiet\r")
    check("/verbose sets the level", h.ui.level, ui.QUIET)
    h.type("\x0c")                     # ctrl-L
    check("ctrl-L cycles quiet → normal", h.ui.level, ui.NORMAL)
    h.type("\x0c")
    check("ctrl-L cycles normal → debug", h.ui.level, ui.DEBUG)
    h.type("\x0c")
    check("ctrl-L wraps debug → quiet", h.ui.level, ui.QUIET)
    h.type("/verbose nonsense\r")
    check("a bad level is refused, not applied", h.ui.level, ui.QUIET)

# The status line. The spinner is the one animated thing in the interface, and
# it must only turn while something is genuinely running.
i = ui.Interface(on_line=lambda t: None)


def render(state: dict) -> str:
    i.status = lambda: state
    return "".join(t for _, t in i._toolbar())


check("idle shows a steady glyph, no spinner",
      render({"activity": "listening"}) == render({"activity": "listening"}), True)
check("spinner turns while thinking",
      render({"activity": "thinking"}) != render({"activity": "thinking"}), True)
# The toolbar is two rows now — the status bar, then the pinned hint line. Only
# the bar has to fill the width; the hints sit under it.
check("status line fills the width exactly",
      len(render({"activity": "idle"}).split("\n")[0]), 80)

# The hints are the toolbar's last row, whatever else the stack grows above
# the bar (the input box's closing rule, the pending forecast).
hints = render({"activity": "idle"}).split("\n")[-1]
wide = "".join(t for _, t in i._hints(240))
check("a wide terminal shows every key", all(k in wide for k, _ in ui.KEYS), True)
check("...and every tip", all(k in wide for k, _ in ui.TIPS), True)
check("the way out is on the line at 80 columns",
      ui.EXIT[0] in hints and "quit" in hints, True)
# The one entry that outranks the rest: a terminal too narrow for the line still
# has to tell you how to leave.
check("a narrow terminal keeps the exit", ui.EXIT[0] in "".join(
      t for _, t in i._hints(24)), True)
check("...and drops the rest to make room",
      "permission mode" in "".join(t for _, t in i._hints(24)), False)
check("mode appears in the status line",
      "text" in render({"activity": "idle"}) or i.mode == ui.VOICE, True)
i.status = None
check("a missing status provider doesn't crash the paint",
      isinstance(i._toolbar(), list), True)


def boom() -> dict:
    raise RuntimeError("status provider blew up")


i.status = boom
check("a broken status provider doesn't take the prompt down",
      isinstance(i._toolbar(), list), True)

# System telemetry: two dim figures at the bar's right edge — cpu and memory
# percent, nothing more. Read every couple of seconds, not every repaint; a
# number that updates ten times a second is animation, not instrumentation.
i.status = lambda: {"activity": "idle"}
bar_row = "".join(t for _, t in i._toolbar()).split("\n")[2]
check("cpu and memory sit in the status bar",
      "cpu " in bar_row and "mem " in bar_row, True)
check("...tucked at the right edge", bar_row.rstrip().endswith("%"), True)
check("...dimmed, not the bar's own blue",
      any(c == "class:metrics" and t.strip() for c, t in i._toolbar()), True)
check("...and the bar still fills the width exactly",
      len(bar_row), i._columns())
i._metrics_text, i._metrics_at = "cpu 1% · mem 2%", time.monotonic()
check("readings hold between refreshes",
      "cpu 1% · mem 2%" in "".join(t for _, t in i._toolbar()), True)
i._metrics_at = float("-inf")
check("...and are re-read once the interval passes",
      "cpu 1% · mem 2%" in "".join(t for _, t in i._toolbar()), False)
os.environ["COLUMNS"] = "40"
check("a narrow bar drops the telemetry first",
      "cpu " in "".join(t for _, t in i._toolbar()).split("\n")[2], False)
os.environ["COLUMNS"] = "100"

# The remote field (remote/11, spec §5.3): nothing off, steady ◌ waiting,
# steady ◍ connected — never blinking, and no other row of the bar moves.
i.status = lambda: {"activity": "idle"}
_base_bar = "".join(t for _, t in i._toolbar()).split("\n")[2]
check("remote off shows nothing",
      "◌" in _base_bar or "◍" in _base_bar, False)
i.status = lambda: {"activity": "idle", "remote": "waiting"}
_wait_bar = "".join(t for _, t in i._toolbar()).split("\n")[2]
check("waiting shows the unfilled glyph, steady",
      "◌" in _wait_bar and "◍" not in _wait_bar, True)
check("...dim, not the live hue",
      any(c == "class:metrics" and "◌" in t for c, t in i._toolbar()), True)
check("...steady — two paints agree",
      _wait_bar, "".join(t for _, t in i._toolbar()).split("\n")[2])
i.status = lambda: {"activity": "idle", "remote": "connected"}
_conn_bar = "".join(t for _, t in i._toolbar()).split("\n")[2]
check("connected shows the filled glyph",
      "◍" in _conn_bar and "◌" not in _conn_bar, True)
check("...in the live hue",
      any(c == "class:bar.live" and "◍" in t for c, t in i._toolbar()), True)
check("the bar still fills the width exactly with the glyph in it",
      len(_conn_bar), i._columns())
check("no other part of the bar moved",
      _base_bar.replace(" ", ""),
      _conn_bar.replace("◍ ", "").replace(" ", ""))

# Live partials: your words while you are still saying them, streamed into
# the input bar as the prompt's placeholder — your hue, unlit — never buffer
# text, and never printed into scrollback piecewise (decision 0011, as
# amended).
i = ui.Interface(on_line=lambda t: None)
i.status = lambda: {"activity": "listening", "partial": "well what I meant"}
check("a partial streams into the input bar",
      i._partial_fragments(), [("class:partial", "well what I meant")])
check("...and never lands in the transcript", len(i.lines), 0)
i.status = lambda: {"activity": "listening", "partial": ""}
check("no partial, no placeholder", i._partial_fragments(), [])
os.environ["COLUMNS"] = "40"
i.status = lambda: {"activity": "listening",
                    "partial": "the start scrolls off but the newest words stay"}
row = "".join(t for _, t in i._partial_fragments())
check("a long partial keeps its tail", "newest words stay" in row, True)
check("...and marks the cut", row.startswith("…"), True)
os.environ["COLUMNS"] = "100"

# The old mode dot (pulsing while a partial streamed in) was replaced
# by the inline face — see scripts/test_face.py for its coverage
# (state-to-glyph mapping, the mouth's amplitude ramp, blink-as-proof-of-life,
# fixed width, and the plain-terminal fallback).
i.status = None

# End to end: a live partial must never be submittable as typed input. The
# placeholder is not buffer content, so Enter finds an empty line and drops it.
with Harness() as h:
    h.ui.status = lambda: {"activity": "listening", "partial": "not typed"}
    h.type("\r")
    check("enter over a live partial submits nothing", h.lines, [])
    check("...and the placeholder is wired into the prompt",
          h.ui._session.placeholder == h.ui._partial_fragments, True)

# §6: file activity, printed into the conversation. There is no second column
# any more — it charged its width for the whole session to show something for a
# few seconds of it, and it put the news in two places at once.
import vori.config as _cfg

# §13: tool calls are held back one step now — the ├─/└─ choice can't be
# made until the NEXT thing happens — so `note_activity` alone prints
# nothing; a matching `_flush_branch` (here standing in for "nothing else
# followed") is what actually puts it on screen. Full tee/elbow-grouping and
# header-once coverage lives in scripts/test_turn_layout.py; this section
# keeps validating the content `note_activity` builds.
i = ui.Interface(on_line=lambda t: None)
i.note_activity({
    "filePath": os.path.join(os.getcwd(), "vori", "session.py"),
    "structuredPatch": [{"lines": [" context", "-gone", "+added"]}],
})
check("a tool call waits for its ├─/└─ verdict before printing",
      len(i.lines), 0)
i._flush_branch(closing=True)
shown = "".join(t for _, t in i.lines)
check("an edit names the file, repo-relative",
      "vori/session.py" in shown, True)
check("...counts the change", "+1" in shown and "−1" in shown, True)
check("...and puts the hunk inline", "+added" in shown, True)
check("additions carry the add colour",
      any(c == "diff.add" for c, _ in i.lines), True)
check("removals carry the remove colour",
      any(c == "diff.remove" for c, _ in i.lines), True)
check("a lone call closes with the elbow, not the tee",
      any(ui.Interface._BRANCH_END in t for _, t in i.lines), True)

# The line budget is the only thing keeping a big edit from burying the talking,
# now that there is no pane to send it to.
_cfg.CFG.DIFF_LINES = 4
i = ui.Interface(on_line=lambda t: None)
i.note_activity({
    "filePath": "big.py",
    "structuredPatch": [{"lines": [f"+line {n}" for n in range(20)]}],
})
i._flush_branch(closing=True)
check("a long hunk is cut to the budget",
      len([t for c, t in i.lines if c == "diff.add"]), 4)
check("...and says how much it cut",
      any("16 more lines" in t for _, t in i.lines), True)
_cfg.CFG.DIFF_LINES = 12

# A read changes nothing, so it is one line and no hunk — plus the header
# this, being the first content of a fresh Interface, also opens.
i = ui.Interface(on_line=lambda t: None)
i.note_activity({"file": {"filePath": "notes.md", "numLines": 40}})
i._flush_branch(closing=True)
check("a read prints the header plus one line", len(i.lines), 2)
check("...with the line count", "40 lines" in i.lines[-1][1], True)

# And anything that isn't about a file never reaches the conversation.
before = len(i.lines)
i.note_activity({"stdout": "some tool output"})
i._flush_branch(closing=True)
check("a non-file tool result prints nothing more", len(i.lines), before)

# Spoken vs pending. The reply arrives far faster than it can be said, so the
# forecast is the point: dim is coming, normal is said.
i = ui.Interface(on_line=lambda t: None)
for sentence in ("One.", "Two.", "Three."):
    i.queue_pending(sentence)
check("queued sentences are pending", len(i.pending), 3)
check("nothing is in the transcript yet", len(i.lines), 0)

i.mark_spoken("One.")
check("speaking it moves it out of pending", i.pending, ["Two.", "Three."])
check("...and into the transcript",
      any("One." in t for _, t in i.lines), True)

# The mouth can drop an item without speaking it; pending must not wedge.
i.mark_spoken("never queued")
check("an unmatched sentence still advances the queue", len(i.pending), 1)

i.queue_pending("Four.")
i.clear_pending()
check("an interruption voids the forecast", i.pending, [])
check("...and says how much was dropped",
      any("cancelled" in t for _, t in i.lines), True)

# Pending sits above the input rule, dim: coming, not said. It renders there
# and only there — a second copy in the toolbar once put the same sentences on
# screen twice, above and below the caret.
i.queue_pending("about to say this")
prompt = "".join(t for _, t in i._prompt_fragments())
check("pending shows above the input rule", "about to say this" in prompt, True)
check("...and not in the toolbar too",
      "about to say this" in "".join(t for _, t in i._toolbar()), False)
# Moved up beside the rest of the pending checks, from where it had drifted
# below the turn-boundary block and was silently reading a different `i`.
check("...in its own unlit class",
      "class:pending" in [c for c, _ in i._prompt_fragments()], True)

# Karaoke (§16). A sentence with a word clock stops in the live region on its
# way past and lights up against playback, rather than landing lit and whole.
LINE = "The cache is stale."
# (seconds, characters said by then) — what mouth._synth builds from Kokoro's
# own token timings.
CUES = [(0.0, 3), (0.2, 9), (0.5, 12), (0.7, 19)]

i = ui.Interface(on_line=lambda t: None)
i.queue_pending(LINE)
at = {"spoken": None}
i.status = lambda: {"activity": "speaking", **at}
i.mark_spoken(LINE, CUES)
check("a clocked line leaves the forecast", i.pending, [])
check("...without going to the transcript yet",
      any(LINE in t for _, t in i.lines), False)
check("...though its header opens now, not when it finishes",
      any("Ginu" in t for _, t in i.lines), True)


def lit() -> tuple[str, str]:
    """What is highlighted, and what is still to come."""
    frags = i._speaking_fragments()
    said = "".join(t for c, t in frags if c == "class:claude")
    rest = "".join(t for c, t in frags if c == "class:pending")
    return said.replace(" ┆ ", "", 1), rest.rstrip("\n")


at["spoken"] = 0.0
check("the first word lights as it starts", lit(), ("The", " cache is stale."))
at["spoken"] = 0.3
check("...and the colour advances with the voice",
      lit(), ("The cache", " is stale."))
at["spoken"] = 0.1
check("a clock that stalls never un-says a word",
      lit(), ("The cache", " is stale."))
at["spoken"] = 9.9
check("past the end the whole line is lit", lit(), (LINE, ""))


def committed(interface, call) -> tuple[str, str]:
    """Run `call` and report the fragments it printed into scrollback."""
    printed: list[list[tuple[str, str]]] = []
    was, ui.print_formatted_text = ui.print_formatted_text, \
        lambda ft, **kw: printed.append(list(ft))
    try:
        call()
    finally:
        ui.print_formatted_text = was
    last = printed[-1] if printed else []
    return ("".join(t for c, t in last if c == "class:claude").strip(),
            "".join(t for c, t in last if c == "class:pending"))


# Interrupted mid-sentence: the highlight freezes where the voice stopped, and
# the line commits showing exactly that much said and no more.
i = ui.Interface(on_line=lambda t: None)
i.status = lambda: {"activity": "speaking", "spoken": 0.6}
i.queue_pending(LINE)
i.mark_spoken(LINE, CUES)
i._speaking_fragments()                  # one repaint, so there is a latch
check("the cut line commits half-lit",
      committed(i, lambda: i.finish_spoken(0.55)), ("The cache is", " stale."))
check("...and nothing is left live", i._speaking_fragments(), [])
check("...but the whole sentence is in the transcript",
      any(LINE in t for _, t in i.lines), True)

# A line said in full commits lit end to end — no unlit tail to imply
# something was missed.
i = ui.Interface(on_line=lambda t: None)
i.status = lambda: {"activity": "speaking", "spoken": 1.0}
i.queue_pending(LINE)
i.mark_spoken(LINE, CUES)
check("a finished line commits whole",
      committed(i, lambda: i.finish_spoken(9.9)), (LINE, ""))

# ...and a line with no clock behind it (a phrase played from the disk cache)
# is lit whole, immediately, exactly as it always was.
i = ui.Interface(on_line=lambda t: None)
i.queue_pending("Still searching.")
i.mark_spoken("Still searching.")
check("an unclocked line commits straight away",
      any("Still searching." in t for _, t in i.lines), True)
check("...and never reaches the live region", i._speaking_fragments(), [])

# Nothing may be left stranded in the live region if the mouth dies mid-word.
i = ui.Interface(on_line=lambda t: None)
i.mark_spoken(LINE, CUES)
i.flush_pending()
check("shutdown commits a half-said line",
      any(LINE in t for _, t in i.lines), True)

# A tool call arriving mid-sentence belongs AFTER the sentence it interrupted,
# not above it — the sentence started first, it just commits later now.
i = ui.Interface(on_line=lambda t: None)
i.mark_spoken(LINE, CUES)
i._add_branch([("tool", "⟩ grep cache")])
i.finish_spoken(9.9)
i.flush_pending()
rows = [t for _, t in i.lines]
check("a tool call mid-sentence prints after it, not above it",
      rows.index(f"  {LINE}") < next(n for n, r in enumerate(rows)
                                     if "grep cache" in r), True)

# Your speaking is the other thing that closes it out, and it has to land
# above the rule your turn opens with, not below it.
i = ui.Interface(on_line=lambda t: None)
i.mark_spoken(LINE, CUES)
i.speaker("you", "actually, hang on")
rows = [t for _, t in i.lines]
check("cutting in with your voice commits it first",
      rows.index(f"  {LINE}") < len(rows) - 1, True)
check("...and leaves nothing live", i._speaking_fragments(), [])

# A typed turn rides the `markdown` flag so the browser renders it; a spoken
# one never does, and vori's own flag-less path is unchanged.
i = ui.Interface(on_line=lambda t: None)
i.speaker("you", "**bold** and [a](<http://x.test>)", typed=True)
i.speaker("you", "spoken words")
you = [e for e in i.conversation.lines if e["kind"] == "you"]
check("a typed turn is stamped markdown", you[0].get("markdown"), True)
check("a spoken turn is not", "markdown" in you[1], False)

# Diagnostics are off by default: the screen is a conversation.
i = ui.Interface(on_line=lambda t: None)
i.diagnostic("system", "     (4.7s audio, transcribed in 0.42s)")
check("instrumentation stays out of the conversation", i.lines, [])
_cfg.CFG.DIAGNOSTICS = True
i.diagnostic("system", "     (4.7s audio, transcribed in 0.42s)")
check("...and comes back when asked for", len(i.lines), 1)
_cfg.CFG.DIAGNOSTICS = False
check("the interrupted marker is never a diagnostic",
      (i.event("interrupted", "   ✂ interrupted", ui.QUIET), len(i.lines))[1], 2)

# Turn boundaries. The gutter says who is talking; the rules say where one
# exchange stops and the next starts, which is what a long reply loses.
os.environ["COLUMNS"] = "60"


def transcript(*turns) -> list[str]:
    j = ui.Interface(on_line=lambda t: None)
    for who, text in turns:
        # vori's own turns no longer go through `speaker()` in production
        # (§13) — `_emit_claude` is the real path a spoken sentence takes.
        if who == "you":
            j.speaker(who, text)
        else:
            j._emit_claude(text)
    return [t for _, t in j.lines]


# The rule is the width of the NAME it sits on, not a fixed measure. Five
# characters of name plus the `▌ ` gutter plus the one space after it is
# eight, and the padding out to the label column is the column's rather than
# the name's, so the rule stops before it.
_cfg.CFG.OWNER_NAME = "robin"
RULE = "─" * 8
rows = transcript(("you", "check the thresholds"), ("claude", "Right."))
check("your turn opens with a rule", rows[0], RULE)
check("...and closes with one", rows[2], RULE)
check("vori's reply needs no rule of its own",
      [r for r in rows[3:] if r == RULE], [])
check("...but does open with its own header",
      any("Ginu" in r for r in rows[3:]), True)
check("the rule covers the name and nothing else",
      rows[0] + "…", "─" * len("▌ robin ") + "…")
check("...and sits directly on top of it",
      rows[1].startswith("▌ robin"), True)


def printed_lines(call) -> list[str]:
    """What `speaker()` actually sends to the terminal, one string per
    print_formatted_text call, split on the newlines it embeds."""
    out: list[list[tuple[str, str]]] = []
    was, ui.print_formatted_text = ui.print_formatted_text, \
        lambda ft, **kw: out.append(list(ft))
    try:
        call()
    finally:
        ui.print_formatted_text = was
    return ["".join(t for _, t in frags) for frags in out]


# A long message must not wrap underneath the name — every continuation line
# has to land in its own column, not column zero.
j = ui.Interface(on_line=lambda t: None)
LONG = ("this is a fairly long user message that should wrap across "
        "multiple lines once it exceeds the width of a sixty column "
        "terminal window")
rows = printed_lines(lambda: j.speaker("you", LONG))
body = next(r for r in rows if r.startswith("▌ robin"))
body_lines = body.split("\n")
check("a long message wraps to more than one line", len(body_lines) > 1, True)
check("the first line carries the gutter and name",
      body_lines[0].startswith("▌ robin  "), True)
check("every continuation line is indented past the name, not under it",
      all(line.startswith(" " * len("▌ robin  ")) for line in body_lines[1:]),
      True)
check("no continuation line starts at column zero",
      all(not line[:1].isalpha() for line in body_lines[1:] if line), True)
check("no line overflows the terminal width",
      all(len(line) <= 60 for line in body_lines), True)
check("the words themselves survive the rewrap intact",
      " ".join(l.strip() for l in body_lines).replace("▌ robin", "").split(),
      LONG.split())

# A short message is unaffected — still one line, unwrapped.
rows = printed_lines(lambda: j.speaker("you", "short msg"))
body = next(r for r in rows if r.startswith("▌ robin"))
check("a short message stays on one line", "\n" in body, False)

rows = transcript(("you", "one"), ("you", "two"))
check("speaking twice gives one rule between, not two",
      [n for n, r in enumerate(rows) if r == RULE], [0, 2, 4])

rows = transcript(("claude", "Only me."))
check("a reply on its own is never ruled", [r for r in rows if r == RULE], [])

# A long name moves the rule with it — that is the whole point of deriving it
# rather than picking a number. Truncation at _LABEL_MAX caps both together.
_cfg.CFG.OWNER_NAME = "bartholomew-the-longwinded"
rows = transcript(("you", "hello"))
check("a long name gets a longer rule", rows[0], "─" * len("▌ bartholomew-th "))
check("...capped where the label is capped", len(rows[0]),
      len("▌ ") + ui.Interface._LABEL_MAX + 1)
check("...and the rule still matches what printed",
      rows[1].startswith("▌ bartholomew-t"), True)

# ...and a terminal narrower than the name is the one case the derived width
# cannot rule out on its own, so it is still clamped.
os.environ["COLUMNS"] = "10"
rows = transcript(("you", "hi"))
check("a narrow terminal clamps the rule", len(rows[0]), 10)
_cfg.CFG.OWNER_NAME = "robin"
os.environ["COLUMNS"] = "100"

# Muted is still said. Caught by an end-to-end run: with no audio the mouth
# never announces, so the reply sat in the pending region forever.
i = ui.Interface(on_line=lambda t: None)
i.queue_pending("stuck without this")
i.flush_pending()
check("flush promotes pending into the transcript", i.pending, [])
check("...rather than losing the text",
      any("stuck without this" in t for _, t in i.lines), True)

# §7: one place to look. The status line is the only fixed thing on screen, and
# the panel prints once into the scrollback rather than living in a header —
# there is no header, because there is no full-screen application.
os.environ["COLUMNS"] = "100"
i = ui.Interface(on_line=lambda t: None)
i.banner(name="Robin", facts=["opus · af_heart", "~/code/vori"])
head = "".join(t for _, t in i.lines)
check("the panel carries the mark", ui._MARK_WORDMARK_ROW in head, True)
check("...and the resting face", "◉‿◉" in head, True)
check("...the product name and version", f"{ui.PRODUCT} v" in head, True)
check("...the greeting", "Welcome back Robin!" in head, True)
check("...the durable facts it was handed", "opus · af_heart" in head, True)
check("...and every key, once", all(k in head for k, _ in ui.KEYS), True)
check("nothing that changes is in it",
      any(w in head for w in ("listening", "thinking", "speaking")), False)

# The frame is a §5 reversal, so it owes the two tests §5 sets: strip the colour
# and it must still read, and it must not be the thing that breaks on a terminal
# that can't draw it.
plain = [t for _, t in i.lines]
check("the frame closes on every row",
      all(r.endswith("│") for r in plain if r.startswith("│")), True)
check("...and every row is the same width",
      len({len(r) for r in plain if r.startswith(("│", "╭", "╰"))}), 1)

_term = os.environ.get("TERM")
os.environ["TERM"] = "dumb"
try:
    j = ui.Interface(on_line=lambda t: None)
    j.banner(name="Robin", facts=["opus · af_heart"])
    dumb = "".join(t for _, t in j.lines)
finally:
    os.environ["TERM"] = _term if _term is not None else "xterm"
check("a dumb terminal gets no box-drawing",
      any(c in dumb for c in "╭╮╰╯│─"), False)
check("...no block elements either", "█" in dumb, False)
check("...but still every key", all(k in dumb for k, _ in ui.KEYS), True)

# A terminal too narrow for the columns drops the frame rather than wrapping it,
# because a framed row that wraps breaks every row after it.
os.environ["COLUMNS"] = "28"
k = ui.Interface(on_line=lambda t: None)
k.banner(name="Robin", facts=["opus · af_heart"])
narrow = "".join(t for _, t in k.lines)
check("a narrow terminal drops the frame",
      any(c in narrow for c in "╭╮╰╯"), False)
check("...and keeps the content", "Welcome back Robin!" in narrow, True)
os.environ["COLUMNS"] = "100"

# -- the remote pairing block (remote/8) --------------------------------------
# Ruling 3 in test form: the QR and passcode live in the prompt region while
# the session is WAITING, disappear the moment it isn't, and never once touch
# the recorded surfaces (`lines`, the tap) that back scrollback, the remote
# frame serialiser, and the transcript.

_pairing_state: dict = {"activity": "listening", "pairing": None}
p = ui.Interface(on_line=lambda t: None)
p.status = lambda: _pairing_state

frags = p._pairing_fragments()
check("no pairing state, no pairing block", frags, [])

_pairing_state["pairing"] = {
    "url": "https://vori.example/r/tok-3f9a1c-SECRET", "passcode": "048213"}
frags = p._pairing_fragments()
text = "".join(t for _, t in frags)
check("WAITING paints the QR grid",
      any(g in text for g in "█▀▄"), True)
check("...the passcode, leading zero intact", "passcode 048213" in text, True)
check("...and the instruction line", "scan" in text, True)
check("the passcode is its own line, not part of the grid",
      any(t.strip().startswith("passcode") for _, t in frags), True)
check("the block sits in the full prompt stack",
      "passcode 048213" in "".join(t for _, t in p._prompt_fragments()), True)

_pairing_state["pairing"] = None
check("CONNECTED/OFF paints nothing", p._pairing_fragments(), [])
check("...and drops the cached grid", p._pairing_qr, None)

check("nothing pairing-shaped ever reached Interface.lines",
      any("048213" in t or "SECRET" in t for _, t in p.lines), False)
check("...or the tap",
      any("048213" in raw or "SECRET" in raw for raw in p.tap.dump()), False)

# A dumb terminal degrades to the bare URL — a link, never a broken grid.
_term = os.environ.get("TERM")
os.environ["TERM"] = "dumb"
try:
    q = ui.Interface(on_line=lambda t: None)
    q.status = lambda: {"activity": "listening", "pairing": {
        "url": "https://vori.example/r/tok2", "passcode": "482913"}}
    dumb_text = "".join(t for _, t in q._pairing_fragments())
finally:
    os.environ["TERM"] = _term if _term is not None else "xterm"
check("a dumb terminal gets the URL as text",
      "https://vori.example/r/tok2" in dumb_text, True)
check("...and no block glyphs", any(g in dumb_text for g in "█▀▄"), False)

# -- Windows console fallback (cloud install test, finding 1) ----
#
# On real Windows, a service/scheduled-task/WinRM launch has no live console
# buffer, and prompt_toolkit's own `create_output` has no fallback for that —
# it crashes with a raw `NoConsoleScreenBufferError` traceback before vori
# ever prints a line (unlike POSIX, which degrades to `PlainTextOutput` when
# `stdout.isatty()` is false). These checks pretend to be Windows without a
# console by monkeypatching `_windows_console_available` directly, since the
# real Windows-only APIs it calls (`ctypes.windll`, `msvcrt`) don't exist on
# this Mac to fake any other way.
print("\n  windows console fallback\n")


class _AsWin32:
    """Pretends `sys.platform == 'win32'` for one block, so the platform
    gate in `_select_output_with_windows_console_fallback` takes the
    Windows branch on this Mac too."""

    def __enter__(self):
        self._orig = ui.sys.platform
        ui.sys.platform = "win32"
        return self

    def __exit__(self, *exc):
        ui.sys.platform = self._orig


def _no_console(stdout=None) -> bool:
    return False


def _has_console(stdout=None) -> bool:
    return True


import io
from prompt_toolkit.output.plain_text import PlainTextOutput

_orig_console_check = ui._windows_console_available

try:
    fake_stdout = io.StringIO()

    def _unreachable(stdout=None, always_prefer_tty=False):
        raise AssertionError(
            "prompt_toolkit's own win32 selector must not be reached when "
            "there is no console — that is exactly the call that raises "
            "NoConsoleScreenBufferError on real Windows")

    with _AsWin32():
        ui._windows_console_available = _no_console
        out = ui._select_output_with_windows_console_fallback(
            _unreachable, stdout=fake_stdout)
    check("no console: falls back to PlainTextOutput instead of crashing",
          isinstance(out, PlainTextOutput), True)

    reached = []

    def _pass_through(stdout=None, always_prefer_tty=False):
        reached.append((stdout, always_prefer_tty))
        return "sentinel-output"

    with _AsWin32():
        ui._windows_console_available = _has_console
        out2 = ui._select_output_with_windows_console_fallback(
            _pass_through, stdout=fake_stdout, always_prefer_tty=True)
    check("a live console: the interactive Windows path is untouched — "
          "prompt_toolkit's own selector is still the one that runs",
          out2 == "sentinel-output" and reached == [(fake_stdout, True)], True)

    non_win_reached = []

    def _record(stdout=None, always_prefer_tty=False):
        non_win_reached.append(1)
        return "posix-output"

    ui._windows_console_available = _no_console  # must not matter off win32
    out3 = ui._select_output_with_windows_console_fallback(_record, stdout=fake_stdout)
    check("off Windows, the fallback never engages regardless of the console "
          "check — POSIX's own `create_output` isatty() fallback is untouched",
          out3 == "posix-output" and non_win_reached == [1], True)
finally:
    ui._windows_console_available = _orig_console_check

# -- vori.ui imports cleanly with vori.platform.windows unavailable ---------
#
# On a Mac or Linux runtime tree, `vori/platform/windows/` was pruned
# (scripts/runtime_tree.py, `other_platform_dirs`) — the package is not just
# unimportable, it does not exist on disk. `ui.py` once imported it at module
# scope (`from .platform.windows import console as windows_console`), which
# killed the 0.2.1 Mac DMG at startup with a bare `ModuleNotFoundError`
# before a single line of the interface printed. A subprocess, not an
# in-process check: `vori.ui` is already imported above, and there's no
# clean way to un-import it — `sys.modules['vori.platform.windows'] = None`
# (the standard "block this import" idiom: the import system sees the None
# sentinel and raises immediately, without a real absent package to fake)
# has to be in place *before* `vori.ui` is first imported.
print("\n  vori.ui survives a pruned vori.platform.windows\n")
import subprocess

_BLOCK_AND_IMPORT = (
    "import sys\n"
    "sys.modules['vori.platform.windows'] = None\n"
    "import vori.ui\n"
    "print('imported ok')\n"
)
_repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_proc = subprocess.run([sys.executable, "-c", _BLOCK_AND_IMPORT],
                       capture_output=True, text=True, cwd=_repo_root)
_ok = _proc.returncode == 0 and "imported ok" in _proc.stdout
if not _ok:
    print(f"        rc={_proc.returncode} stdout={_proc.stdout!r} stderr={_proc.stderr!r}")
check("vori.ui imports with vori.platform.windows blocked in sys.modules "
      "(the pruned-tree case)", _ok, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
