"""The thing that owns the screen.

Before this existed, sixty-six `print()` calls fired from six threads straight at
stdout. That works right up until something wants to *stay* on screen — a prompt
you can type at, a status line, a region that repaints. Then every one of those
prints is a thread scribbling through it.

So: one object owns stdout, and everything else asks it. `patch_stdout` makes
the existing prints safe without touching a single one of them, and `event()`
gives new output one seam to come through so the styling lives here rather than
at 66 call sites.
It stays *inside* your terminal deliberately. An earlier draft drew a
full-screen two-column application; that meant taking over the window, redrawing
a header, and reimplementing scrollback and selection badly. The terminal
already does all three. So this is ordinary scrollback with a prompt pinned at
the bottom, and file activity prints in the conversation as it happens

Colours are declared once, as named roles. Reaching for a raw escape sequence
anywhere else is how the last theme ended up spread across 66 call sites.
"""

from __future__ import annotations

import os
import shutil
import sys
import textwrap
import threading
import time
from collections import deque
from datetime import datetime
from dataclasses import dataclass
from typing import Callable, Sequence

import psutil

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.styles import Style

from . import __version__, activity
from . import brand as _brand
from .config import CFG
from .state.schema import (CONVERSATION_LINE_BOUND, MACHINE_CHANNEL_LINE_BOUND,
                           ConversationSlice, MachineChannelSlice)
from .storage import machine as machine_log

# -- deep field ------------------------------------------------------------
#
# Named for the Hubble/JWST exposures: mostly black, a few precise points of
# light. That is the rule as much as the palette — the terminal stays dark and
# colour is spent only where it carries meaning.
#
# The organising idea is a warm/cool split: you are warm, the machine is cool,
# unspoken text is unlit. It separates on luminance as well as hue, so it
# survives colour-blindness and a greyscale terminal, which a red/green split
# would not. Values are Tokyo Night's, chosen because they are already proven
# legible at small sizes on dark backgrounds.
PALETTE = {
    "you": "#E8B974",           # amber — instrument glow, the human in the loop
    "claude": "#7AA2F7",        # azure — legible blue, not ANSI blue
    # Everything below the conversation is drawn inside prompt_toolkit's bottom
    # toolbar, which defaults to `reverse` — a full-width light fill on every row
    # it owns. Only `bar` wants a fill, and it paints its own. Turned off at the
    # container, because overriding it per class only repaints
    # the cells that have text in them: the fill survived in the gaps, so the
    # hint row came out light where it was empty and dark under each shortcut.
    # A row cannot be half-dimmed — either the whole line is lit or none of it
    # is, and the fix has to happen where the fill originates.
    "bottom-toolbar": "noreverse bg:default",
    # Claude's hue, unlit: said vs about to be said.
    "pending": "#3E5A8C",
    # Your hue, unlit: heard vs vetted. What Whisper has made of the words you
    # are still saying, before the endpoint closes and the utterance is final.
    "partial": "#8A6F46",
    "tool": "#9D7CD8",          # nebula violet — neither speaker
    "live": "#89DDFF",          # ion cyan — only ever while something is running
    "interrupted": "#FF9E64",   # solar — urgent without being an error
    "error": "#F7768E",
    "system": "#565F89",        # everything §4 demotes lives here
    # The kinds `system` splits into (see the channel table below). Every one
    # of them renders as `system` grey today, deliberately: splitting the kind
    # and re-colouring it are two changes, and doing them together would make
    # the emission swap impossible to read as a no-op. A kind with no class of
    # its own prints in the terminal's default white, so these entries are what
    # let that swap be a pure retag. Colour differentiation, if the machine
    # feed ever wants it, is a later decision made against the feed's own
    # density — not guessed here.
    "rule": "#565F89",
    "header": "#565F89",
    "mark": "#565F89",
    "resumed": "#565F89",
    "divider": "#565F89",
    "unanswered": "#565F89",
    # a tour's lead is vori's words, read aloud — vori's colour
    "tour": "#7AA2F7",
    "notice": "#565F89",
    "gate": "#565F89",
    "device": "#565F89",
    "command": "#565F89",
    "held": "#565F89",
    "component": "#565F89",
    "diff.add": "#9ECE6A",
    "diff.remove": "#F7768E",   # deliberately `error` again — see §6
    # The inline face and the startup logo (§11) — colour is how the state
    # reads before the shape does. Zero new hues: green is `diff.add`'s hex,
    # amber and azure are already `you`'s and `claude`'s, and `muted` reuses
    # `error` the same way `diff.remove` does — a gated mic is close enough
    # in meaning to a failure to share its colour, and it has to be
    # unmistakably different from the other three.
    "state.listening": "#9ECE6A",
    "state.thinking": "#E8B974",
    "state.speaking": "#7AA2F7",
    "state.muted": "#F7768E",
    "bar": "bg:#1F2335 #7AA2F7",
    # The remote-session glyph while a phone is attached (remote/11): the
    # `live` hue riding the bar's fill — the same "only ever while something
    # is running" rule `live` already means. Its waiting twin needs no class
    # of its own; dim-on-the-bar is exactly what `metrics` already is.
    "bar.live": "bg:#1F2335 #89DDFF",
    # System telemetry, riding the bar's fill in `system` grey: readable when
    # you go looking for it, invisible when you don't.
    "metrics": "bg:#1F2335 #565F89",
    # The hint line is chrome you look past until you need it, and it is now the
    # only class that sets nothing at all — no colour, no fill. Every attribute
    # it carried was one more thing that could land on the cells with text and
    # not on the cells without, which is exactly how it kept reading as a patchy
    # row rather than a line. Inheriting the toolbar outright is the only version
    # that cannot come out half-lit: there is nothing left to differ.
    #
    # Successive fixes here each moved the seam instead of closing it — the keys
    # were brighter than their labels, then the spans were darker than the gaps.
    # The row is six words long. Nothing in it needs finding, so nothing in it
    # needs its own tone.
    "hint": "",
}

# -- channels ---------------------------------------------------------------
# Two channels, and one static table that decides which one a line belongs to.
# The rule the table is derived from, so it can be reasoned about rather than memorised:
#   Conversation is anything that is part of the exchange between the user and
#   vori, or that changes how the next thing in that exchange should be read.
#   Machine is vori's account of its own work and its own body.
#
# The channel is carried by the kind alone. There is deliberately no `channel`
# field on the wire: a second field that has to agree with the first is a bug
# waiting to happen, and it would let a caller put a turn header in the ops log
# by accident. If you want to move something between channels, move its kind.
#
# `system` is not in this table. It was the overloaded kind that made the split
# necessary — turn rules, headers, mode marks, gate drops and device notices
# all wore it, and telling them apart meant matching on the text. Each of those
# sites now names what it is. A residual `system` therefore falls to the
# default below, which is machine, which is the right way for it to fail.
# Unknown kinds are machine. The failure that costs least is a quieter
# conversation, not a noisier one: a machine line that leaks into the minutes
# is read as something vori said to the user and has to be reasoned about; a
# conversation line that lands in the feed is still there, one pane away, in
# the order it happened. So the default falls away from the conversation, and
# anything that genuinely belongs in the exchange has to say so by name.

CONVERSATION = "conversation"
MACHINE = "machine"

# Conversation kinds — the minutes.
KIND_YOU = "you"                    # the user's turn
KIND_CLAUDE = "claude"              # vori's sentences
KIND_RULE = "rule"                  # the turn rule, `────`
KIND_HEADER = "header"              # vori's turn header, `▌ ◒‿◒ vori`
KIND_MARK = "mark"                  # pause/resume, mode switch, barge-in,
                                    # presence — something changed about how
                                    # the lines around it should be read
KIND_COMPONENT = "component"        # a card vori put in front of the user on
                                    # purpose: content, not trace
# Resume design (§4.1, §9 step
# 6) — three boot-time marks, each carrying its own kind rather than riding
# KIND_MARK's text-differentiated grab-bag, because the client renders the
# divider's rules and day/time from `at`, which no other mark row needs.
KIND_RESUMED = "resumed"            # "Picked up where we left off."
KIND_DIVIDER = "divider"            # "New conversation" — client draws the
                                    # rules and the day/time from `at`
KIND_UNANSWERED = "unanswered"      # the user's last message before the gap got
                                    # no reply
KIND_TOUR = "tour"                  # a guided tour's lead line, said
                                    # verbatim — vori's words, flagged as
                                    # tour narration (tours decision 2)

# Machine kinds — the ops log.
KIND_NOTICE = "notice"              # task/worker/permission/review/swap news
KIND_TOOL = "tool"                  # one row per tool use, bundle heads
KIND_GATE = "gate"                  # utterance-gate drops, diagnostics
KIND_DEVICE = "device"              # audio, devices, remote peers
KIND_COMMAND = "command"            # slash-command output
KIND_HELD = "held"                  # a sentence vori held instead of speaking
KIND_ERROR = "error"                # severity, on its own path
KIND_DIFF_ADD = "diff.add"
KIND_DIFF_REMOVE = "diff.remove"

# A `held` row's `status` field (machine-channel.md §6.7) — severity as a
# field on one kind, the same shape an `error`-severity `notice` already uses,
# rather than three kinds that would all have to be re-collected later.
#
# It is the three outcomes a turn nobody heard can have, and the resume report
# phrases each differently: `recovered` is just what happened and needs no
# framing at all; `left` reads "X failed, I moved on"; `stopped` reads
# "stopped at X, waiting since — nothing queued behind it ran". "I stopped and
# waited" and "I moved on and left it standing" are opposite reads of the same
# silence, and this field is the only thing keeping them apart.
HELD_RECOVERED = "recovered"        # handled it; the chain carried on
HELD_LEFT = "left"                  # couldn't; left it standing, carried on
HELD_STOPPED = "stopped"            # nothing else can run until a human says
#: Weakest first. Ordered because a turn that declares twice resolves to the
#: strongest of what it said: a model that says "stopped" and then talks
#: itself down to "left" has already told us the chain is in doubt, and
#: holding the queue is the outcome that costs nothing to be wrong about.
HELD_STATUSES = (HELD_RECOVERED, HELD_LEFT, HELD_STOPPED)

#: The one table. Mirrored verbatim in `vori-types`; the kind names are the
#: contract between the two sides, so renaming one here is a wire change.
KIND_CHANNEL: dict[str, str] = {
    KIND_YOU: CONVERSATION,
    KIND_CLAUDE: CONVERSATION,
    KIND_RULE: CONVERSATION,
    KIND_HEADER: CONVERSATION,
    KIND_MARK: CONVERSATION,
    KIND_COMPONENT: CONVERSATION,
    KIND_RESUMED: CONVERSATION,
    KIND_DIVIDER: CONVERSATION,
    KIND_UNANSWERED: CONVERSATION,
    KIND_TOUR: CONVERSATION,
    KIND_NOTICE: MACHINE,
    KIND_TOOL: MACHINE,
    KIND_GATE: MACHINE,
    KIND_DEVICE: MACHINE,
    KIND_COMMAND: MACHINE,
    KIND_HELD: MACHINE,
    KIND_ERROR: MACHINE,
    KIND_DIFF_ADD: MACHINE,
    KIND_DIFF_REMOVE: MACHINE,
}

# The one exception to "unknown is machine", and it is a compatibility entry
# rather than a kind: a component line is recorded today with an empty kind and
# the component object riding alongside it (`_record`, `show_ansi`). It is a
# permission card or a visual vori chose to show the user — the one thing the
# quieter-failure default would get wrong, because demoting it hides a card they
# are being asked to answer. Kept out of `KIND_CHANNEL` so the mirrored table
# stays a clean set of names; delete this when nothing emits the empty kind.
_LEGACY_CHANNEL: dict[str, str] = {"": CONVERSATION}


def channel_of(kind: str) -> str:
    """Which channel a line of this kind belongs to.

    Total by construction: every kind classifies, and one it has never heard
    of classifies as `MACHINE`. Callers do not need to check membership first,
    which is the point — a `KeyError` here would be a crash on the printing
    path, and the printing path is the one place that must never raise.
    """
    channel = KIND_CHANNEL.get(kind)
    if channel is not None:
        return channel
    return _LEGACY_CHANNEL.get(kind, MACHINE)


# Encoding for `Interface.tap` lines: `kind\x1ftext`. \x1f (unit separator) is
# a control character real conversation text and tool output never contain,
# so it is a safe, unambiguous delimiter — no escaping needed on either side.
_TAP_SEP = "\x1f"


def decode_tap_line(raw: str) -> tuple[str, str]:
    """Split one `Interface.tap` line back into (kind, text).

    The one place that knows the tap's encoding, so a reader — split mode's
    conversation pane — never has to guess the format `_record` writes.
    Anything that predates the encoding (or arrives malformed) reads as
    unstyled text rather than raising.
    """
    kind, sep, text = raw.partition(_TAP_SEP)
    if not sep:
        return "", raw
    return kind, text


VOICE, TEXT = "voice", "text"

PRODUCT = "Ginu"

# The mark — §5's narrow exception to the ASCII-art ban, and now one design
# shared by two surfaces at two sizes: this five-row logo at startup, and the
# stripped-down face alone (see `_face_fragments`) inline at the prompt every
# repaint after. Strip this block's frame, plinth and wordmark rows and what
# is left is exactly the inline mark — deliberately, so the two never drift
# into being two pieces of art that happen to rhyme.
#
#   ▛▀▀▀▀▀▜
#   ▌ ◉‿◉ ▐
#   ▙▄▄▄▄▄▟
#   ▃▅█▇█▅▃
#   v o r i
#
# Every row is exactly seven characters — the ⟨⟨ ⟩⟩ sound brackets an earlier
# draft hung off the face row are gone (they stretched the mark wide, and the
# inline copy of them stretched the prompt worse) — and every codepoint was
# checked against `unicodedata.east_asian_width` before being chosen: none
# are Wide or Fullwidth, so none can render two terminal cells wide and skew
# the block against the frame around it.
_MARK_FRAME_TOP = "▛▀▀▀▀▀▜"        # U+259B, U+2580 x5, U+259C
_MARK_FRAME_BOTTOM = "▙▄▄▄▄▄▟"     # U+2599, U+2584 x5, U+259F
_MARK_PLINTH = "▃▅█▇█▅▃"           # U+2583 U+2585 U+2588 U+2587 U+2588 U+2585 U+2583
_MARK_WORDMARK_ROW = "v o r i"

# Pure ASCII, for a terminal `_plain_only` already distrusts with block
# glyphs — the codepoints above are all narrow, but a `TERM=dumb` session may
# not have the font coverage regardless, so this never reaches the block
# range at all.
MARK_ASCII = (
    "[ o_o ]",
    ".:|||:.",
    "v o r i",
)


