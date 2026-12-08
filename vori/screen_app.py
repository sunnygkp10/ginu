"""Split mode's body: the Textual app the ScreenManager runs.

Separate file so `screen.py` — the deterministic state machine the tests
exercise — never imports Textual at module level. This file is the ONLY
place Textual is spoken (spec §1.2), and it runs exclusively on the prompt
thread, inside the try/except in `ScreenManager._run_split`: any explosion
here is one spoken sentence and a return to flowing mode.

Layout (§4.3): conversation holds the left half, permanently; the right
half is worker territory and splits once — two panels, never more. All
dimensions are fractions; the only absolute number in the layer is the
minimum-width threshold, checked at open AND continuously on resize (§4.4,
one mechanism, two triggers).

The conversation pane reads `Interface.tap` — the same stream, same colour
classes, flowing mode prints from — through `_styled_tap_line`, and its own
input box (`#conv-say`) routes through the same `on_line`/`_command` flowing
mode's prompt uses (§4.1), placeholder-streamed with the same live ASR
partial flowing mode's prompt shows (`_pump_partial`, reading `Interface.
_partial_text` — the same pull, not a second implementation of it). A
worker panel opening is a layout change only; it must never cost the
conversation its colour, its typing, or its live partial.

Panels show the raw stream (§4.5): each pane tails its worker's LineBuffer
verbatim on a capped-rate timer (§6.2 — the redraw cap is explicit, not
assumed). Scrollback is the pane's own, bounded (§4.6); focus follows the
last interaction; every pane has an input box whose text goes to the worker
AND to the orchestrator (§4.8). ctrl-b is the hide-all escape hatch
(§4.11); ctrl-x closes the focused panel; the border carries the worker's
state as colour, with the name where "vori" sits on the main frame (§4.7).
ctrl-r is the *unconditional* one — bound with
Textual's `priority=True`, so `App._check_bindings` matches it before the
key event is ever forwarded to whichever widget has focus (see
`SplitApp.BINDINGS` below). ctrl-b and ctrl-x are ordinary bindings and can
in principle be shadowed by a widget's own key handling; ctrl-r cannot, by
construction, which is the whole point of giving it its own tier rather than
just being a third entry in the same list. Its handler calls the manager's
`panic_reset` directly rather than `hide_all`, and does not consult
`sync_panels` or any other per-panel state first.
"""
from __future__ import annotations

import time

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, RichLog, Static
from rich.style import Style
from rich.text import Text

from .config import CFG
from .ui import PALETTE, PANIC_KEY, decode_tap_line
from . import screen as scr
from . import ui


def _styled_tap_line(raw: str) -> Text:
    """One `Interface.tap` line, coloured the same way flowing mode colours
    it — same palette, same kind→colour mapping, just a different renderer
    reading it (§4.1: the conversation pane is not a second implementation
    of styling, it reads the one flowing mode already produces).

    Built as a `Text` with an explicit style rather than parsed as markup:
    conversation content is arbitrary (code, brackets, file paths) and must
    never be interpreted as formatting syntax.
    """
    kind, text = decode_tap_line(raw)
    style = PALETTE.get(kind, "")
    try:
        Style.parse(style)          # validated eagerly — Text() stores the
    except Exception:                # string lazily and would only fail
        style = ""                   # later, deep in Textual's render pass
    return Text(text, style=style)


class WorkerPane(Vertical):
    """One worker: title in the border, state as its colour, raw tail, an
    input box, and a visible close control."""

    def __init__(self, manager: scr.ScreenManager, panel: scr.Panel) -> None:
        super().__init__(classes="workerpane")
        self.manager = manager
        self.panel = panel
        self._cursor = 0
        self.border_title = panel.label
        self.border_subtitle = "✕ ctrl-x"

    def compose(self) -> ComposeResult:
        log = RichLog(wrap=True, markup=False, highlight=False,
                      max_lines=CFG.UI_PANEL_BUFFER_LINES, id="tail")
        log.can_focus = True
        yield log
        yield Input(placeholder=f"→ {self.panel.label}", id="say")

    def on_mount(self) -> None:
        self._cursor, lines = self.panel.buffer.read(0)
        log = self.query_one("#tail", RichLog)
        for line in lines:
            log.write(line)
        self.refresh_state()

    def pump(self) -> None:
        self._cursor, lines = self.panel.buffer.read(self._cursor)
        if lines:
            log = self.query_one("#tail", RichLog)
            for line in lines:
                log.write(line)
        self.refresh_state()

    def refresh_state(self) -> None:
        status = self.manager.worker_status(self.panel.label) or "running"
        for cls in scr.STATE_COLOR:
            self.remove_class(f"state-{cls}")
        self.add_class(f"state-{status}")
        # Where colour can't travel, the words still do (§6.1): the state
        # marker rides the border title unconditionally, so a monochrome
        # terminal reads exactly what a colour one does. Colour is the
        # glance, the word is the guarantee.
        self.border_title = f"{self.panel.label} [{status}]"

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        self.manager.note_engagement(self.panel.label)
        self.manager.on_panel_input(self.panel.label, text)

    def on_click(self) -> None:
        self.manager.note_engagement(self.panel.label)

    def on_descendant_focus(self) -> None:
        self.manager.note_engagement(self.panel.label)