def _mark_rows(eye: str = "◉", mouth: str = "‿") -> list[list[tuple[str, str]]]:
    """The five-row logo, as prompt_toolkit fragments. `eye`/`mouth` are
    parameters rather than baked into the constant so the exact glyphs the
    live indicator draws with (see `_EYE`, `_MOUTH_RAMP`) are the only ones
    that can ever appear here — one alphabet, not two.
    """
    return [
        [("class:system", _MARK_FRAME_TOP)],
        [("class:system", "▌ "),
         ("class:state.listening", f"{eye}{mouth}{eye}"),
         ("class:system", " ▐")],
        [("class:system", _MARK_FRAME_BOTTOM)],
        [("class:state.listening", _MARK_PLINTH)],
        [("class:claude bold", _MARK_WORDMARK_ROW)],
    ]

# The right half of the startup panel. Structured rather than one hint string,
# because the panel has to lay it out in a column and `/help` has to print the
# same facts — two copies of this list is how they drift apart.
# Keys are what your hands reach for; commands are what you forget you have.
# Mostly nothing appears in both — `/model` is absent because F3 is already
# there — but mute is the deliberate exception: both
# a key and `/mute` exist because muting is the one setting that can strand
# you, so the way back needs to be reachable by hand and nameable in words
# (/unmute) at once, not just one or the other the way every other setting
# gets away with. It used to also need to be reachable by *voice* for the
# same reason and specifically wasn't (the wake word sat behind a gate that
# ate it while muted) — fixed since, so "hey vori" is the third door out
# from any state, mute included, and is the one that matters most: hands are
# often not on the keyboard when they're needed.
#
# Mute and mode used to be two keys for what turned out to be one state
# (session.py's `_adopt_mode`): ctrl-T and MUTE_KEY now both just flip it.
# ctrl-T stays bound (removing it would let prompt_toolkit's transpose-chars
# back in) but only MUTE_KEY is advertised here — one row for one action,
# not two for the same one.
#
# F2/F3/F4 turned out to need `fn` held on macOS — the bare row is claimed by
# the OS (Mission Control, Dashboard, Spotlight, Launchpad) before a press
# ever reaches the terminal, unless "Use F1, F2, etc. as standard function
# keys" is on. The `_bindings()` registrations for f2/f3/f4 were always
# correct; they just couldn't fire on a default macOS keyboard layout. ctrl-P
# / ctrl-O / ctrl-G are the doors the UI actually advertises now, reachable
# with no modifier gymnastics; the F-keys stay bound underneath as a fallback
# for whichever terminal/OS/setting combination does let them through.

# The way out, kept as its own name because it is the one entry the hint bar is
# never allowed to drop. Everything else on that line is a convenience; this is
# the one you are stuck without, and it was missing from every surface —
# ctrl-C clears the line rather than quitting, so nothing on screen told you.
EXIT = ("ctrl-D", "quit")

# The mute key, named once so `_hint_items` can find and flip it, and so every
# other surface that tells you how to unmute (session.py's spoken/printed
# lines included) reads from here rather than duplicating the literal.
MUTE_KEY = "ctrl-G"

# The pause key: F5 under `fn`, ctrl-N without it.
# ctrl-N is prompt_toolkit's history-next, which the down arrow already
# covers — the same trade ctrl-P made for the permission cycle.
PAUSE_KEY = "ctrl-N"

# The unconditional escape hatch: resets the display
# layer to a known-good baseline — flowing conversation, focusable input —
# from any screen state, split mode included, and does nothing destructive
# the rest of the time. Named once for the same reason MUTE_KEY is: so this
# module's own binding, the hint bar, `/help`, the startup panel, and
# screen_app.py's status line can't drift apart the way F4 drifted from what
# actually reached the terminal before commit 3ff67aa. Unused by both
# prompt_toolkit's own defaults and Textual's Input widget (checked against
# both before picking it), and not a chord any terminal emulator or macOS
# itself intercepts.
PANIC_KEY = "ctrl-R"

KEYS = (
    ("ctrl-L", "verbosity"),
    ("ctrl-P", "permission mode"),
    ("ctrl-O", "model"),
    # Two short labels beside each other, not one long one: the hint line
    # has a fixed width budget (see `_hints`), and "— voice / text, either
    # way" was the pause row's cost. The two switches read as a pair now.
    (MUTE_KEY, "mute / unmute"),
    (PAUSE_KEY, "pause / unpause"),
    (PANIC_KEY, "reset display"),
    EXIT,
)

TIPS = (
    ("/mute", f'named-only — "hey {_brand.NAME}" wakes it'),
    ("/help", "every command and key"),
)


@dataclass(frozen=True)
class Command:
    """One entry in the single command registry (proposal §3).

    Everything that renders the command surface — the `/` completion menu,
    `/help`, and eventually the spoken "what can you do" summary — reads
    from these records, so there is exactly one place a command's name,
    description and argument shape live, and the surfaces cannot drift.

    Callable, delegating to its handler, so the registry values behave
    exactly like the bare callables they replaced — existing callers (and
    tests) that do `ui.commands["mute"]("off")` keep working, and a test
    that stuffs a raw lambda into the dict still dispatches.
    """

    name: str
    handler: Callable[[str], None]
    what: str = ""              # one line, in the register /help already uses
    args: str = ""              # the argument shape, e.g. "[on|off]"
    group: str = "session"      # for the spoken summary: 3-4 groups, never a list
    aliases: tuple[str, ...] = ()
    # harmless | consequential — who may run this WITHOUT asking. Stamped by
    # `register` from `commands.TIERS` rather than passed at the call site,
    # because the permission classifier has to read the same answer without
    # a session to ask (vori/commands.py explains why the table lives there).
    # It gates the ASSISTANT only: the person at the keyboard, and the person
    # at the browser, are the same person and neither is gated.
    tier: str = "consequential"

    def __call__(self, arg: str) -> None:
        self.handler(arg)


class SlashCompleter(Completer):
    """The `/` menu (proposal §3): every command surfaces, filtered as you type.

    Wakes only on a line that IS a bare command-in-progress — a leading
    slash, no space yet — so ordinary prose, and a command already typed out
    to its argument, never get a popover. Reads the live registry at each
    keystroke rather than snapshotting it, so a command registered after the
    prompt started (the session registers late) still appears.

    Aliases are dispatchable but deliberately absent here: the menu is the
    discovery surface, and showing /exit beside /quit doubles the list
    without adding a command.
    """

    def __init__(self, interface: "Interface") -> None:
        self._ui = interface

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text:
            return
        prefix = text[1:].lower()
        for name, cmd in self._ui.commands.items():
            if not name.startswith(prefix):
                continue
            # Tolerate a raw callable stuffed in by a test: dispatch treats
            # values as callables, so the menu must not assume more either.
            args = getattr(cmd, "args", "")
            yield Completion(
                f"/{name}",
                start_position=-len(text),
                display=f"/{name}" + (f" {args}" if args else ""),
                display_meta=getattr(cmd, "what", ""),
            )

# The one live interface, so modules that are not handed one can still report.
# It is a global, and in the rewrite it should not be — output is a dependency
# and belongs in a constructor. It earns its place
# here only because the alternative was threading an interface through `ears`,
# `mouth`, `aec` and `devices` purely so they could print, and this is a single
# explicit seam rather than 66 scattered ones.
_active: "Interface | None" = None


def attach(interface: "Interface") -> None:
    global _active
    _active = interface


def event(kind: str, text: str, level: int = 1) -> None:
    """Report something, from anywhere, whether or not an interface exists yet."""
    if _active is not None:
        _active.event(kind, text, level)
    elif level <= NORMAL:
        print(text)         # before the interface is up, or in a bare script


def diagnostic(kind: str, text: str, level: int = 1) -> None:
    """The same, for a measurement rather than a thing that happened.

    Its own seam beside `event` for the same reason `event` is one seam
    rather than 66 prints: the decision about whether instrumentation
    belongs on screen is one decision, and it should have one home.
    """
    if not CFG.DIAGNOSTICS:
        return
    event(kind, text, level)

# Levels, coarse to fine. `quiet` is what you use it at; `debug` is the
# threshold-tuning evidence that docs/lessons.md is built from.
QUIET, NORMAL, DEBUG = 0, 1, 2
_LEVEL_NAMES = {"quiet": QUIET, "normal": NORMAL, "debug": DEBUG}
LEVEL_NAMES = _LEVEL_NAMES     # public alias; /verbose cycles over these


def _style() -> Style:
    if os.environ.get("NO_COLOR"):
        return Style.from_dict({})
    return Style.from_dict(PALETTE)


def _color_depth() -> ColorDepth | None:
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return ColorDepth.DEPTH_1_BIT
    return None         # let prompt_toolkit detect and degrade on its own


def _plain_only() -> bool:
    """A terminal we should not send box-drawing or block elements to.

    `NO_COLOR` is not one of these — it asks for no *colour*, and the panel is
    still perfectly readable in one. `TERM=dumb` genuinely cannot be trusted
    with the characters, so it gets prose instead of a broken frame.
    """
    return os.environ.get("TERM") in {"dumb", ""}


# -- Windows console fallback (cloud install test, finding 1) --
#
# `prompt_toolkit.output.defaults.create_output` checks `stdout.isatty()` on
# POSIX and degrades to `PlainTextOutput` when there is no terminal — that's
# the whole reason vori boots cleanly under `ssh ... nohup ...` with no `-t`.
# The win32 branch has no equivalent check: it constructs `Win32Output`
# unconditionally, and that constructor calls `GetConsoleScreenBufferInfo`
# and raises `NoConsoleScreenBufferError` the instant there is no live
# console buffer to attach to — which is every service, scheduled task, or
# WinRM/SSM launch. Nothing downstream catches it, so it takes the whole
# process down with a raw traceback before the vault status line, before
# anything. This patches the selector so a missing console degrades the way
# POSIX's already does, checked *before* prompt_toolkit ever picks.

def _windows_console_available(stdout=None) -> bool:
    """Whether `stdout` is attached to a live Windows console buffer.

    Calls the platform module's implementation, and is a separate function
    here only so tests can monkeypatch it — the real implementation lives
    in vori.platform.windows.console. Imported here, not at module scope:
    `vori.platform.windows` doesn't exist in a darwin/linux runtime tree
    (`scripts/runtime_tree.py` prunes every target's package but its own),
    and this is only ever reached once `sys.platform == "win32"` has
    already been checked upstream.
    """
    from .platform.windows import console as windows_console
    return windows_console.is_available(stdout)


def _select_output_with_windows_console_fallback(original_create_output, stdout=None,
                                                   always_prefer_tty: bool = False):
    """`create_output`, Windows's missing console-fallback patched in.

    A standalone function, rather than only a closure installed by
    `_patch_windows_console_fallback`, so the no-console path can be
    exercised directly by a test — monkeypatching `_windows_console_available`
    — without a real Windows console (or a real absence of one) to trigger
    it. On every platform but Windows, and on Windows with a real console
    attached, this is a pure pass-through: the interactive path is
    untouched.
    """
    if sys.platform == "win32":
        probe = stdout if stdout is not None else sys.stdout
        if probe is not None and not _windows_console_available(probe):
            from prompt_toolkit.output.plain_text import PlainTextOutput
            return PlainTextOutput(probe)
    return original_create_output(stdout, always_prefer_tty)


def _patch_windows_console_fallback() -> None:
    """Install the fallback into `prompt_toolkit`'s own selector.

    A no-op on every platform but Windows. `AppSession.output` (what
    `print_formatted_text` and a `PromptSession`/`Application` built
    without an explicit `output=` both resolve through) imports
    `create_output` from this module *inside* its property getter, so
    patching the module attribute here is enough to reach every call site
    in this file without threading an explicit `output=` through each one.
    """
    if sys.platform != "win32":
        return
    from prompt_toolkit.output import defaults as _pt_output_defaults

    original = _pt_output_defaults.create_output
    if getattr(original, "_vori_console_fallback", False):
        return      # already patched — a second import must not double-wrap

    def _create_output(stdout=None, always_prefer_tty: bool = False):
        return _select_output_with_windows_console_fallback(
            original, stdout, always_prefer_tty)

    _create_output._vori_console_fallback = True
    _pt_output_defaults.create_output = _create_output


_patch_windows_console_fallback()


def _greeting_name() -> str:
    """Who to greet. `CFG.OWNER_NAME` (`VORI_USER`) if set, else what the
    profile holds (`call_me`, then `name`) — never the login name. One
    source, so the startup greeting and every turn label
    (`_display_name`) can't drift into naming you two different things.
    """
    raw = (CFG.OWNER_NAME or "").strip()
    if not raw:
        try:
            from .state import profile
            raw = profile.known_name()
        except Exception:       # noqa: BLE001 — a greeting never fails a boot
            raw = ""
    return raw[:1].upper() + raw[1:] if raw else ""


def format_divider_time(at: float) -> str:
    """`Mon 28 Sep, 09:40` (resume design §4.1) — always spelled out, never
    "today"/"yesterday", which goes stale while the divider stays on screen.
    Local time: the wall clock a person reads a divider by is theirs, not
    UTC's."""
    return datetime.fromtimestamp(at).strftime("%a %d %b, %H:%M")


def render_turn_text(who: str, text: str) -> str:
    """One `storage/sessions.py` turn row, rendered into the terminal's own
    grammar (resume design §4.3) — `▌ label  text` for a user turn, a
    `▌ vori` header plus an indented body for vori's, a plain indented line
    for a system nudge — so `conversation.history` hands the client exactly
    the shape a live line already prints, and it parses one grammar, not two
    (`Conversation.tsx`'s `▌ label  text` regex).

    Deliberately simpler than the live path: a logged turn carries no face
    state and was never split into per-sentence `claude` lines (one log row
    is the whole reply), so the header is the bare `▌ vori` and the body is
    one indented block rather than several.
    """
    if who == "user":
        label = (_greeting_name() or "you").lower()[:Interface._LABEL_MAX]
        width = max(len(label) + 1, Interface._LABEL_MIN)
        return f"{Interface._GUTTER}{label:<{width}}{text}"
    if who == "vori":
        body = "\n".join(f"  {line}" for line in (text or "").splitlines() or [""])
        return f"{Interface._GUTTER}{PRODUCT}\n{body}"
    return f"   {text}"


def _width(frags: Sequence[tuple[str, str]]) -> int:
    return sum(len(t) for _, t in frags)


def _truncate(frags: Sequence[tuple[str, str]], limit: int):
    """Cut a row to fit, keeping whole fragments where possible.

    Only ever reached when the terminal is narrower than the panel wanted; the
    alternative is a line that overflows and wraps, which breaks the frame on
    every row after it.
    """
    if _width(frags) <= limit:
        return list(frags)
    out, used = [], 0
    for cls, text in frags:
        if used + len(text) <= limit:
            out.append((cls, text))
            used += len(text)
        else:
            out.append((cls, text[: limit - used]))
            break
    return out


def _zip_columns(left, right, offset: int):
    """Lay two columns side by side, padding whichever runs out first."""
    rows = []
    for i in range(max(len(left), len(right))):
        lhs = list(left[i]) if i < len(left) else []
        rhs = list(right[i]) if i < len(right) else []
        rows.append(lhs + [("", " " * (offset - _width(lhs)))] + rhs
                    if rhs else lhs)
    return rows


class Stage:
    """One pre-flight step: a label, a live spinner while it runs, a verdict
    line once it's over (§14).

    The startup used to narrate itself in implementation terms —
    "initialising speech synthesis (Kokoro af_heart)…" — printed once and
    then silent for however long the load took, which reads as a hang, not
    a launch. A stage says what the step *means* ("warming up the voice"),
    animates while it genuinely runs, admits out loud when it's slow, and
    closes with ✔ or ✗. The implementation facts still print, at DEBUG,
    where the threshold-tuning evidence has always lived.

    The spinner repaints one line in place with a bare carriage return —
    no cursor addressing, no screen clearing — which is as far into
    hand-rolled terminal control as this module goes (§0 rejected the rest).
    It only ever runs before the prompt session owns the screen
    (`Interface.stage` refuses to animate after that), in a real tty, on a
    terminal `_plain_only` trusts; everywhere else a stage is two ordinary
    printed lines, start and verdict, and nothing moves.

    Any other thread printing mid-stage (the janitor, a worker) goes
    through `_record`, which clears the spinner's line first — the message
    lands whole, and the spinner redraws below it within a tick.
    """

    _SLOW_AFTER = 8.0        # seconds before the line admits it's slow
    _TIME_FROM = 3.0         # stages quicker than this don't get a time suffix

    def __init__(self, iface: "Interface", label: str, animate: bool) -> None:
        self._iface = iface
        self.label = label
        self._t0 = time.monotonic()
        self._note = ""
        self._width = 0
        self._finished = False
        self._stop = threading.Event()
        self._animate = animate
        if animate:
            self._thread = threading.Thread(
                target=self._spin, daemon=True, name=f"stage:{label}")
            self._thread.start()
        else:
            iface.event(KIND_NOTICE, f"  · {label}…", QUIET)

    def __enter__(self) -> "Stage":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        # A caller that already ruled (done/fail inside the block) wins;
        # otherwise a clean exit is a pass and an exception is a graceful
        # failure line — the exception itself still propagates, this only
        # makes sure the screen never shows a spinner that simply stopped.
        if not self._finished:
            if exc_type is not None:
                # G3 (graceful-failure audit): "that didn't go to plan" used
                # to be the whole line — the exception text itself was
                # thrown away right here, so whatever broke a boot stage was
                # never on the one line the screen actually showed. Same
                # `type(exc).__name__: exc` shape `ears.py:644`'s pattern
                # already uses for a user-facing failure line.
                self.fail(f"that didn't go to plan — "
                          f"{type(exc).__name__}: {exc}")
            else:
                self.done()
        return False

    @property
    def animated(self) -> bool:
        """Whether this stage repaints a live line (a tty, before the prompt
        owns the screen) rather than printing two plain lines."""
        return self._animate

    def note(self, text: str) -> None:
        """Update the running line's suffix — 'retrying', and the like."""
        self._note = text

    def _suffix(self) -> str:
        if self._note:
            return f" — {self._note}"
        if time.monotonic() - self._t0 > self._SLOW_AFTER:
            return " — taking a little longer than usual"
        return ""

    def _spin(self) -> None:
        spinner = self._iface._SPINNER
        i = 0
        while not self._stop.wait(0.1):
            i = (i + 1) % len(spinner)
            self._paint([
                ("class:live", f"  {spinner[i]} "),
                ("class:system", f"{self.label}{self._suffix()}"),
            ])

    def _paint(self, frags: list[tuple[str, str]]) -> None:
        text = "".join(t for _, t in frags)
        pad = " " * max(0, self._width - len(text))
        self._width = max(self._width, len(text))
        with self._iface._stage_lock:
            if self._stop.is_set():
                return               # the verdict already owns the line
            print_formatted_text(
                FormattedText(list(frags) + [("", pad)]),
                style=self._iface._style,
                color_depth=self._iface._depth,
                end="",
            )
            sys.stdout.write("\r")
            sys.stdout.flush()

    def clear_line(self) -> None:
        """Blank the spinner's row so another thread's print lands whole."""
        if not self._animate or self._finished:
            return
        with self._iface._stage_lock:
            sys.stdout.write("\r" + " " * self._width + "\r")
            sys.stdout.flush()

    def _verdict(self, frags: list[tuple[str, str]]) -> None:
        self._finished = True
        self._stop.set()
        if self._animate:
            with self._iface._stage_lock:
                sys.stdout.write("\r" + " " * self._width + "\r")
                sys.stdout.flush()
            self._thread.join(timeout=0.5)
        if self._iface._active_stage is self:
            self._iface._active_stage = None
        self._iface._fragments(frags)

    def done(self, suffix: str = "") -> None:
        """✔ — and the elapsed time, but only once it was long enough to
        be the interesting fact about the stage."""
        if self._finished:
            return
        elapsed = time.monotonic() - self._t0
        frags = [("class:state.listening", "  ✔ "),
                 ("class:system", self.label)]
        if suffix:
            frags.append(("class:system", f" — {suffix}"))
        if elapsed >= self._TIME_FROM:
            frags.append(("class:system", f"  {elapsed:.0f}s"))
        self._verdict(frags)

    def fail(self, text: str = "") -> None:
        """✗, gracefully — the coloured glyph carries the verdict, the words
        say what happens next, and the stack trace stays at DEBUG where the
        caller left it."""
        if self._finished:
            return
        frags = [("class:error", "  ✗ "), ("class:system", self.label)]
        if text:
            frags.append(("class:system", f" — {text}"))
        self._verdict(frags)