# PANIC_KEY ("ctrl-R", ui.py) in Textual's own key-spec dialect ("ctrl+r")
# — one constant, two libraries' spellings of it, rather than a second
# literal that can drift from what `ui.py` actually advertises.
_PANIC_TEXTUAL_KEY = PANIC_KEY.lower().replace("ctrl-", "ctrl+")


HIDE_ALL_KEY = "ctrl+b"


class SplitApp(App):
    BINDINGS = [
        # priority=True: checked by `App._check_bindings` before the key
        # event is forwarded to whatever has focus (see module docstring).
        # Every other binding here is an ordinary one, checked only if the
        # focused widget doesn't claim the key first.
        Binding(_PANIC_TEXTUAL_KEY, "panic_reset", "escape hatch",
                priority=True, show=False),
        # ctrl-g is the TUI's mute key everywhere else (ui.KEYS), so hide-all
        # must not borrow it. ctrl-b is free in ui.KEYS and in Textual's Input.
        (HIDE_ALL_KEY, "hide_all", "hide panels"),
        ("ctrl+x", "close_focused", "close panel"),
    ]

    CSS = """
    #body { layout: horizontal; height: 1fr; }
    #conversation { width: 1fr; height: 1fr; border: round $primary;
                    padding: 0 1; layout: vertical; }
    #conversation #conv-log { height: 1fr; }
    #conversation #conv-say { dock: bottom; }
    #workers { width: 1fr; height: 1fr; layout: vertical; }
    .workerpane { height: 1fr; border: round yellow; padding: 0 1; }
    .workerpane.state-running { border: round yellow; }
    .workerpane.state-blocked { border: round red; }
    .workerpane.state-finished { border: round green; }
    .workerpane.state-failed { border: round red; }
    .workerpane.state-cancelled { border: round gray; }
    .workerpane #tail { height: 1fr; }
    .workerpane #say { dock: bottom; }
    #status { dock: bottom; height: 1; background: $surface;
              color: $text-muted; padding: 0 1; }
    """

    def __init__(self, manager: scr.ScreenManager) -> None:
        super().__init__()
        self.manager = manager
        self._conv_cursor = 0
        self._spoken_close: set[str] = set()

    def compose(self) -> ComposeResult:
        with Horizontal(id="body"):
            with Vertical(id="conversation"):
                conv = RichLog(wrap=True, markup=False, highlight=False,
                               max_lines=2000, id="conv-log")
                conv.can_focus = True
                yield conv
                yield Input(placeholder="→ Ginu", id="conv-say")
            yield Vertical(id="workers")
        yield Static("", id="status")

    def on_mount(self) -> None:
        self.query_one("#conversation", Vertical).border_title = "Ginu"
        # The conversation must survive the transition (§4.1): seed the left
        # pane from the transcript that flowing mode already keeps, then
        # tail it live like any other buffer — same tap, same styling as
        # flowing mode (one renderer, not a fork of it).
        tap = self.manager.ui.tap
        self._conv_cursor, lines = tap.read(0)
        conv = self.query_one("#conv-log", RichLog)
        for line in lines[-500:]:
            conv.write(_styled_tap_line(line))
        self.sync_panels()
        self.set_focus(self.query_one("#conv-say", Input))
        # The redraw cap (§6.2): panes repaint on this clock and no other.
        self.set_interval(1.0 / max(0.5, CFG.UI_REDRAW_HZ), self._pump)
        self.set_interval(1.0, self._pump_status)
        self.set_interval(30.0, self._auto_close)

    # -- panel set -----------------------------------------------------------

    def sync_panels(self) -> None:
        workers = self.query_one("#workers", Vertical)
        want = {p.label: p for p in self.manager.visible()}
        # A label only ever lands in `_spoken_close` by way of `close_panel`
        # (`_auto_close`, below), so its reappearance here is always a
        # genuine reopen — the one signal that resets the auto-close latch
        # for it, rather than leaving a reopened panel unable to ever
        # auto-close again for the life of this split session.
        self._spoken_close -= want.keys()
        for pane in list(workers.query(WorkerPane)):
            if pane.panel.label not in want:
                pane.remove()
            else:
                want.pop(pane.panel.label)
        for panel in want.values():
            workers.mount(WorkerPane(self.manager, panel))
        if not self.manager.visible():
            self.exit()

    # -- timers ---------------------------------------------------------------

    def _pump(self) -> None:
        tap = self.manager.ui.tap
        self._conv_cursor, lines = tap.read(self._conv_cursor)
        if lines:
            conv = self.query_one("#conv-log", RichLog)
            for line in lines:
                conv.write(_styled_tap_line(line))
        self._pump_partial()
        for pane in self.query(WorkerPane):
            pane.pump()

    def _pump_partial(self) -> None:
        """Your speech, appearing in the conversation's own input box as you
        say it — the same pull flowing mode's prompt placeholder uses
        (`ui.py`'s `_partial_text`/`_partial_fragments`), just read by a
        second widget instead of reimplemented for it (§4.1). Textual's
        `Input` only shows its placeholder while the buffer is empty, the
        same "never buffer content" guarantee prompt_toolkit's placeholder
        gives flowing mode, so this can set it unconditionally on every
        redraw tick without risking a stale partial landing in anything the user
        submits."""
        say = self.query_one("#conv-say", Input)
        say.placeholder = self.manager.ui._partial_text() or "→ Ginu"

    def _pump_status(self) -> None:
        state = self.manager.vori_state() if hasattr(
            self.manager, "vori_state") else "here"
        self.query_one("#status", Static).update(
            self.manager.status_line(state) + "   ctrl-b hides everything"
            f"   {PANIC_KEY.lower()} resets the display")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """The conversation's own box (§4.1's pane, not a worker's §4.8 one).
        Worker panes handle their own `Input.Submitted` and never stop it, so
        it bubbles here too — anything but the conversation box is theirs,
        already handled, and ignored on arrival."""
        if event.input.id != "conv-say":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        # Same dispatch flowing mode's prompt loop uses (`Interface.run`):
        # slash commands to `_command`, everything else to `on_line` — the
        # split-mode box is the same input, not a second implementation of it.
        if text.startswith("/"):
            self.manager.ui._command(text)
        else:
            self.manager.ui.on_line(text)

    def _auto_close(self) -> None:
        for label in self.manager.auto_close_due():
            if label in self._spoken_close:
                continue
            self._spoken_close.add(label)
            self.manager.close_panel(label)
            # The panel visibly leaving the split IS the notification —
            # nothing needs to be said. Kept as a record, not a sound.
            self.manager.ui.event(
                ui.KIND_NOTICE,
                f"   closed the {label} panel — it had gone quiet. "
                f"say show me {label} to bring it back.")

    # -- the continuous minimum-width check (§4.4) ----------------------------

    def on_resize(self, event) -> None:
        if event.size.width and event.size.width < CFG.UI_MIN_SPLIT_COLS:
            # `collapse_split`, not `hide_all`: the window being narrow is a
            # fact about this terminal, and it has no authority over a
            # browser that reflows on its own. It answers whether the
            # scratchpad still has the panel, which is the difference
            # between "it's gone" and "it moved".
            still_in_browser = self.manager.collapse_split()
            try:
                self.manager.speak(
                    "The window got too narrow for the split — it's still up "
                    "in the browser." if still_in_browser else
                    "The window got too narrow for the split — back to "
                    "plain output. Widen it and ask again.")
            except Exception:
                pass

    # -- actions ---------------------------------------------------------------

    def action_panic_reset(self) -> None:
        """The escape hatch (§15). Reached with `priority=True` (see
        `BINDINGS`), so this runs regardless of what has focus. Calls the
        manager's own hard reset — not `hide_all`, not anything that walks
        `sync_panels` first — because the whole premise of this key is that
        the current renderer's state cannot be trusted to drive its own
        teardown. Exits unconditionally afterward, on top of whatever
        `_exit_app` inside `panic_reset` already attempted, since we're on
        the app's own thread here and a direct `exit()` is the cheapest,
        least clever thing available."""
        self.manager.panic_reset()
        try:
            self.exit()
        except Exception:
            pass

    def action_hide_all(self) -> None:
        self.manager.hide_all()

    def action_close_focused(self) -> None:
        w = self.focused
        while w is not None and not isinstance(w, WorkerPane):
            w = w.parent
        if isinstance(w, WorkerPane):
            self.manager.close_panel(w.panel.label)
        self.sync_panels()