class Interface:
    """A prompt that stays put while other threads print above it.

    Deliberately knows nothing about audio, turns, or the model. It reports what
    the person did — typed a line, hit a key, ran a command — and the session
    decides what any of that means. The one exception is the mode, which it owns
    outright because the mode *is* a fact about the interface.
    """

    def __init__(
        self,
        *,
        on_line: Callable[[str], None],
        on_interrupt: Callable[[], None] | None = None,
        on_mode: Callable[[str], None] | None = None,
        mode: str = VOICE,
        level: str | int = NORMAL,
        input=None,
        output=None,
    ) -> None:
        self.on_line = on_line
        self.on_interrupt = on_interrupt or (lambda: None)
        # A REQUEST, not a notification (modeone). The interface
        # asks for a mode; the session answers by turning the speaker on or
        # off; `mode` below reads that answer back. It used to be the other
        # way round — the interface owned a `mode` string and told the
        # session about it — which is how a session could be in text mode
        # with the speaker plainly unmuted, and no button able to fix it.
        self.on_mode = on_mode or (lambda mode: None)
        # THE mode, read and never stored. If the speaker is on it is voice
        # mode; if the speaker is off it is text mode; that is the whole
        # distinction, and the microphone has no part in it. The session
        # replaces this with a read of `Mouth.muted`; the default closure is
        # for an interface built without one (the docs test, a bare render).
        self.speaker_muted: Callable[[], bool] = lambda: mode == TEXT
        # Which door the most recent `set_mode` call named itself, read by
        # the session's `_adopt_mode` in the same call — never persisted
        # here, never raced, since `on_mode` fires synchronously below.
        self.mode_door: str | None = None
        self.level = _LEVEL_NAMES.get(level, level) if isinstance(level, str) else level
        # Injected only by the test harness. A terminal interface that can only
        # be exercised by a human at a terminal is one that stops being
        # exercised, and this one has to survive six threads printing into it.
        self._input, self._output = input, output

        self._style = _style()
        self._depth = _color_depth()
        self._stop = threading.Event()
        self._session: PromptSession | None = None
        # The transcript tap: every printed line, cursor-readable, tagged with
        # its style class — what split mode's conversation pane seeds from and
        # then tails, so the conversation survives the transition (screen spec
        # §4.1) WITH its colour, not just its text. Always on: it is one
        # append per line into a bounded buffer. Each line is encoded as
        # `kind\x1ftext`; `decode_tap_line` (below) is the one place that
        # knows the format, so split mode never has to guess it.
        from .screen import LineBuffer
        self.tap = LineBuffer(2000)
        # While the screen manager owns the terminal (split mode), printing
        # would type straight through the Textual frame — so the print sites
        # gate on this, lines keep landing in `lines` and `tap` (the split
        # conversation pane shows them live), and `_missed` replays them
        # into scrollback when flowing mode resumes, so the terminal
        # transcript stays whole.
        self._suspended = False
        self._missed: list[tuple[str, str]] = []
        # Set by `request_split`; the prompt loop picks it up between
        # stints and runs it on THIS thread — the only thread allowed to
        # own the terminal.
        self._split_runner = None
        # The single command registry (proposal §3). Mode and quitting are
        # ours and registered here; anything that changes the model or the
        # voice belongs to whoever owns those, so the session registers a
        # handler rather than us reaching for it. Values are `Command`
        # records (callable, so old-style direct calls still work); the `/`
        # completion menu and `/help` both render from this one dict.
        self.commands: dict[str, Command] = {}
        # alias → canonical name. Aliases dispatch but never appear in the
        # menu or /help — one visible name per command, or the list doubles.
        self._aliases: dict[str, str] = {}
        self._register_builtins()
        # Function keys the session claims. Same actions as the slash commands,
        # because you asked for both: a shortcut for the hand that is already on
        # the keyboard, and a name for the one you have to discover.
        self.key_actions: dict[str, Callable[[], None]] = {}
        # Supplies what the status line shows. A callable rather than fields the
        # session pushes, so the line can never be stale — it reads the truth at
        # the moment it paints.
        self.status: Callable[[], dict] | None = None
        # Stamped onto every machine-channel ledger row (A5). Set by the
        # session once its own id exists — construction order has this class
        # built first, so it starts empty rather than deferring `__init__`.
        self.session_id = ""
        self._tick = 0
        # Every line that has gone to the screen. The terminal owns scrollback,
        # so nothing reads this back today; it is kept because it is the cheap
        # half of a transcript and bounded — this runs for hours.
        self.lines: list[tuple[str, str]] = []
        # How many lines have EVER been recorded. `lines` is trimmed at 2000,
        # so an index into it slides under a long-running session; this
        # doesn't. `commands.run` windows on it to hand a command's own output
        # back to a caller with no screen — the browser's command bar and
        # `taskctl command` (see vori/commands.py).
        self.emitted = 0
        # state/11: the conversation writer's ear. Fired ("line", {...}) per
        # recorded CONVERSATION-channel line and ("pending", {...}) when the
        # spoken forecast changes; set by the session flag-on, enqueue-only
        # on the far side, never allowed to cost a print.
        self.on_conversation = None
        # D3 (machine-channel.md §4.2): the machine channel's own ear. Fired
        # ("line", {...}) per recorded MACHINE-channel line only — the split
        # `channel_of` decides in `_record` below, so a work burst never
        # reaches `on_conversation` and, from there, the transcript.
        self.on_machine = None
        # A3 (machine-channel.md §4.2): `_record`'s own two channels, kept
        # here rather than only inside a pen so the split is observable
        # (and testable) without a running session. Every recorded line
        # lands in exactly one, by `channel_of(kind)` — conversation kinds
        # in `self.conversation.lines` (bounded 200, same as the wire pen),
        # machine kinds in `self.machine.lines` (bounded 300, wider because
        # a work burst is denser than dialogue). D3 wires `on_machine` onto
        # this so a live session's `machine_channel` pen mirrors it.
        self.conversation = ConversationSlice()
        self.machine = MachineChannelSlice()
        # Sentences queued to be spoken but not yet audible. The reply arrives
        # from the model far faster than it can be said, so without this the
        # whole answer lands on screen while the voice is still on its first
        # sentence. Dim here, normal once said
        self.pending: list[str] = []
        # Sentences committed to the transcript that the mouth has NOT said —
        # `show_unspoken`'s ledger, read by `mark_spoken` so a reply printed
        # because playback looked dead cannot print a second time if playback
        # comes back and says it after all. (text, when), bounded both ways:
        # an entry nobody ever claims has to expire, or "Done." shown once
        # during a dead speaker would swallow the next real "Done." an hour
        # later and lose the line outright. Erring toward a duplicate is the
        # right direction here — a line printed twice is untidy, a line
        # silently dropped is the failure this whole path exists to end.
        self._shown_unspoken: deque[tuple[str, float]] = deque(maxlen=64)
        # The one sentence being spoken right now, and the word clock to light
        # it by: (text, [(seconds, characters-said-by-then), …]) — see
        # `mark_spoken`. It sits in the live region until the mouth is done
        # with it, then commits to scrollback lit as far as it actually got.
        self._speaking_line: tuple[str, list[tuple[float, int]]] | None = None
        # False while the live line is a recorded sentence: it is shown and
        # never committed to the transcript (mark_spoken's `commit`).
        self._speaking_commit = True
        # The live line's cue marks — (seconds, anchor id), where the page
        # moves (htmlpad §4.4) — and a serial that counts every sentence put
        # on the live line, so a client can tell a new sentence from the
        # same one re-published. Both ride `speaking` on the wire.
        self._speaking_marks: list[tuple[float, str]] = []
        self._speaking_n = 0
        # How far the highlight has reached, latched forward. Also the freeze:
        # when the position stops arriving this is simply where it stops.
        self._spoken_chars = 0
        # Whether the last line on screen was a turn rule, so two never stack.
        self._just_ruled = False
        # The pairing QR's per-URL render cache — (url, half-block grid) or
        # None. See `_pairing_fragments`: one matrix compute per `/remote`,
        # not one per repaint. Holds a token-bearing URL, so it lives only
        # here in memory and is dropped the moment the display state clears.
        self._pairing_qr: tuple[str, str] | None = None
        # Repaint counter for the inline face's blink — see `_face_fragments`.
        # Advanced once per repaint; the app's refresh cycle is the clock, so
        # there is no timer thread of its own to own or leak. Replaces the
        # dot's old pulse-while-a-partial-streams behaviour entirely: the
        # face now carries that "something is live" signal on its own terms.
        self._face_tick = 0
        # The last telemetry reading and when it was taken. The bar repaints
        # ~10× a second; the numbers are only worth reading every couple of
        # seconds, so they are cached here between refreshes.
        self._metrics_text = ""
        self._metrics_at = float("-inf")
        # Whether vori's current turn has already printed its header — see
        # `_open_turn`. Cleared the moment you speak again, so the next
        # thing vori says opens a fresh one (§13).
        self._turn_open = False
        # One tool-call bundle, held back exactly one step so the choice
        # between ├─ (a sibling follows) and └─ (this closes the run) can be
        # made honestly instead of guessed — see `_flush_branch`. `None`
        # means nothing is waiting.
        self._pending_branch: list[tuple[str, str]] | None = None
        # The pre-flight stage currently animating, if any (§14) — so every
        # printing path can clear its line before writing, and the lock the
        # spinner and those paths share for the raw \r writes.
        self._active_stage: "Stage | None" = None
        self._stage_lock = threading.Lock()

    # -- output -------------------------------------------------------------

    def event(self, kind: str, text: str, level: int = NORMAL,
              status: str | None = None, at: float | None = None) -> None:
        """Print one line, in the style its kind implies.

        Every existing `print()` still works — `patch_stdout` keeps it above the
        prompt — but new output comes through here so that styling and levels
        have exactly one home. See the module docstring.

        `status` rides along only for a `held` row (machine-channel.md
        §6.3/§6.7) — `recovered`, `left`, or `stopped` — the same
        severity-as-field pattern `error`-severity `notice` rows use rather
        than a new kind per case. None for every other kind.

        `at` (resume design §4.1) rides only on `KIND_RESUMED`/`KIND_DIVIDER`
        — the wall-clock moment a boot-time mark actually happened, not now.
        The wire entry carries `text` exactly as given (§4.1's table), but
        the terminal's own printed line is free to say more — `_terminal_text`
        is where that split happens.
        """
        if level > self.level:
            return
        self._record(kind, text, status=status, at=at)
        if self._suspended:
            return          # split mode owns the terminal; the tap carries it
        printed = self._terminal_text(kind, text, at)
        print_formatted_text(
            FormattedText([(f"class:{kind}", printed)]),
            style=self._style,
            color_depth=self._depth,
        )

    def _terminal_text(self, kind: str, text: str, at: float | None) -> str:
        """The printed form of a line, where it differs from the wire's.

        Every other kind returns `text` unchanged — this only exists because
        the resume marks (§4.1) have a wire contract (`text` is exactly
        "Picked up where we left off." / "New conversation") that a person
        reading the terminal would find bare. The browser's `MarkRow` draws
        its own decoration from the kind and `at`; this is that same idea,
        done inline since the terminal has no separate renderer to hand it to.
        """
        if kind == KIND_RESUMED:
            return f"   ↺ {text}"
        if kind == KIND_UNANSWERED:
            return f"   {text}"
        if kind == KIND_DIVIDER:
            return self._divider_line(text, at)
        return text

    def _divider_line(self, text: str, at: float | None) -> str:
        """`── New conversation — Mon 28 Sep, 09:40 ──…` at the rule width.

        The day/time is spelled out in full rather than "today"/"yesterday"
        (§4.1: the terminal, like the browser, is a screen that stays open —
        a relative word written now goes stale while it's still on screen).
        """
        label = f" {text} — {format_divider_time(at)} " if at else f" {text} "
        width = self._columns()
        if len(label) >= width:
            return label.strip()
        left = (width - len(label)) // 2
        return "─" * left + label + "─" * (width - len(label) - left)

    def diagnostic(self, kind: str, text: str, level: int = NORMAL) -> None:
        """Print one measurement — but only if measurements are wanted.

        Clip lengths, transcription times, the per-turn stopwatch. They were
        unconditional, so a conversation read as dialogue, stopwatch,
        dialogue, stopwatch. `CFG.DIAGNOSTICS` (default off) is the switch,
        and it is deliberately not a verbosity level: see the config entry
        for why depth and instrumentation are two axes rather than one.

        Suppressed here means not recorded either — `lines` and `tap` are
        screen surfaces (split mode's conversation pane tails the tap), so
        recording a line nobody may see would leak it straight back onto the
        other renderer. The numbers survive in the transcript, which every
        one of these call sites writes to itself.
        """
        if not CFG.DIAGNOSTICS:
            return
        self.event(kind, text, level)

    # A very long VORI_USER truncates rather than blowing out the label
    # column; a short one still gets the old fixed column's breathing room.
    _LABEL_MIN = 7
    _LABEL_MAX = 14

    # The bar both turn headers open with — yours in your hue, vori's in its
    # own (§13). Named because the turn rule is measured off it.
    _GUTTER = "▌ "

    def _display_name(self, who: str) -> str:
        """The printed label for a speaker — lowercase, added
        (§13) alongside the turn-header work. `who` stays the internal role
        key ("you"/"claude") the style lookup and every existing caller
        already use; only the printed word changes, so nothing calling
        `speaker()` had to change.

        Reuses `_greeting_name()` rather than a second name-resolution
        path, so the startup panel's "Welcome back Robin!" and this can't
        drift into disagreeing about who you are — it only lowercases the
        result. Capitalised suits a greeting read once at startup; a label
        that repeats on every line of a session reads calmer without it,
        next to `vori` which was never going to capitalise itself.
        """
        if who != "you":
            return PRODUCT
        return (_greeting_name() or "you").lower()[: self._LABEL_MAX]

    def speaker(self, who: str, text: str, typed: bool = False) -> None:
        """Your turn, with the gutter and rule that mark it off from vori's.

        Your turns are ruled off above and below. The gutter and the warm/cool
        split already say *who* is talking, but neither says where one exchange
        stops and the next begins — and in a long reply, with tool lines and
        file activity interleaved, that is the thing you actually lose.

        vori's own turns no longer come through here (§13) — a header printed
        once, on first content, plus indented lines from `_emit_claude` and
        `_flush_branch`, replaced repeating a label on every sentence. This
        method still accepts `who="claude"` and would print a single
        old-style line for it (nothing production calls it that way any
        more), which is also why speaking still flushes and closes whatever
        vori was doing first: your turn is the one unambiguous signal that
        the previous one has ended, whichever path produced it.
        """
        cls = "you" if who == "you" else "claude"
        if cls == "you":
            if self._speaking_line is not None:
                self.finish_spoken()
            if self._pending_branch is not None:
                self._flush_branch(closing=True)
            self._turn_open = False
            self._rule(who)
        label = self._display_name(who)
        # +1 guarantees a gap before the text even when the label is
        # truncated right up to `_LABEL_MAX` — without it, a name at the cap
        # and the message it labels would run together with no space at all.
        width = max(len(label) + 1, self._LABEL_MIN)
        # `typed`: the user's turn was typed or pasted, not transcribed, so the
        # browser renders it as markdown (the same wire rider a text-mode
        # vori reply carries). A spoken turn never sets it.
        self._record(cls, f"{self._GUTTER}{label:<{width}}{text}",
                     markdown=typed and cls == "you")
        if self._suspended:
            return
        gutter_width = len(self._GUTTER) + width
        lines = self._hanging_wrap(text, gutter_width)
        frags = [
            (f"class:{cls}", self._GUTTER),
            (f"class:{cls} bold", f"{label:<{width}}"),
            ("", lines[0]),
        ]
        for cont in lines[1:]:
            frags.append(("", "\n" + " " * gutter_width + cont))
        print_formatted_text(
            FormattedText(frags),
            style=self._style,
            color_depth=self._depth,
        )
        if cls == "you":
            self._rule(who)

    def _hanging_wrap(self, text: str, gutter_width: int) -> list[str]:
        """`text`, word-wrapped to what's left of the line after the gutter.

        Only `speaker()`'s printed form goes through this — `_record` keeps
        the whole message on one logical line, because the transcript and
        the tap read it back as a single turn, not as however many rows the
        terminal happened to need for it. Existing newlines in the message
        are kept as paragraph breaks rather than flattened, so a pasted
        multi-line message still reads as the lines it was typed with.
        """
        room = max(20, self._columns() - gutter_width)
        out: list[str] = []
        for para in text.split("\n"):
            out.extend(textwrap.wrap(para, room, break_long_words=False,
                                     break_on_hyphens=False) or [""])
        return out or [""]

    # -- vori's own turn: header once, then indented lines (§13) ------------

    def _open_turn(self) -> None:
        """Print the header — the live face plus `vori` — once, the first
        time this turn actually has something to show.

        Deliberately lazy rather than fired when the turn starts: printing
        it at turn-open would leave an orphan header over a turn that gets
        interrupted before saying anything, is pure tool calls with no
        spoken summary, or fails synthesis outright. Waiting for the first
        real line guarantees a header never appears without content under
        it. The face is a snapshot, not further animated once printed — it
        reads `self.status()` fresh, the same as the live indicator, so a
        turn that opens while thinking and starts speaking mid-way still
        shows the state it was actually in at that first moment.

        Opens with the same `▌ ` gutter bar your turns get (in vori's cool
        hue rather than your warm one), so the two headers read as a matched
        pair — same shape, colour still saying who.
        """
        if self._turn_open:
            return
        cls, face = self._face_fragments()[0]
        self._fragments([("class:claude", "▌ "), (cls, face),
                         ("class:claude bold", PRODUCT)], kind=KIND_HEADER)
        self._turn_open = True

    def _begin_claude(self) -> None:
        """A sentence of vori's has started being said.

        It always closes whatever run of tool calls preceded it — a sentence
        is never itself part of one — so any held branch is flushed first, as
        the run's elbow, and then the header opens the turn if this is its
        first content.

        Split out from the printing (§16) because with the karaoke highlight
        a sentence *starts* several seconds before it commits to scrollback,
        and both of these belong to the start. Doing them at commit time
        instead would put the header under the line it labels, and would let
        a tool call that arrived halfway through a sentence print above the
        sentence it interrupted.
        """
        if self._pending_branch is not None:
            self._flush_branch(closing=True)
        self._open_turn()

    def _emit_claude(self, text: str, spoken: int | None = None,
                      markdown: bool = False) -> None:
        """One sentence of vori's turn, opened and printed in one go — the
        path for a line with no word clock behind it, which is said and
        finished in the same instant as far as the screen is concerned."""
        self._begin_claude()
        self._print_claude(text, spoken, markdown=markdown)

    def _print_claude(self, text: str, spoken: int | None = None,
                       markdown: bool = False) -> None:
        """The line itself, into scrollback.

        `spoken` is how many characters were actually said before you cut in
        (§16). The tail past it commits `pending`-unlit rather than lit: the
        line is a permanent record of a sentence you only heard half of, and
        printing it whole would claim you heard all of it. This is §3's
        `on_item_end(item_id, spoken_fraction)`, which was listed as a known
        gap for exactly this reason. `None` means it was said in full.

        `markdown` rides straight through to the wire entry (`_record`):
        set by a caller that knows this line was READ rather than heard, so
        the browser renders it as markdown instead of the sentence-joined
        spoken paragraph.
        """
        self._record("claude", f"  {text}", markdown=markdown)
        if self._suspended:
            return
        cut = len(text) if spoken is None else max(0, min(spoken, len(text)))
        print_formatted_text(
            FormattedText([("class:claude", f"  {text[:cut]}"),
                           ("class:pending", text[cut:])]),
            style=self._style,
            color_depth=self._depth,
        )

    # Unicode tee/elbow, and the ASCII pair `_plain_only` falls back to —
    # consistent with every other glyph choice in this module degrading the
    # same way. `├─`/`└─` read as one group precisely because they share a
    # vertical stroke; `│` continues that stroke under a mid-run head so a
    # multi-line tool result (a note, a diff hunk) still reads as part of
    # the same branch rather than a sibling of it.
    _BRANCH_MID, _BRANCH_END = "├─ ", "└─ "
    _BRANCH_MID_ASCII, _BRANCH_END_ASCII = "|- ", "`- "
    _BRANCH_CONT, _BRANCH_CONT_ASCII = "│  ", "|  "
    _BRANCH_BLANK = "   "

    def _add_branch(self, bundle: list[tuple[str, str]]) -> None:
        """A new tool call arrived. Whatever was already waiting just
        learned it has a sibling, so it gets flushed as ├─; this one takes
        its place, waiting to learn its own fate — closed by the next tool
        call, a spoken sentence, you speaking again, or an interruption.
        """
        if self._pending_branch is not None:
            self._flush_branch(closing=False)
        self._pending_branch = bundle

    def _flush_branch(self, *, closing: bool) -> None:
        """Print the held tool-call bundle, now that its shape is known.

        Held rather than printed on arrival because the ├─/└─ choice can't
        be made until the NEXT thing happens, and nothing already on screen
        is ever repainted to fix a guess — the same rule §3 already keeps
        for the pending region.
        """
        bundle, self._pending_branch = self._pending_branch, None
        if not bundle:
            return
        self._open_turn()
        ascii_only = _plain_only()
        lead = ((self._BRANCH_END_ASCII if ascii_only else self._BRANCH_END)
                if closing else
                (self._BRANCH_MID_ASCII if ascii_only else self._BRANCH_MID))
        cont = (self._BRANCH_BLANK if closing
                else (self._BRANCH_CONT_ASCII if ascii_only else self._BRANCH_CONT))
        for n, (cls, text) in enumerate(bundle):
            prefix = f"  {lead}" if n == 0 else f"  {cont}"
            self.event(cls, f"{prefix}{text}", QUIET)

    def _rule_width(self, who: str = "you") -> int:
        """How wide a turn rule is: the width of the name it sits on.

        It used to be a flat 60, which is a measure of nothing. On a wide
        window it ran a third of the way off the screen edge; on a narrow one
        it collapsed onto the text it exists to separate. A boundary that
        belongs to a turn should be the size of the thing that opens the turn,
        so this measures the label as `speaker` actually renders it — the
        gutter bar, the printed name (from `_display_name`, so a rename moves
        the rule with it), and the single space that always follows it. The
        padding out to `_LABEL_MIN` past that is the *column's*, not the
        name's, so the rule stops before it.

        Still clamped to the terminal: a name longer than the window is the
        one case a derived width can't rule out on its own.
        """
        return min(len(self._GUTTER) + len(self._display_name(who)) + 1,
                   self._columns())

    def _rule(self, who: str = "you") -> None:
        """A turn boundary.

        Suppressed when the last thing printed was already one, so speaking
        twice before it answers gives you one line between the two, not two
        stacked on each other.

        It is `system`-dim on purpose. §5 spends colour only where it carries
        meaning, and a divider carries structure, not meaning — if it competes
        with the text it is separating, it has made the screen harder to read
        rather than easier.
        """
        if self._just_ruled:
            return
        self._fragments([("class:system", "─" * self._rule_width(who))], kind=KIND_RULE)
        self._just_ruled = True

    def _columns(self) -> int:
        """How wide the terminal is, live.

        Asks the running prompt first — it tracks resizes — and falls back to
        the terminal itself for everything that prints before the session is up,
        which is the whole startup panel.
        """
        if self._session is not None:
            try:
                return self._session.app.output.get_size().columns
            except Exception:
                pass
        try:
            return shutil.get_terminal_size((80, 24)).columns
        except Exception:
            return 80

    def stage(self, label: str) -> Stage:
        """Open one pre-flight stage (§14). Animates only where animation is
        honest: before the prompt session owns the screen, on a real tty, on
        a terminal trusted with the glyphs, and never under the test
        harness's injected output — everywhere else it degrades to two plain
        lines, the same rule every other moving part here follows.
        """
        animate = (
            self._session is None
            and self._output is None
            and not _plain_only()
            and sys.stdout.isatty()
        )
        st = Stage(self, label, animate)
        if animate:
            self._active_stage = st
        return st

    def _record(self, kind: str, text: str,
                component: dict | None = None,
                status: str | None = None,
                markdown: bool = False,
                at: float | None = None) -> None:
        """Keep every line, bounded.

        `component` rides along only for a registry component's rendered
        line (from `show_ansi`) — the raw {type, boxes, ...} object a remote
        renderer (the web client) needs to draw its own presentation instead
        of reflowing the terminal's plain-text degradation target (doctrine:
        one structure, several presentations). Every other call site leaves
        it None and the payload is unchanged.

        `status` is the same kind of rider, for a `held` row's `recovered`/
        `left`/`stopped` field (machine-channel.md §6.3/§6.7).

        `markdown` is set by a `claude` line's writer when the turn was
        rendered for READING rather than speaking (text mode, or the
        dead-speaker fallback) — the browser reads it as "render this as
        markdown", never as a spoken sentence-joined paragraph. False for
        every other kind and left off the wire entry, so an old client (or
        a genuinely spoken line) sees exactly what it always has.

        `at` (resume design §4.1) is the real wall-clock moment a boot-time
        mark happened — a `resumed` or `divider` row seeded from history,
        not something that just occurred. Today `MarkRow` stamps client
        receive time because the wire has never carried one; this is that
        field. `None` for every other kind, and left off the wire entry, so
        an old client (or any line that IS happening now) is unaffected.
        """
        # A print landing mid-stage would type through the spinner's row.
        # Hooked here because every printing path records first (§14).
        st = self._active_stage
        if st is not None:
            st.clear_line()
        # Anything that reaches the screen means the next rule is no longer a
        # repeat. Hooked here because every printing path comes through it.
        self._just_ruled = False
        for part in text.split("\n"):
            self.lines.append((kind, part))
            self.emitted += 1
            self.tap.append(f"{kind}{_TAP_SEP}{part}")
        if len(self.lines) > 2000:
            del self.lines[: len(self.lines) - 2000]
        entry = {"kind": kind, "text": text}
        if component is not None:
            entry["component"] = component
        if status is not None:
            entry["status"] = status
        if markdown:
            entry["markdown"] = True
        if at is not None:
            entry["at"] = at
        # A3: the one router (machine-channel.md §4.2). `channel_of` is total
        # (§ above), so this always lands the entry in exactly one slice —
        # conversation kinds (plus the legacy empty kind riding a component)
        # unchanged from before this split existed, everything else, machine.
        # D3: the same answer also picks which wire ear hears about it — a
        # machine-kind line must never reach `on_conversation`, or it lands
        # in the browser's transcript slice one hop after this split was
        # built to keep it out.
        is_conversation = channel_of(kind) == CONVERSATION
        if is_conversation:
            slice_lines, bound = self.conversation.lines, CONVERSATION_LINE_BOUND
        else:
            slice_lines, bound = self.machine.lines, MACHINE_CHANNEL_LINE_BOUND
            # A5: the durable ledger, a second consumer of this same event —
            # not downstream of `slice_lines` above, so trimming the 300-line
            # slice never touches what's on disk. Same incognito gate as
            # every other record (ruling R8).
            if not CFG.INCOGNITO:
                # `status` goes to disk too (B5): the resume report is
                # composed from the LEDGER, not from the 300-line slice, so
                # a status that lived only in memory would be gone by the
                # time the thing that needs it reads it.
                machine_log.record(kind, text, session=self.session_id,
                                   status=status or "")
        slice_lines.append(entry)
        if len(slice_lines) > bound:
            del slice_lines[: len(slice_lines) - bound]
        cb = self.on_conversation if is_conversation else self.on_machine
        if cb is not None:
            try:
                cb("line", dict(entry))
            except Exception:
                pass
        if self._suspended:
            self._missed.append((kind, text))

    def _status_now(self) -> dict:
        """One coherent status snapshot per repaint (state/17).

        Six fragments used to call `self.status()` independently in the same
        frame, each seeing a different instant — the face could disagree
        with the toolbar about whether vori was speaking. Keyed on
        prompt_toolkit's render counter: every consumer within one paint
        reads the same snapshot; the next paint reads fresh. With no app
        running (tests, plain prints) there is no frame to be coherent
        within, so every call is fresh — exactly the old behaviour.
        """
        try:
            from prompt_toolkit.application.current import get_app_or_none
            app = get_app_or_none()
            frame = app.render_counter if app is not None else None
        except Exception:
            frame = None
        if frame is None or frame != getattr(self, "_status_memo_frame", -1):
            try:
                self._status_memo = (self.status() or {}) if self.status else {}
            except Exception:
                self._status_memo = {}
            self._status_memo_frame = frame if frame is not None else -1
        return self._status_memo

    def _conv_changed(self) -> None:
        cb = self.on_conversation
        if cb is not None:
            try:
                held = self._speaking_line
                # `cues` rides along so a remote renderer (the web client) can
                # run the same word-clock crawl this module drives from
                # `_boundary` — real per-word timings, not a guessed rate.
                # Never sent bare: state/schema.py's `speaking` field is a
                # loose dict, and this is additive to its existing shape.
                # `marks` and `n` (htmlpad §4.4): the live line's cue marks
                # and its sentence serial. Marks only while a line is held.
                cb("pending", {"pending": list(self.pending),
                               "speaking": held[0] if held else "",
                               "cues": held[1] if held else [],
                               "marks": list(self._speaking_marks) if held else [],
                               "n": self._speaking_n})
            except Exception:
                pass

    def queue_pending(self, text: str) -> None:
        self.pending.append(text)
        self._conv_changed()

    def mark_spoken(self, text: str, cues: "list[tuple[float, int]] | None" = None,
                     markdown: bool = False, commit: bool = True,
                     marks: "list[tuple[float, str]] | None" = None) -> None:
        """This sentence just became audible: move it out of the forecast.

        `markdown` only ever applies to the no-`cues` branch below — text
        mode's own call site (`_display_reply_sentences`), which never has a
        word clock to hand. A sentence carrying real `cues` is, by
        definition, being spoken, so it is never a markdown line.

        Matched by value rather than position because the mouth may drop items
        (an interruption, a failed synthesis) without ever speaking them.

        With `cues` — (seconds, characters-said-by-then), straight from
        Kokoro's own duration predictor — the line does not go to scrollback
        yet. It becomes the *live* line above the rule and lights up word by
        word against playback (§16), committing when the mouth says it is
        done. Without them (a phrase played from the disk cache, which is
        bare audio and has no token clock) it commits immediately and whole,
        exactly as it always did: whole-line highlighting is the honest
        fallback when there is no word clock to advance against.

        A sentence already committed by `show_unspoken` is swallowed here
        rather than printed: the speaker looked dead, the reply was shown
        instead, and the speaker then came back and said it anyway. Degrade,
        never duplicate — the line is already in scrollback and nothing is
        gained by putting it there twice.

        `commit=False` (a recorded explainer's sentence, htmlpad design
        14.3): the line is the live karaoke line while it is spoken and is
        never written to the transcript when it ends — a six-minute
        recording is about seventy sentences and a replay would add them
        again. It is not a forecast entry either, so `pending` is left
        alone, and it opens no turn.
        """
        if not commit:
            if self._speaking_line is not None:
                self.finish_spoken()
            if cues:
                self._speaking_line = (text, cues)
                self._speaking_commit = False
                self._speaking_marks = list(marks or ())
                self._speaking_n += 1
                self._spoken_chars = 0
                self._conv_changed()
            return
        if self._claim_shown(text):
            if self._speaking_line is not None:
                self.finish_spoken()     # can't hold two; the first one is over
            return
        try:
            self.pending.remove(text)
        except ValueError:
            if self.pending:
                self.pending.pop(0)      # close enough; never leave it stuck
        if self._speaking_line is not None:
            self.finish_spoken()         # can't hold two; the first one is over
        if not cues:
            self._emit_claude(text, markdown=markdown)
            self._conv_changed()
            return
        # Opened now, not at commit: this is the moment the sentence starts
        # being said, so this is where it closes a run of tool calls and where
        # its header belongs — otherwise the header lands under the line, and
        # a tool call arriving mid-sentence prints above it.
        self._begin_claude()
        self._speaking_line = (text, cues)
        self._speaking_commit = True
        self._speaking_marks = list(marks or ())
        self._speaking_n += 1
        self._spoken_chars = 0
        self._conv_changed()

    # How long a shown-but-unsaid sentence stays claimable. Long enough to
    # cover a speaker that comes back and drains a backlog minutes old, short
    # enough that the ledger cannot reach across a session and eat a sentence
    # that only happens to read the same.
    _SHOWN_UNSPOKEN_TTL = 600.0

    def _claim_shown(self, text: str) -> bool:
        """Was this sentence already committed by `show_unspoken`?

        Claimed, not merely matched: the entry is removed, so a sentence said
        twice is swallowed once and printed once.
        """
        now = time.monotonic()
        for i, (shown, at) in enumerate(self._shown_unspoken):
            if shown == text and now - at < self._SHOWN_UNSPOKEN_TTL:
                del self._shown_unspoken[i]
                return True
        return False

    def show_unspoken(self, text: str, markdown: bool = True) -> None:
        """Commit a sentence the mouth is not going to say.

        `markdown` defaults True: every call site here is, by this
        function's own purpose, a sentence being READ rather than heard, so
        the browser renders it as markdown rather than a spoken paragraph.
        The text channel's survival route: in voice mode the
        transcript is written by the play loop, so a wedged speaker takes the
        screen down with it and vori loses the one channel it could have used
        to report the speaker. When the session decides speech is not being
        delivered (`Mouth.is_delivering`), each sentence comes here instead of
        into the forecast and lands whole, now, unhighlighted — the same shape
        text mode has always used.

        Registered on the way past so a later announcement of the same
        sentence is swallowed by `mark_spoken` rather than printed again.
        Unlike `mark_spoken` this never evicts an unmatched `pending` entry:
        the sentence was never queued as a forecast in the first place, so
        there is nothing of its own to take off that list and taking someone
        else's would lose a real line.
        """
        self._shown_unspoken.append((text, time.monotonic()))
        try:
            self.pending.remove(text)
        except ValueError:
            pass
        if self._speaking_line is not None:
            self.finish_spoken()
        self._emit_claude(text, markdown=markdown)
        self._conv_changed()

    def take_pending(self) -> list[str]:
        """Hand the forecast over and empty it, printing nothing.

        For a caller that intends to put those sentences somewhere real —
        `held` rows when pause catches them, the transcript when the speaker
        has stopped delivering. `clear_pending` is the other answer to the
        same situation and the wrong one whenever the text still matters:
        it bins them into a count.
        """
        out = list(self.pending)
        self.pending.clear()             # in place: the list itself is shared
        self._conv_changed()
        return out

    def finish_spoken(self, played: float | None = None) -> None:
        """The mouth is done with that sentence — said in full, or cut.

        `played` is seconds of it that actually reached the device. Converted
        here rather than in the mouth because the seconds→characters map IS
        the cue list, and the cue list lives with the line. `None` freezes at
        whatever the highlight had already reached, which is what a caller
        with no number of its own (shutdown, you speaking over it) can
        honestly claim.

        Idempotent: with nothing held this does nothing, so the two paths that
        can both reach it — the play loop's own end, and a `speaker()` call
        arriving first — cannot print the line twice.
        """
        held, self._speaking_line = self._speaking_line, None
        if held is None:
            return
        self._conv_changed()
        text, cues = held
        spoken = self._boundary(cues, played)
        self._spoken_chars = 0
        if not self._speaking_commit:
            self._speaking_commit = True    # a recorded line leaves no row
            return
        # `_print_claude`, not `_emit_claude`: the turn was opened when this
        # sentence started, and a tool call that arrived while it was being
        # said belongs after it, so it stays held rather than being flushed
        # in front of the line it interrupted.
        self._print_claude(text, spoken if spoken < len(text) else None)

    def _boundary(self, cues: "list[tuple[float, int]]",
                  elapsed: float | None) -> int:
        """How much of the line has been said, in characters.

        Latched forward and never backward. The clock behind `elapsed` is
        wall time since the first block hit the device, which can stall or
        jitter by a block; a highlight that retreated over a word already
        spoken would be a worse lie than one that is a few milliseconds
        early. It is also what makes the freeze free: once the position stops
        arriving, the latch is the last thing said and simply stays there.
        """
        if elapsed is not None:
            for start, upto in cues:
                if start > elapsed:
                    break
                self._spoken_chars = max(self._spoken_chars, upto)
        return self._spoken_chars

    def _speaking_fragments(self) -> list[tuple[str, str]]:
        """The line currently being said, lighting up as it is said (§16).

        Lives above the input rule beside the forecast, and above it: read
        downward the region is now, next, later. It is the same one-way
        journey §3 built — a sentence appears here unlit, and leaves upward
        into scrollback — with the middle of that journey finally visible
        instead of instantaneous. Nothing already in scrollback is repainted;
        this is the live prompt block, which prompt_toolkit redraws on its own
        refresh cycle anyway, so a word turning blue costs one repaint of a
        few rows, not of the screen.

        Position is pulled from the status provider at paint time, like every
        other live element here, so it cannot go stale and there is no timer
        of ours to own.
        """
        if self._speaking_line is None:
            return []
        text, cues = self._speaking_line
        state = {}
        if self.status is not None:
            try:
                state = self._status_now()
            except Exception:
                state = {}
        spoken = self._boundary(cues, state.get("spoken"))
        return [("class:claude", f" ┆ {text[:spoken]}"),
                ("class:pending", f"{text[spoken:]}\n")]

    def flush_pending(self) -> None:
        """Promote anything still queued into the transcript, unspoken.

        A backstop, not a path anyone should hit: if synthesis dropped an item
        the mouth will never announce it, and the alternative to this is a
        reply that is only ever visible in the dim region until the session
        ends. Losing the distinction is better than losing the text.

        Called at shutdown (`session.py`'s `shutdown()`), which makes it the
        one guaranteed place to close out a tool-call branch left waiting on
        its ├─/└─ verdict — a turn that was pure tool calls, with no summary
        sentence ever spoken, would otherwise lose its last call's display
        entirely rather than merely delay it. A half-lit line still held in
        the live region is committed here for the same reason: if the mouth
        died mid-sentence, nothing else is ever going to close it out.
        """
        if self._speaking_line is not None:
            self.finish_spoken()
        while self.pending:
            self._emit_claude(self.pending.pop(0))
        self._conv_changed()
        if self._pending_branch is not None:
            self._flush_branch(closing=True)

    def clear_pending(self, note: bool = True) -> None:
        """Interrupted. The forecast is void.

        Cleared rather than kept: leaving the text on screen implies it might
        still be said. The count is what matters afterwards. Any tool-call
        branch still waiting on its ├─/└─ verdict is flushed as closed here
        too — unlike the spoken forecast, it describes something that
        already happened, so it is shown, not voided; it just definitely
        isn't getting a sibling now.
        """
        # Whatever was mid-sentence is committed FIRST, frozen where the
        # highlight got to. The mouth normally closes it out a few
        # milliseconds earlier (its play loop notices the stop within a
        # block), and this is idempotent — but if the two ever raced, a
        # "cancelled" line printed above the sentence it interrupted would
        # put the record out of order, which is the one thing scrollback
        # cannot be fixed for afterwards.
        if self._speaking_line is not None:
            self.finish_spoken()
        n = len(self.pending)
        self.pending.clear()
        self._conv_changed()
        if self._pending_branch is not None:
            self._flush_branch(closing=True)
        if n and note:
            self.event(KIND_NOTICE, f"   cancelled {n} queued sentence"
                                      f"{'s' if n != 1 else ''}", QUIET)

    # -- file activity ------------------------------------------------------

    _GLYPHS = {"read": "◈", "edit": "✎", "write": "✚"}

    def note_activity(self, result: dict) -> None:
        """A tool result arrived: hand it to vori's turn as a branch.

        This used to be a second column, and the second column was the mistake.
        A pane that is empty for most of a session still costs its width all of
        it, and it splits your attention in exactly the way §7 exists to stop.
        Inline, an edit appears when it happens, in the order it happened, and
        then scrolls away like everything else.

        Building the whole bundle before handing it to `_add_branch` — rather
        than printing the head line immediately, as this used to — is what
        makes the ├─/└─ grouping possible: the head and everything under it
        (a note, the diff hunk) move together, indented as one unit once
        `_flush_branch` learns whether a sibling follows.

        The defence against a large edit burying the conversation is a line
        budget, not a separate region — `CFG.DIFF_LINES`.
        """
        entry = activity.summarise(result)
        if entry is None:
            return                       # not about a file; stay quiet about it

        bundle: list[tuple[str, str]] = []
        head = f"{self._GLYPHS.get(entry.tool, '⟩')} {entry.short}"
        if entry.counts:
            head += f"  {entry.counts}"
        bundle.append(("tool", head))
        if entry.note:
            bundle.append(("interrupted", entry.note))

        rows = entry.diff()
        budget = max(1, CFG.DIFF_LINES)
        for cls, line in rows[:budget]:
            bundle.append((cls, line))
        if len(rows) > budget:
            bundle.append(("system", f"…{len(rows) - budget} more lines"))

        self._add_branch(bundle)

    # -- mode ---------------------------------------------------------------

    @property
    def mode(self) -> str:
        """Derived, always. Speaker on → voice; speaker off → text.

        There is deliberately no setter. A mode that could be assigned is a
        second copy of the speaker's state, and two copies is how a session
        ends up reading "text mode" next to an unmuted speaker button with
        neither one able to correct the other.
        """
        return TEXT if self.speaker_muted() else VOICE

    def set_mode(self, mode: str, *, announce: bool = True,
                 door: str | None = None) -> None:
        """Ask for a mode — which is asking for the speaker.

        `/voice`, `/text`, ctrl-T and the mute key all come through here,
        and none of them is a route of its own: each one turns the speaker
        on or off and lets `mode` follow. The announcement is made only if
        the mode actually moved, which after `on_mode` is a question about
        the speaker, not about what was asked for.
        """
        if mode == self.mode:
            return
        self.mode_door = door
        self.on_mode(mode)
        if announce and self.mode == mode:
            # KIND_MARK, which is this line's own kind (§4: "pause/resume,
            # mode switch, barge-in") — it said `system` until modefix2,
            # which is the retired name that falls through to the default
            # colour. The typed door is the commonest mode switch there is,
            # so this is the one that was most often wearing it.
            self.event(
                KIND_MARK,
                f'   ⌨ text mode — /voice, the mute key, or "hey {_brand.NAME}" to go back'
                if mode == TEXT
                else "   ◉ voice mode",
            )

    def _prompt_fragments(self) -> FormattedText:
        """The input line, opened by the same rule that brackets your turns.

        Without it the input has no top edge: the face and the caret sit on a
        bare row under whatever scrolled past last, and nothing on the screen
        says *this is where you type*. The rule is the answer already in use one
        row up — your turns are ruled off above and below (§2's turn boundaries)
        — so reusing it costs no new vocabulary. The matching rule that closes
        the box from below is drawn by `_close_input` at the top of the status
        bar, because nothing else can render beneath the caret.

        Same glyph, different measure. A turn rule is the width of the name it
        sits on; these two are the edges of a box, and a box edge is the width
        of the box. They used to disagree by accident — the top edge was
        capped at 60 while the bottom one already spanned the terminal, so the
        input read as a lopsided tray. Both span it now.
        """
        return FormattedText([
            *self._pairing_fragments(),
            *self._speaking_fragments(),
            *self._pending_fragments(),
            ("class:system", "─" * self._columns() + "\n"),
            *self._face_fragments(),
            ("class:you", "▸ "),
        ])

    # -- the remote pairing block (remote/8) ---------------------------------

    def _pairing_fragments(self) -> list[tuple[str, str]]:
        """The QR, the passcode, one dim instruction line — live region only.

        The live prompt region is the one surface that can honour both
        locked rules at once: the spec's "vanishes when the phone connects,
        or after a couple of minutes unclaimed" and this document's
        no-repaint rule (scrollback is never rewritten). The prompt block
        redraws every repaint, so removal is free — and, ruling 3, nothing
        painted here is ever recorded: this method must never call
        `_record`, `event`, or touch `lines`/`tap`, because the URL it
        paints carries the single-use pairing token. Pulled from the status
        provider at paint time (same pattern as the partial and the face)
        so it cannot go stale.

        The QR grid itself is cached per URL: the matrix is a real
        computation and this paints ~10× a second, but a session's URL is
        constant for its whole WAITING life, so one compute per `/remote`.
        """
        state = {}
        if self.status is not None:
            try:
                state = self._status_now()
            except Exception:
                state = {}
        pairing = state.get("pairing")
        if not pairing:
            self._pairing_qr = None
            return []
        url = str(pairing.get("url", ""))
        passcode = str(pairing.get("passcode", ""))
        if self._pairing_qr is None or self._pairing_qr[0] != url:
            if _plain_only():
                block = ""      # a dumb terminal gets the link, not a grid
            else:
                try:
                    from . import components
                    block = components.qr_block(url)
                except Exception:
                    block = ""  # degrade to the URL line, never break the prompt
            self._pairing_qr = (url, block)
        block = self._pairing_qr[1]
        out: list[tuple[str, str]] = []
        # Polarity is the terminal's own (docs/decisions/0024): the grid is
        # painted unstyled so the theme's background does the QR's dark half.
        if block:
            for row in block.split("\n"):
                out.append(("", f" {row}\n"))
        else:
            out.append(("", f" {url}\n"))
        # Spec §4.1 keeps the passcode visually separate from the QR — its
        # own line, adjacent, in the speaker hue so it reads as "for you".
        out.append(("class:you", f" passcode {passcode}\n"))
        out.append(("class:system",
                    " scan with the phone camera — /remote off cancels\n"))
        return out

    # -- the inline face (§11) -----------------------------------------------
    #
    # Replaces the old ◉/⌨ mode dot entirely with the robot's face. Same face,
    # two sizes: strip this indicator down to just
    # its eyes and mouth and it is the middle row of `_mark_rows` in the
    # startup banner. They must never drift apart, which is why both draw
    # from the same `_EYE`/`_MOUTH_RAMP` alphabet rather than each keeping
    # its own copy of the glyphs.

    # Eyes carry the state, at a glance and in peripheral vision, before the
    # colour or a label does. `idle` (text mode, nothing to listen for a turn
    # over) reuses the open, alert eye rather than inventing a fifth shape —
    # what makes it read as "not fully live" is the dim colour and the still
    # mouth below, not a new glyph vocabulary for a state the mark's own
    # table never names.
    # `speaking` was `⌣` first — a bare smile-arc that read as empty sockets
    # next to the filled circles. `◒` keeps the eye in the same circle family
    # as listening/thinking, half-lidded: relaxed, mid-sentence.
    _EYE = {
        "listening": "◉", "thinking": "◕", "speaking": "◒",
        "muted": "✕", "idle": "◉",
    }
    # Both eyes, briefly — proof of life, see below. A soft arc, not a flat
    # dash: the first draft blinked with `─` and it read as the face going
    # dead for a frame rather than blinking, which is the exact opposite of
    # the signal a blink exists to send.
    _BLINK_EYE = "◡"

    # The mouth is the meter. Quiet to loud, four steps so it still reads as
    # a face rather than a VU meter — index 0 is what real silence draws, not
    # a blank, for the same reason the block-meter draft insisted on it: a
    # closed mouth during a silent room is a claim ("nothing to hear right
    # now"); an indicator that had simply stopped updating would look
    # identical and mean something else entirely.
    _MOUTH_RAMP = "‿◡○◯"
    # Calibrated against BARGE_IN_MIN_RMS (0.02 in config.py) — the config's
    # own definition of "close enough to be worth interrupting over" — so a
    # ceiling a few times that leaves headroom for a raised voice without a
    # normal, quiet turn vanishing into the bottom step. sqrt is a cheap
    # stand-in for the log compression a real VU meter would use: it spreads
    # the quiet half of the range out rather than reserving the top step for
    # levels nobody's conversational voice reaches.
    _MOUTH_CEILING = 0.12

    # Which family of activities gets which eye and colour. `hearing` (an
    # utterance actively being captured) reads as `listening` — the mouth
    # opening as you talk already carries that distinction, no second eye
    # shape needed. `tool` reads as `thinking` for the same reason the status
    # bar already treats them alike: a running tool call has no amplitude
    # either.
    _FACE_FAMILY = {
        "listening": "listening", "hearing": "listening", "idle": "idle",
        "thinking": "thinking", "tool": "thinking",
        "speaking": "speaking",
        "muted": "muted",
        "paused": "muted",      # the held face: same eyes as deaf
    }

    # Roughly every three seconds, for one repaint (~100 ms at the 10fps
    # refresh interval — "roughly 150 ms", the same order of magnitude a real
    # blink runs at). A face that blinks is alive; a face that has stopped
    # blinking is the same signal a hung "thinking" spinner used to fail to
    # give — it has told you something is wedged, without needing a second
    # mechanism to say so. Excluded for `muted` and `idle`: both are already
    # meant to read as deliberately inert, and blinking either would make a
    # held, static state look like it was doing something.
    _BLINK_PERIOD = 30
    _BLINK_FRAMES = 1

    def _mouth_glyph(self, level: float) -> str:
        amp = min(1.0, max(0.0, level) / self._MOUTH_CEILING) ** 0.5
        idx = min(len(self._MOUTH_RAMP) - 1, int(amp * len(self._MOUTH_RAMP)))
        return self._MOUTH_RAMP[idx]

    def _face_fragments(self) -> list[tuple[str, str]]:
        """The live indicator, immediately left of the caret.

        Lives in `_prompt_fragments` rather than the status bar, which is why
        it is pinned rather than scrolling away while a reply streams: this
        whole block — the pending forecast, the rule, this, the caret — is
        prompt_toolkit's *current* prompt, redrawn every repaint and only
        ever frozen into scrollback once, at the instant a line is accepted.
        So it stays exactly where the eye already is for as long as it
        matters, for free, without a second rendering path that would have
        to solve the caret-jitter problem §3 already ruled out for the
        pending region.

        Fixed width always — `{eye}{mouth}{eye} ` is four characters no
        matter which family, which eye, which mouth step, or whether this
        repaint happens to land on a blink — so switching between states
        never moves the caret sitting one character to its right. The ⟨⟨ ⟩⟩
        sound brackets an earlier draft wrapped around the face are gone:
        they more than doubled its width and made the prompt read long
        before you had typed a thing. `TERM=dumb`
        (or anything else `_plain_only` already distrusts with block glyphs)
        gets a short bracketed word instead, the same fallback the startup
        panel already uses for the same terminals.
        """
        state = {}
        if self.status is not None:
            try:
                state = self._status_now()
            except Exception:
                state = {}
        activity = state.get("activity", "idle")
        family = self._FACE_FAMILY.get(activity, "idle")

        if _plain_only():
            return [("class:system", f"[{family}] ")]

        self._face_tick += 1
        blinking = (
            family in ("listening", "thinking", "speaking")
            and (self._face_tick % self._BLINK_PERIOD) < self._BLINK_FRAMES
        )
        eye = self._BLINK_EYE if blinking else self._EYE[family]

        if family in ("listening", "speaking"):
            mouth = self._mouth_glyph(float(state.get("level") or 0.0))
        else:
            # `thinking`/`tool`: nothing to measure, so nothing is faked —
            # the braille-spinner idea from the previous draft was rejected
            # for the same reason a flat meter would be here: a still mouth
            # is the honest answer when there is no signal underneath it.
            # `muted`: eyes shut is the whole message; a moving mouth under
            # them would relitigate the ambiguity §12 exists to remove.
            mouth = self._MOUTH_RAMP[0]

        cls = "class:system" if family == "idle" else f"class:state.{family}"
        return [(cls, f"{eye}{mouth}{eye} ")]

    _PENDING_MAX = 4                 # how many queued sentences to show at once

    def _pending_fragments(self) -> list[tuple[str, str]]:
        """What is about to be said, drawn *above* the input rule.

        It lived under the status bar first, and that was wrong for a reason
        worth recording: growing the region below the caret pushed the caret up
        the screen, so the one thing that must never move — where you type —
        moved every time a reply was queued. Above the rule it grows the other
        way. The prompt block stays pinned to the bottom, the terminal scrolls
        beneath it, and a queued sentence travels in one direction only: it
        appears here, and when `mark_spoken` fires it is printed into the
        transcript and scrolls on up past the rule. Same colour throughout, so
        the only thing that changes as it becomes audible is which side of the
        rule it is on.
        """
        if not self.pending:
            return []
        out = [("class:pending", f" ┆ {t}\n")
               for t in self.pending[:self._PENDING_MAX]]
        extra = len(self.pending) - self._PENDING_MAX
        if extra > 0:
            out.append(("class:pending", f" ┆ …and {extra} more\n"))
        return out

    def _partial_text(self) -> str:
        """The live ASR partial, pulled from the status provider at paint time.

        Pulled, not pushed, for the same reason the status line is: a partial
        that had to be cleared could be forgotten; one read fresh cannot go
        stale. Read by two consumers each repaint — the placeholder for the
        words, the prompt for the record light — so the pull lives here once.
        """
        state = {}
        if self.status is not None:
            try:
                state = self._status_now()
            except Exception:
                state = {}
        return " ".join(str(state.get("partial") or "").split())

    def _partial_fragments(self) -> list[tuple[str, str]]:
        """What you are still saying, streamed into the input bar itself.

        Wired as the prompt's *placeholder*, and that is the load-bearing
        choice: the text paints where the caret blinks, so your words appear
        to be typed as you say them, but it is never buffer content.
        prompt_toolkit only draws a placeholder while the buffer is empty, so
        the first real keystroke hides it — typed input wins without a fight —
        and accepting the line submits the buffer, still empty, so a stale
        partial can never be sent as if you had typed it. Writing into the
        buffer instead would have broken both of those, plus the empty→
        non-empty check the typing-interrupts binding rests on.

        One row, tail kept, because the newest words are the ones being
        confirmed; the vetted utterance prints into scrollback exactly once,
        when the turn closes — this is display only, and never lands in
        `lines`.
        """
        text = self._partial_text()
        if not text:
            return []
        room = max(8, self._columns() - 8)
        if len(text) > room:
            text = "…" + text[-(room - 1):]
        return [("class:partial", text)]

    # -- status line --------------------------------------------------------

    # Braille, because it turns in place without changing width — a spinner
    # that reflows the line next to it is worse than no spinner.
    _SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    # What each activity looks like, and whether it is *running*. Only running
    # states get the spinner: one that turns while nothing is happening is a
    # lie, and this app has real multi-second waits that deserve an honest one.
    _ACTIVITY = {
        "idle":      ("·", "idle", False),
        "listening": ("◉", "listening", False),
        "hearing":   ("◉", "hearing you", True),
        "thinking":  ("", "thinking", True),
        "tool":      ("⟩", "working", True),
        "speaking":  ("▸", "speaking", False),
        "muted":     ("⏸", "mic muted", False),
        "paused":    ("⏸", "paused", False),
    }

    # How often the telemetry is actually read. Everything else in the bar is
    # event-driven; these two numbers change continuously, and a figure that
    # updates ten times a second is animation, not instrumentation.
    _METRICS_EVERY = 2.0

    def _metrics(self) -> str:
        """CPU and memory, as two dim figures. §7's telemetry strip, minimal.

        Read at paint time and cached for a couple of seconds, like everything
        else in the bar: pulled, never pushed, so it cannot go stale, and no
        timer thread exists to own. `cpu_percent(interval=None)` measures since
        the previous call, so the cadence here is also the sample window.
        """
        now = time.monotonic()
        if now - self._metrics_at >= self._METRICS_EVERY:
            self._metrics_at = now
            try:
                self._metrics_text = (
                    f"cpu {psutil.cpu_percent(interval=None):.0f}% · "
                    f"mem {psutil.virtual_memory().percent:.0f}%"
                )
            except Exception:
                self._metrics_text = ""     # telemetry must never cost the bar
        return self._metrics_text

    def _toolbar(self) -> FormattedText:
        """One line, repainted ~10× a second. Everything here changes.

        Durable facts — the transcript path, the project — went in the
        pre-flight list at startup, because they scroll away and don't need
        watching. This is only for what is true *right now*.
        """
        state = {}
        if self.status is not None:
            try:
                state = self._status_now()
            except Exception:
                state = {}

        activity = state.get("activity", "idle")
        glyph, label, running = self._ACTIVITY.get(
            activity, self._ACTIVITY["idle"])
        if running:
            self._tick = (self._tick + 1) % len(self._SPINNER)
            glyph = self._SPINNER[self._tick]

        left = f" {glyph} {label}"
        if state.get("detail"):
            left += f" {state['detail']}"

        right = " · ".join(
            str(x) for x in (
                "◐ incognito" if state.get("incognito") else "",
                "⌨ text" if self.mode == TEXT else "◉ voice",
                state.get("model") or "cli default",
                state.get("permission", ""),
                next(k for k, v in _LEVEL_NAMES.items() if v == self.level),
            ) if x
        ) + " "

        # The remote field (remote/11, spec §5.3 verbatim): nothing while
        # off, a steady ◌ while waiting (dim — a socket, unfilled), a steady
        # ◍ while a phone is attached (`live`-coloured — something IS
        # running). Never blinking, deliberately: the spinner is for work
        # being done; this is a fact about a connection. Leads the
        # right-hand cluster and vanishes whole when the session ends.
        remote_cls, remote_txt = "", ""
        remote_state = state.get("remote", "")
        if remote_state == "waiting":
            remote_cls, remote_txt = "class:metrics", "◌ "
        elif remote_state == "connected":
            remote_cls, remote_txt = "class:bar.live", "◍ "

        ambient = []
        if state.get("session_elapsed"):
            ambient.append(f"up {state['session_elapsed']}")
        cpu_mem = self._metrics()
        if cpu_mem:
            ambient.append(cpu_mem)
        metrics = " · ".join(ambient)
        if metrics:
            metrics += " "

        width = self._columns()
        pad = width - len(left) - len(remote_txt) - len(right) - len(metrics)
        if pad < 1:
            # Too narrow for everything. The telemetry is the first thing to
            # go: it is the only entry you are never mid-task about.
            metrics = ""
            pad = max(1, width - len(left) - len(remote_txt) - len(right))
        bar = [
            ("class:bar", left),
            ("class:bar", " " * pad),
            *([(remote_cls, remote_txt)] if remote_txt else []),
            ("class:bar", right),
            ("class:metrics", metrics),
        ] + self._hints(width)
        # The pending forecast is *not* drawn here. It lives above the input
        # rule, in `_pending_fragments` — drawing it in both places put the
        # same sentences on screen twice, once above the caret and once below.
        return FormattedText(self._close_input(width) + bar)

    def _close_input(self, width: int) -> list[tuple[str, str]]:
        """The input box's bottom edge, and a blank row under it.

        The box used to be closed by the status bar itself: one rule above the
        caret, and the bar's own fill doing duty as the edge below. On screen
        that failed — the bar is the only filled row in the app, and a slab
        immediately under the caret does not read as *this box ends here*, it
        reads as the input having sunk into the instrument. The bottom edge was
        effectively gone, and the input and the status line merged into one
        object.

        So the box now draws its own second rule, matching the first, and a
        blank row separates that rule from the bar. The blank row is the load-
        bearing half: without it the rule lands flush against the fill and is
        read as the bar's top border rather than the box's bottom one.

        Two rows of the terminal, permanently, which §7 does not spend lightly.
        They buy the input a shape of its own — the thing you type into is a
        closed box with breathing room, not the top of the status bar.
        """
        return [
            ("class:system", "─" * width + "\n"),
            ("", "\n"),
        ]

    _HINT_SEP = "  ·  "

    def _hint_items(self) -> list[tuple[str, str]]:
        """KEYS + TIPS, with the mute entry flipped to name the way out.

        (§12.) Every other row on the hint line is a
        shortcut for something reachable another way; muting has the same
        problem the hint line itself was built to solve, in miniature — a
        bar that still advertised "/mute — mic off" while you were already
        muted would be pointing at the door you just walked through instead
        of the one in front of you. So this is the one entry the bar edits
        live: it always names the action available *now*, not the one
        already taken. Text mode flips it too now that mute and mode are one
        state (session.py's `_adopt_mode`) — typing gets you here exactly as
        the mute key does, and the way back is the same for both.
        """
        items = list(KEYS) + list(TIPS)
        if self.status is None:
            return items
        try:
            muted = self._status_now().get("activity") == "muted"
        except Exception:
            muted = False
        if not muted:
            return items
        # Muted is named-only now, and the
        # voice route back exists precisely because hands are often not on
        # the keyboard — so the bar names BOTH doors, key and wake word.
        return [
            (MUTE_KEY, "unmute") if k == MUTE_KEY else
            ("/unmute", f'or say "hey {_brand.NAME}" — the ways out while muted')
            if k == "/mute" else (k, w)
            for k, w in items
        ]

    def _hints(self, width: int) -> list[tuple[str, str]]:
        """The shortcut line, pinned under the status bar for the whole session.

        It costs a row of the terminal forever, and §7's ban on anything pinned
        above the conversation is the reason it sits *below* instead. The row is
        spent because the exit was genuinely undiscoverable: ctrl-C clears the
        line rather than quitting, so someone who does not already know ctrl-D
        has nothing on screen to find it from. Being trapped in the app is worse
        than being one line shorter.

        Built from `_hint_items` (KEYS + TIPS, live-adjusted) so it cannot
        drift from the startup panel or `/help`. A narrow terminal drops
        entries from the right — except `EXIT`, which is the whole reason the
        line exists, and except `/unmute` while muted, for the same reason:
        being unable to speak again is exactly as bad as being unable to
        leave, and the width budget that protects one has to protect both.
        """
        items = self._hint_items()
        pieces = [f"{key} {what}" for key, what in items]
        pinned = {items.index(EXIT)}
        unmute_idx = next((i for i, (k, _) in enumerate(items) if k == "/unmute"), None)
        if unmute_idx is not None:
            pinned.add(unmute_idx)

        keep = list(range(len(items)))
        room = max(0, width - 2)        # one space each side of the line
        while len(self._HINT_SEP.join(pieces[i] for i in keep)) > room:
            drop = next((i for i in reversed(keep) if i not in pinned), None)
            if drop is None:
                break                   # only pinned entries left; let it overflow
            keep.remove(drop)

        out: list[tuple[str, str]] = [("class:hint", "\n ")]
        for n, i in enumerate(keep):
            if n:
                out.append(("class:hint", self._HINT_SEP))
            out.append(("class:hint", items[i][0]))
            out.append(("class:hint", f" {items[i][1]}"))
        return out

    # -- the startup panel --------------------------------------------------
    #
    # §5's "explicitly out" list banned box-drawn frames around blocks. That is
    # overruled here, deliberately, and rewritten there rather than quietly
    # broken — the same way the ASCII-art ban was. What the rule was protecting
    # against is *chrome you look past all session*, and §7 forbids anything
    # pinned above the conversation. A frame that prints once and scrolls away
    # is neither: by the second turn it is gone, and it never costs a row of the
    # live region. The frame is what makes the two columns read as one object
    # instead of two things that happen to be near each other.

    _BOX_PAD = 2                     # spaces between the border and the content
    _BOX_GAP = 4                     # between the two columns
    _BOX_MAX = 84                    # don't span a very wide terminal edge to edge

    def banner(
        self,
        *,
        name: str | None = None,
        facts: Sequence[str] = (),
    ) -> None:
        """The startup panel, once, at the top of the session.

        There is no fixed header to put it in — that was the full-screen draft,
        and it went with it. The top of the scrollback *is* the top, so this
        prints like anything else and scrolls away like anything else.

        `facts` are the durable ones only — what stays true for the whole
        session. Anything that *changes* belongs in the status line, because
        this has scrolled off by the time you would want to look at it.
        """
        right = self._panel_right()
        width = self._panel_width()

        if _plain_only():
            # TERM=dumb has no business being sent box-drawing or block
            # glyphs — §5 rule 3: degrade to plain text, not a broken layout.
            # The mark still appears, in the pure-ASCII form built for
            # exactly this terminal (`MARK_ASCII`), rather than vanishing the
            # way the old block-letter wordmark used to on the same terminal.
            ascii_mark = [[("class:claude", line)] for line in MARK_ASCII]
            self._panel_plain(name, facts, right, mark=ascii_mark, title=True)
            return

        left = self._panel_left(name, facts)
        lw = max((_width(r) for r in left), default=0)
        rw = max((_width(r) for r in right), default=0)
        avail = width - 2 - 2 * self._BOX_PAD

        if avail >= lw + self._BOX_GAP + rw:
            content = lw + self._BOX_GAP + rw
            rows = _zip_columns(left, right, lw + self._BOX_GAP)
        elif avail >= max(lw, rw):
            # Too narrow to sit side by side. Stack them rather than wrap them —
            # a wrapped column is unreadable and a truncated one is a lie.
            content = max(lw, rw)
            rows = left + [[]] + right
        else:
            # Narrower than the content itself. No frame at all: the box would
            # be the first thing to look broken, and plain lines are allowed to
            # wrap where a framed row is not. Whether the mark itself (without
            # the facts riding beside it) still fits is judged on its own
            # width, not the fact-widened one `left` carries — a fact that
            # doesn't fit beside the mark is no reason to drop the mark too.
            bare_lw = max(_width(r) for r in _mark_rows())
            mark = _mark_rows() if bare_lw <= width else None
            self._panel_plain(name, facts, right, mark=mark, title=True)
            return

        self._panel_frame(rows, content)

    def _panel_plain(self, name, facts, right, *, mark, title: bool) -> None:
        """No frame. Everything the panel says, as ordinary lines.

        `mark` is whichever rows (block-glyph, ASCII, or `None` to omit it
        entirely) the caller already decided fit — this function just prints
        what it's handed, so the fitting logic lives in exactly one place.
        """
        rows: list[list[tuple[str, str]]] = []
        if title:
            rows.append([("class:claude bold", f"{PRODUCT} v{__version__}")])
            rows.append([])
        if mark is not None:
            rows.extend(mark)
            rows.append([])
        rows.extend(self._panel_greeting(name, facts))
        rows.append([])
        rows.extend(right)
        for row in rows:
            self._fragments(row, kind=KIND_NOTICE)
        self._fragments([], kind=KIND_NOTICE)

    def _panel_greeting(
        self, name: str | None, facts: Sequence[str]
    ) -> list[list[tuple[str, str]]]:
        """Greeting and durable facts, with no mark riding beside them —
        the plain-text fallbacks have no frame to line a second column up
        against, so these just stack, the way they always used to.
        """
        who = _greeting_name() if name is None else name.strip()
        rows: list[list[tuple[str, str]]] = [
            [("class:you bold",
              f"Welcome back {who}!" if who else "Welcome back!")]
        ]
        rows.extend([("class:system", fact)] for fact in facts if fact)
        return rows

    def _panel_left(
        self, name: str | None, facts: Sequence[str]
    ) -> list[list[tuple[str, str]]]:
        """Mark, greeting, and what is true all session.

        Facts ride beside the mark rather than stacking below everything —
        §11, "the banner stops eating vertical space" — starting at its face
        row (index 1; the frame's bare top edge at index 0 has nothing to
        pair a fact with). Whatever doesn't fit in the mark's four remaining
        rows still has to appear somewhere rather than silently vanish, so
        it falls back to its own row after the greeting, exactly as it did
        before this layout existed.
        """
        mark = _mark_rows()
        facts = [f for f in facts if f]
        offset = max(_width(r) for r in mark) + 3
        beside = [[("class:system", f)] for f in facts[: len(mark) - 1]]
        rows = _zip_columns(mark, [[]] + beside, offset)
        rows.append([])
        rows.extend(self._panel_greeting(name, facts[len(mark) - 1:]))
        return rows

    def _panel_right(self) -> list[list[tuple[str, str]]]:
        """Keys and commands, the two things you will otherwise forget."""
        pad = max(len(k) for k, _ in KEYS + TIPS)
        rows: list[list[tuple[str, str]]] = [[("class:claude bold", "Keys")]]
        rows.extend(
            [("", f"{key:<{pad}}"), ("class:system", f"  {what}")]
            for key, what in KEYS
        )
        rows.append([])
        rows.append([("class:claude bold", "Try")])
        rows.extend(
            [("", f"{key:<{pad}}"), ("class:system", f"  {what}")]
            for key, what in TIPS
        )
        return rows

    def _panel_width(self) -> int:
        return min(self._columns(), self._BOX_MAX)

    def _panel_frame(self, rows, content: int) -> None:
        """Draw the box. The product name rides in the top rule, as asked."""
        pad, inner = " " * self._BOX_PAD, content + 2 * self._BOX_PAD
        title = f" {PRODUCT} v{__version__} "
        rule = max(1, inner - 1 - len(title))

        self._fragments([
            ("class:system", "╭─"),
            ("class:claude bold", title),
            ("class:system", "─" * rule + "╮"),
        ], kind=KIND_NOTICE)
        for row in [[]] + list(rows) + [[]]:
            trimmed = _truncate(row, content)
            self._fragments([
                ("class:system", "│"), ("", pad),
                *trimmed,
                ("", " " * (content - _width(trimmed))), ("", pad),
                ("class:system", "│"),
            ], kind=KIND_NOTICE)
        self._fragments([("class:system", "╰" + "─" * inner + "╯")], kind=KIND_NOTICE)
        self._fragments([], kind=KIND_NOTICE)

    def _fragments(self, frags: Sequence[tuple[str, str]], kind: str = KIND_NOTICE) -> None:
        """Print one line built from more than one style.

        `event()` takes a single kind for a whole line, which is right for
        everything that scrolls past — but the panel puts the wordmark and a
        keybinding on the same row, so it needs this seam. Still records into
        `lines`, so the panel is as inspectable as anything else.
        """
        self._record(kind, "".join(t for _, t in frags))
        if self._suspended:
            return
        print_formatted_text(
            FormattedText(list(frags)),
            style=self._style,
            color_depth=self._depth,
        )

    def show_ansi(self, ansi_text: str, plain_text: str,
                  component: dict | None = None) -> None:
        """A pre-rendered block (a registry component, Rich-drawn) into the
        scrollback. Records the PLAIN form — the tap and the transcript
        carry text, not escape codes — and degrades to it outright if the
        ANSI print fails for any reason (§0: the chain never raises).

        `component` is the source object, passed through untouched so a
        non-terminal renderer downstream (`_state_conv_event` → the web
        client) can build its own presentation from the same structure
        instead of the ASCII this method prints."""
        self._record("", plain_text, component=component)
        if self._suspended:
            return
        try:
            from prompt_toolkit.formatted_text import ANSI
            print_formatted_text(ANSI(ansi_text), color_depth=self._depth)
        except Exception:
            print_formatted_text(
                FormattedText([("", plain_text)]),
                style=self._style, color_depth=self._depth)

    # -- the loop -----------------------------------------------------------

    def run(self) -> None:
        """Own the main thread until something stops us.

        `patch_stdout` is the load-bearing part: it makes every background
        `print()` in the process land *above* the prompt instead of through it,
        which is why none of the existing call sites had to change.

        Headless (auto-start, proposal §1): under launchd there is no TTY,
        and running the prompt against a /dev/null stdin would read one EOF
        and stop the interface — which shuts the whole session down seconds
        after login. So with no terminal and no injected test input there is
        no prompt at all: events still print to the log via `event()`, and
        this thread just holds until something real stops it. Voice is the
        only input in that state, which is exactly what named-only means.
        """
        if self._input is None and not sys.stdin.isatty():
            self._stop.wait()
            return
        bindings = self._bindings()
        # The outer loop is the mode alternation (screen spec §4.1): one
        # prompt stint per stretch of flowing mode, and between stints —
        # never during one — the thread runs whatever split-mode body the
        # screen manager handed to `request_split`. One thread owns the
        # terminal at all times; it just changes which program it is being.
        while not self._stop.is_set():
            with patch_stdout(raw=True):
                self._session = PromptSession(
                    key_bindings=bindings,
                    style=self._style,
                    color_depth=self._depth,
                    bottom_toolbar=self._toolbar,
                    # The `/` menu. Completing while typing, because the point is
                    # discovery: the list appears at the slash, narrows with each
                    # letter, tab or arrows take one. The completer itself stays
                    # silent on non-command lines.
                    completer=SlashCompleter(self),
                    complete_while_typing=True,
                    # Your speech, appearing in the bar as you say it — see
                    # `_partial_fragments` for why it is a placeholder and not
                    # buffer text. Re-evaluated on every repaint, which the
                    # refresh interval below guarantees happens ~10× a second.
                    placeholder=self._partial_fragments,
                    refresh_interval=0.1,
                    # Without this, prompt_toolkit's own accept handling keeps the
                    # typed text in the buffer and freezes the whole rendered
                    # prompt — pending forecast, rule, face, your words — into
                    # scrollback as a raw, unattributed line the instant Enter is
                    # pressed (it only clears the buffer on the *next* `.prompt()`
                    # call, not this one). `_on_typed_line` hands the text to
                    # `speaker()` a moment later for the real, attributed line,
                    # so left alone that raw echo is a second, unlabelled copy of
                    # what you just said — the input box reads as still full,
                    # and the transcript reads as doubled. Erasing the render on
                    # every exit (accept, ctrl-C, ctrl-D alike) removes exactly
                    # that leftover frame; `speaker()` is the only path left that
                    # ever prints what you typed.
                    erase_when_done=True,
                    **({"input": self._input} if self._input is not None else {}),
                    **({"output": self._output} if self._output is not None else {}),
                )
                while not self._stop.is_set() and self._split_runner is None:
                    try:
                        line = self._session.prompt(self._prompt_fragments)
                    except KeyboardInterrupt:
                        # ctrl-C clears the line, doesn't quit — but SIGTERM/
                        # SIGHUP arrive as the same exception and do quit.
                        from . import termination
                        if termination.requested():
                            self._stop.set()
                            break
                        continue
                    except EOFError:
                        # ctrl-D quits — unless this EOF is `request_split`
                        # kicking the prompt loose to hand the terminal over.
                        if self._split_runner is None:
                            self._stop.set()
                        break
                    # Accepting a line leaves the rendered prompt — rule included —
                    # in scrollback. That rule is already the opening boundary for
                    # the turn about to be echoed, so claim it rather than letting
                    # `speaker` draw a second one directly beneath it.
                    self._just_ruled = True
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith("/"):
                        self._command(line)
                        continue
                    self.on_line(line)
            runner, self._split_runner = self._split_runner, None
            if runner is None or self._stop.is_set():
                break
            # Split mode, on this thread, prints gated. Whatever happens in
            # there — clean exit, crash, resize collapse — flowing resumes,
            # and the lines that arrived meanwhile replay into scrollback so
            # the terminal transcript has no hole in it.
            self._suspended = True
            try:
                runner()
            except Exception:
                pass                    # §0: shed the UI, keep talking
            finally:
                self._suspended = False
                missed, self._missed = self._missed, []
                for kind, text in missed:
                    try:
                        print_formatted_text(
                            FormattedText([(f"class:{kind}", text)]),
                            style=self._style, color_depth=self._depth)
                    except Exception:
                        pass

    def stop(self) -> None:
        self._stop.set()
        session = self._session
        if session is not None and session.app.is_running:
            try:
                session.app.exit(exception=EOFError)
            except Exception:
                pass

    # -- split mode (screen spec §4.1) ---------------------------------------

    def can_split(self) -> bool:
        """Is there a terminal to lock? Headless and test-injected runs say
        no, and the screen manager phrases the refusal out loud."""
        return (self._session is not None and self._input is None
                and sys.stdin.isatty() and sys.stdout.isatty())

    def width(self) -> int:
        return self._columns()

    def request_split(self, runner) -> bool:
        """Hand the terminal to `runner` (the Textual app) at the next safe
        moment. Callable from any thread; the prompt thread does the actual
        running. The EOF used to kick the prompt loose is distinguished
        from a real ctrl-D by `_split_runner` being set — see `run`."""
        if not self.can_split():
            return False
        self._split_runner = runner
        session = self._session
        try:
            if session is not None and session.app.is_running:
                session.app.exit(exception=EOFError)
        except Exception:
            self._split_runner = None
            return False
        return True

    # -- input --------------------------------------------------------------

    def _bindings(self) -> KeyBindings:
        kb = KeyBindings()

        # Typing is an interruption, and unlike the acoustic path it has no
        # false positives — a keystroke is unambiguously you, deliberately. So
        # it skips the duck-and-classify dance entirely and stops the speech at
        # once. Fires on empty→non-empty only; every later character in the same
        # line is the same interruption still happening.
        #
        # It is also the first door in docs/interface.md §"implicit and
        # sticky", which is marked LOCKED: type a line and you are in text
        # mode from the first keystroke, because a person at the keyboard
        # is asking to be read, not spoken at. That door STAYS — modeone
        # proposed deleting it and the deletion is not this bug's to take.
        #
        # What the collapse changes is what the door does, not whether it
        # exists. Text mode has meant "the speaker is off" for as long as
        # `_emit` has declined to hand text mode's replies to Kokoro; this
        # keystroke has therefore always silenced the speaker, and now it
        # says so, which is the whole of the fix — before, the browser
        # painted a speaker that was still notionally on and its unmute
        # button had nothing to undo.
        @kb.add("<any>", filter=True)
        def _(event) -> None:
            first = not event.current_buffer.text
            event.current_buffer.insert_text(event.data)
            if first:
                if self.mode != TEXT:
                    self.set_mode(TEXT, door="typed")
                self.on_interrupt()

        # ctrl-T is bound explicitly because prompt_toolkit gives it to
        # transpose-chars by default, and that binding would win. It does
        # exactly what MUTE_KEY does now that mute, mode and the speaker are
        # one switch (session.py's `_set_speaker_mute`) — kept working, since
        # removing the binding would let transpose-chars back in, but no
        # longer advertised in KEYS alongside it: two rows for one action is
        # the redundancy this collapse exists to remove from the hint bar,
        # not just from the state underneath it.
        @kb.add("c-t")
        def _(event) -> None:
            self.set_mode(VOICE if self.mode == TEXT else TEXT,
                          door="mute-key")
            event.app.invalidate()

        @kb.add("c-l")
        def _(event) -> None:
            self.cycle_level()

        # f2/f3/f4 stay bound exactly as before — they work under `fn` (macOS
        # otherwise claims the bare row for Mission Control/Dashboard/
        # Spotlight/Launchpad at the OS level, so a bare press never reaches
        # the terminal at all). Kept as the fallback for terminals/OSes that
        # don't grab it, or for anyone with "Use F1, F2, etc. as standard
        # function keys" on.
        for key in ("f2", "f3", "f4", "f5"):
            @kb.add(key)
            def _(event, key=key) -> None:      # bind late, not by closure
                action = self.key_actions.get(key)
                if action is not None:
                    action()

        # ctrl chords answer to the same three actions, reachable without
        # `fn` — these are what the UI actually advertises (§ KEYS). Each
        # overrides a prompt_toolkit emacs-mode default the same way ctrl-T
        # above overrides transpose-chars: c-p is history-back, c-o is
        # operate-and-get-next, c-g is cancel/cancel-selection. All three are
        # either redundant (the up/down arrows still do history) or obscure
        # enough in a one-line chat prompt that losing them costs nothing next
        # to a mute key and a settings cycle that actually work.
        for key, action_key in (("c-p", "f2"), ("c-o", "f3"), ("c-g", "f4"),
                                ("c-n", "f5")):
            @kb.add(key)
            def _(event, action_key=action_key) -> None:
                action = self.key_actions.get(action_key)
                if action is not None:
                    action()

        # PANIC_KEY (ctrl-R /) — bound explicitly and
        # ahead of the `<any>` catch-all above for the same reason c-t/c-l/
        # c-g are: prompt_toolkit hands ctrl-R to nothing by default, so
        # without this it would just be typed into the buffer. Flowing mode
        # rarely wedges — the chord's real job is in `screen_app.py`, bound
        # there with Textual's own `priority=True` so it reaches ahead of
        # whatever widget has focus even when split mode is the thing that's
        # stuck — but the same key resets the screen manager's state here
        # too, so it is one always-available key rather than one per mode,
        # and pressing it with nothing open is a harmless no-op.
        @kb.add("c-r")
        def _(event) -> None:
            action = self.key_actions.get("panic_reset")
            if action is not None:
                action()

        return kb

    def set_level(self, name: str) -> None:
        if name not in _LEVEL_NAMES:
            self.event(
                "error",
                f"   verbosity is one of: {', '.join(_LEVEL_NAMES)}",
                QUIET,
            )
            return
        self.level = _LEVEL_NAMES[name]
        self.event(KIND_COMMAND, f"   verbosity: {name}", QUIET)

    def cycle_level(self) -> None:
        order = [QUIET, NORMAL, DEBUG]
        nxt = order[(order.index(self.level) + 1) % len(order)] \
            if self.level in order else NORMAL
        name = next(k for k, v in _LEVEL_NAMES.items() if v == nxt)
        self.set_level(name)

    def register(self, name: str, handler: Callable[[str], None],
                 what: str = "", args: str = "", group: str = "session",
                 aliases: tuple[str, ...] = ()) -> None:
        """Add one command to the registry — the only door in.

        The description is part of the registration, not a courtesy: an
        undescribed command is invisible in the menu and mute in /help,
        which is exactly the memorised-or-not-found problem §3 exists to
        end. Empty `what` is accepted (tests stub commands) but real
        registrations should never pass it.

        The safety tier is looked up, not passed: `commands.TIERS` is the
        one table both this and the permission classifier read, and a name
        missing from it is CONSEQUENTIAL — so a command added here later
        reaches the browser menu and `taskctl commands` for free, while
        still costing the assistant a yes until someone classifies it.
        """
        from . import commands as commands_mod

        self.commands[name] = Command(
            name=name, handler=handler, what=what, args=args,
            group=group, aliases=aliases,
            tier=commands_mod.tier_of(name))
        for alias in aliases:
            self._aliases[alias] = name

    def _register_builtins(self) -> None:
        """The interface's own verbs, in the same registry as everyone else's.

        These used to be an if-chain in `_command` with their descriptions
        duplicated in `_help` — the exact drift §3 bans. Mode and quitting
        stay ours; the session adds its commands through `register` too.
        """
        # Thin aliases for the speaker, not a third route into mode
        # (modeone). `/voice` turns the speaker on, `/text` turns it off,
        # and mode follows from there — which is why the button in the
        # browser and the command in the terminal can no longer disagree.
        #
        # `announce=False`: "command" is one of the speaker's own doors, so
        # the session prints the fuller line that also says what happened
        # to the microphone. Announcing here too gave one keystroke two
        # system lines saying the same thing in different words.
        self.register(
            "voice",
            lambda arg: self.set_mode(VOICE, announce=False, door="command"),
            what="speaker on — replies are spoken again", group="mode")
        self.register(
            "text",
            lambda arg: self.set_mode(TEXT, announce=False, door="command"),
            what="speaker off — replies are written, not spoken",
            group="mode")
        self.register(
            "help", lambda arg: self._help(),
            what="every command and key")
        self.register(
            "verbose",
            lambda arg: self.set_level(arg.lower()) if arg else self.cycle_level(),
            what="quiet · normal · debug (ctrl-L cycles)",
            args="[level]", aliases=("verbosity",))
        self.register(
            "quit", lambda arg: self.stop(),
            what="stop the session", aliases=("exit",))

    def _command(self, line: str) -> None:
        name, _, arg = line[1:].partition(" ")
        name, arg = name.lower(), arg.strip()
        entry = self.commands.get(self._aliases.get(name, name))
        if entry is None:
            self.event("error", f"   unknown command: /{name} — /help for the list")
            return
        entry(arg)

    def _help(self) -> None:
        # Rendered from the registry, registration order — builtins first,
        # then the session's, the same order the completion menu shows.
        for cmd in self.commands.values():
            head = f"/{cmd.name}" + (f" {cmd.args}" if cmd.args else "")
            self.event(KIND_COMMAND, f"   {head:<18} {cmd.what}")
        # Built from the same list the startup panel draws, so the two can't
        # drift into disagreeing about which key does what.
        self.event(KIND_COMMAND,
                   "   " + " · ".join(f"{key} {what}" for key, what in KEYS))
