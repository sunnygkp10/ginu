"""The screen manager: modes, panels, eviction, degradation. Never the model.

UI-layer spec §4. Two modes and a hard rule about the boundary between
them. FLOWING is the current program — output scrolls, native scrollback
works, prompt_toolkit owns the bottom line. SPLIT locks the viewport and
becomes a window manager inside one pane: conversation left, at most two
worker panels right, a status line docked at the bottom. Textual owns split
mode's layout; Rich stays the component renderer; and **no Rich or Textual
call exists outside this module and components.py** — the orchestrator
talks to `ScreenManager` through open/close/hide and never hears about
widgets.

Everything here is deterministic code (§2). The model contributes exactly
two things from the outside: which component to render, and whether to
OFFER a panel. Which pane, what size, who gets evicted, when a panel
auto-closes, what the borders say — code, testable with fake buffers and no
model in the loop.

The governing principle is §0 and it is enforced structurally, not by
promising: the voice loop runs on its own threads and never enters this
module. Split mode is entered by the *prompt thread* between prompt stints
(see Interface.run), so a wedged or crashed Textual app takes down at most
the display — the except around `app.run()` drops back to flowing, says so
out loud, and the session never noticed. Shed the UI, keep talking.

Panels are offer-only (§4.2): the orchestrator or the user opens them,
never a worker. Content is the raw stream, unmediated (§4.5) — the
filtered view already exists and it is the conversation. Eviction is by
engagement, blocked workers are pinned, and the third request is an offer,
not a decision (§4.9).

**Placement is this module's decision, not the caller's.** A caller issues
one intent — show the panel for this label — and each surface answers for
itself: the terminal split on columns and whether there is a tty to take
over, the browser scratchpad on whether a browser is actually attached.
One surface declining never suppresses the other; the terminal being nine
columns short has nothing to say about a browser that reflows 60/40 on its
own. What the surfaces share is one renderer and one panel model, not one
gate. The return contract (§4.4) absorbs the consequence: the spoken line
now reports a *partial* outcome honestly — "it's up in the browser, the
terminal's too narrow for the split" — instead of collapsing to a bare yes
or a bare no.
"""
from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass, field

from . import clock
from .config import CFG
from .storage import paths

FLOWING, SPLIT = "flowing", "split"

# Border/status glyphs per worker state — colour where supported, text
# marker where not (§4.7, degradation §6.1). Keyed by tasks.py status names.
STATE_GLYPH = {"running": "●", "blocked": "⏸", "finished": "✔",
               "failed": "✗", "cancelled": "∅", "orphaned": "?"}
# `orphaned` is grey, not red: nobody watched it fail, and drawing it as a
# failure would claim knowledge the state exists precisely to disclaim.
STATE_COLOR = {"running": "yellow", "blocked": "red", "finished": "green",
               "failed": "red", "cancelled": "grey50", "orphaned": "grey50"}

# Raw ANSI, written straight to the terminal fd rather than through Rich,
# Textual, or prompt_toolkit — the "known-good baseline" §6.4/§15 asks for
# when a crashed or wedged raw-mode program left the terminal showing a
# hidden cursor, stuck in the alternate screen, or with mouse tracking still
# switched on. Order: show cursor, leave alt screen, mouse tracking off,
# drop stray SGR attributes, clear a stuck scroll region.
_TERM_RESET = (
    "\x1b[?25h"
    "\x1b[?1049l"
    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l"
    "\x1b[0m"
    "\x1b[r"
)

# Captured once, before prompt_toolkit or Textual ever put the tty into raw
# mode — see `capture_terminal_baseline`.
_termios_baseline = None


def capture_terminal_baseline() -> None:
    """Snapshot the tty's sane settings once, as early as the process can
    manage, so a later reset has something real to return to instead of
    guessing at `stty sane`. Read-only (`tcgetattr`), so it is safe to call
    from anywhere, any number of times — a no-op off a real terminal or on
    the second call onward."""
    global _termios_baseline
    if _termios_baseline is not None:
        return
    try:
        import termios
        if sys.stdin.isatty():
            _termios_baseline = termios.tcgetattr(sys.stdin.fileno())
    except Exception:
        pass


def sanitize_terminal() -> None:
    """Force the terminal back to that baseline. Never raises — this runs on
    the panic path, where a handler that adds its own exception on top of an
    already-broken screen is the one failure mode worse than doing nothing."""
    try:
        if sys.stdout.isatty():
            os.write(sys.stdout.fileno(), _TERM_RESET.encode())
    except Exception:
        pass
    if _termios_baseline is not None:
        try:
            import termios
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW,
                               _termios_baseline)
        except Exception:
            pass


class LineBuffer:
    """A bounded, cursor-readable line stream — the tee a panel tails.

    Writers append; each reader keeps its own `total`-based cursor, so a
    trim in the middle never desynchronises anyone: `read(since)` returns
    whatever of the stream past `since` still exists. Bounded (§4.6) so a
    runaway worker cannot eat memory.
    """

    def __init__(self, maxlen: int | None = None) -> None:
        self.maxlen = maxlen or CFG.UI_PANEL_BUFFER_LINES
        self._lines: list[str] = []
        self._total = 0
        self._lock = threading.Lock()
        # remote/20's dirty hook, the callback option (chosen over a
        # cursor-poll: a poll needs its own timer thread to own, while an
        # append is already an event — and the one extra call per line is
        # cheaper than the poll's empty reads). Must be an ENQUEUE, never
        # work: it fires on whatever thread printed the line, which can be
        # the prompt thread mid-repaint. Fired outside the lock so a
        # callback that (indirectly) reads this buffer can never deadlock.
        self.on_append = None

    def append(self, line: str) -> int:
        """Add `line` (split on newlines) and return the new total — the
        stream position after this append, which tail frames carry as `seq`."""
        with self._lock:
            for part in str(line).split("\n"):
                self._lines.append(part)
                self._total += 1
            if len(self._lines) > self.maxlen:
                del self._lines[: len(self._lines) - self.maxlen]
            total = self._total
        cb = self.on_append
        if cb is not None:
            try:
                cb()
            except Exception:
                pass    # a display listener must never cost the writer
        return total

    def read(self, since: int) -> tuple[int, list[str]]:
        """(new_cursor, lines newer than `since`)."""
        with self._lock:
            start_total = self._total - len(self._lines)
            idx = max(0, since - start_total)
            return self._total, self._lines[idx:]

    def snapshot(self, max_bytes: int) -> tuple[int, list[str], bool]:
        """(total, newest lines that fit in `max_bytes` of UTF-8, truncated).

        Taken under one lock so `total` is exactly the position after the
        last returned line — the `seq` a gap fill resumes from. Each line
        counts its bytes plus the newline; the newest line is always kept
        even if it alone exceeds the cap."""
        with self._lock:
            out: list[str] = []
            used = 0
            for line in reversed(self._lines):
                cost = len(line.encode("utf-8", "replace")) + 1
                if out and used + cost > max_bytes:
                    break
                out.append(line)
                used += cost
            out.reverse()
            return self._total, out, len(out) < self._total

    def dump(self) -> list[str]:
        with self._lock:
            return list(self._lines)


@dataclass
class Panel:
    label: str
    buffer: LineBuffer
    opened_at: float = field(default_factory=clock.now)
    # Engagement, not liveness, is the eviction criterion (§4.9): a panel
    # the user typed into, scrolled, or asked about recently is in use.
    engaged_at: float = field(default_factory=clock.now)
    hidden: bool = False


class ScreenManager:
    """Deterministic panel state + the door into split mode.

    The session owns one of these. All public methods are callable from any
    thread; the Textual app itself runs on the prompt thread via
    `Interface.request_split` and is reached from other threads only
    through `call_from_thread`.
    """

    def __init__(self) -> None:
        self.panels: dict[str, Panel] = {}
        self._lock = threading.Lock()
        self._app = None            # live SplitApp while split mode is up
        # True between asking the prompt thread for the terminal and the app
        # actually starting — the window in which a second panel opening
        # must NOT ask again.
        self._split_pending = False
        # Wired by the session: ui (Interface), status of a worker by label,
        # a spoken line into the room, and typed panel input to a worker.
        self.ui = None
        self.worker_status = lambda label: None    # -> str | None
        self.speak = lambda text: None
        self.on_panel_input = lambda label, text: None
        # state/29: the browser scratchpad projection. Wired by the session
        # to the pool's state writer; the default keeps this module usable
        # with no state layer at all, same as every other hook above.
        # Occupant contract (matches workers.publish_scratchpad): None, a
        # legacy label string, or {"kind": "component", "obj": {...}}.
        self.publish_scratchpad = lambda occupant: None
        self._scratchpad_label: str | None = None       # agent occupant
        self._scratchpad_component: bool = False        # component occupant
        # padclose: the browser's own × reaches the persisted slot through
        # this, wired by the session to the pool's own close (which does the
        # push-race check the client already does locally). Defaults to
        # "nothing to close" so this module stays usable with no state layer.
        self.close_scratchpad_slot = lambda if_opened_at=None: False
        # Is anyone actually looking at the browser? Wired by the session to
        # the relay's live client count. This is the browser surface's ONLY
        # gate (besides the panels flag and a no-screen remote): it must not
        # inherit the terminal's geometry checks, and it must not claim a
        # surface nobody has open. Defaults to False, so a session with no
        # state server behaves exactly as it did before this existed.
        self.browser_attached = lambda: False
        # remote/23: is the active display an audio-only remote session?
        # Wired by the session to the controller's live read; the default
        # keeps this module pure and every existing caller unchanged. When
        # true, `request_panel` refuses — a model that forgets the prompt
        # rule still cannot open a screen nobody can see.
        self.remote_audio_only = lambda: False
        # §15: grab the tty's sane settings before anything has a chance to
        # put it into raw mode, so the escape hatch has a real baseline.
        capture_terminal_baseline()

    # -- state read by the session and the status line ------------------------

    @property
    def mode(self) -> str:
        return SPLIT if self._app is not None else FLOWING

    def visible(self) -> list[Panel]:
        with self._lock:
            return [p for p in self.panels.values() if not p.hidden]

    def note_engagement(self, label: str) -> None:
        with self._lock:
            p = self.panels.get(label)
            if p is not None:
                p.engaged_at = clock.now()

    # -- opening: every refusal is a spoken sentence, not an error (§4.4) -----

    def request_panel(self, label: str) -> tuple[bool, str]:
        """Show the panel for `label` — wherever it can actually be shown.

        (ok, spoken line), per §4.4: a refusal is a sentence, never an
        exception and never an error code. Three checks are about the
        *session*, not a surface, so they still refuse everything up front:
        the panels flag, an audio-only remote (there is genuinely no
        screen), and a label that names no task.

        Past those, the two surfaces are asked independently and neither
        can veto the other. `ok` is True if either one rendered it. The
        line is empty on the unremarkable outcomes and a partial-outcome
        sentence otherwise — see `_spoken_outcome`. A third TERMINAL panel
        is still an eviction OFFER the caller relays and comes back on with
        `evict_and_open` (§4.9: offer, don't decide); that offer now rides
        in the line even when the browser did open, which is why callers
        must speak the line on success too, not just on refusal.
        """
        if not CFG.UI_PANELS:
            return False, "panels are off — say turn panels on if you want them"
        if self.remote_audio_only():
            # Not a surface declining — there is no surface. Same shape as
            # the refusals below: honest, spoken, and it offers the
            # alternative that actually works.
            return False, ("you're walking — there's no screen on this "
                           "session to put that on. I can read you the "
                           "state instead")
        if self.worker_status(label) is None:
            return False, f"I don't have a task called {label}"
        browser_ok = self._open_browser(label)
        terminal_ok, why = self._open_terminal(label)
        return self._spoken_outcome(browser_ok, terminal_ok, why)

    def _open_browser(self, label: str) -> bool:
        """The browser scratchpad half. Gated on one thing: is a browser
        actually attached? It has its own 60/40 reflow and does not care
        how wide the terminal is, so none of the split's geometry applies
        here (state/29's projection, still a vori-initiated `show` rather
        than navigation, per decision 0032)."""
        if not self.browser_attached():
            return False
        self._scratchpad_label = label
        self._scratchpad_component = False   # one occupant at a time
        self.publish_scratchpad(label)
        return True

    def show_component(self, obj: dict) -> tuple[bool, str]:
        """One rich component into the browser scratchpad (the third
        occupant kind). Browser-only by design — there is no terminal
        equivalent, so the gate is exactly `_open_browser`'s: a browser
        must actually be attached. Validation of `obj` happened at the
        verb socket; this only places it (the url check is repeated here
        because the ask slot and surfaces reach this without that socket)."""
        from .components import url_refusal
        bad_url = url_refusal(obj)
        if bad_url:
            return False, bad_url
        from . import scratch_images
        bad_image = scratch_images.refusal(obj)
        if bad_image:
            return False, bad_image
        from .pages import component as page_component
        bad_page = page_component.refusal(obj)
        if bad_page:
            return False, bad_page
        if self.remote_audio_only():
            return False, ("you're walking — there's no screen on this "
                           "session to put that on")
        if not self.browser_attached():
            return False, ("no browser is attached — open the Ginu tab "
                           "first")
        self._scratchpad_label = None        # one occupant at a time
        self._scratchpad_component = True
        self.publish_scratchpad({"kind": "component", "obj": obj})
        return True, f"showing the {obj.get('type', 'component')}"

    def _open_terminal(self, label: str) -> tuple[bool, str]:
        """The split-pane half. (opened, reason-key). Deterministic checks
        in fixed order: tty, width, count/eviction, and finally whether the
        prompt thread actually took the split."""
        if self.ui is None or not self.ui.can_split():
            return False, "no_tty"
        width = self.ui.width()
        if width and width < CFG.UI_MIN_SPLIT_COLS:
            return False, "narrow"
        with self._lock:
            p = self.panels.get(label)
            newly_created = p is None
            if p is not None:
                p.hidden = False
                p.engaged_at = clock.now()
            else:
                shown = [q for q in self.panels.values() if not q.hidden]
                if len(shown) >= 2:
                    victim = self._eviction_candidate(shown)
                    if victim is None:
                        return False, "pinned"
                    return False, f"offer:{victim.label}"
                self.panels[label] = Panel(label, self._buffer_for(label))
        if not self._sync_app():
            # request_split declined at the last moment (§6: the prompt
            # session wasn't running right then) — undo rather than report
            # a panel that isn't anywhere.
            with self._lock:
                if newly_created:
                    self.panels.pop(label, None)
                else:
                    p2 = self.panels.get(label)
                    if p2 is not None:
                        p2.hidden = True
            return False, "declined"
        return True, ""

    def _spoken_outcome(self, browser_ok: bool, terminal_ok: bool,
                        why: str) -> tuple[bool, str]:
        """One accurate sentence for every cell of the outcome matrix.
        Both surfaces took it, or the terminal took it and no browser is
        attached: nothing to report — the thing the user asked for is on the
        screen they are looking at, and narrating the surface they do not have
        open is noise. Browser only: say so, and say what the terminal did
        instead, because that is the case where what the user sees differs from
        what they asked for. Neither: the old full refusal, unchanged, still
        offering the alternative that works.
        """
        victim = why.split(":", 1)[1] if why.startswith("offer:") else ""
        key = "offer" if victim else why
        if terminal_ok:
            return True, ""     # browser too, or no browser to speak of
        if browser_ok:
            aside = {
                "no_tty": "there's no terminal here to split",
                "narrow": "the terminal's too narrow for the split",
                "declined": "the terminal couldn't take the split just now",
                "pinned": "the terminal's two panels are both waiting on you",
                "offer": (f"for the terminal too I'd need to close the "
                          f"{victim} panel, alright?"),
            # `.get` rather than `[]` on both tables: an unmapped key would
            # be a bug in the surface above, and the one response this
            # module never has to a bug is raising into the voice loop.
            }.get(key, "the terminal couldn't take it")
            return True, f"it's up in the browser — {aside}"
        return False, {
            "no_tty": ("there's no interactive terminal to split and no "
                       "browser open — I can read you the state instead"),
            "narrow": ("there isn't room to show that without cluttering — "
                       "widen the window and I'll pull it up, or I can read "
                       "you the state"),
            "declined": "there's no interactive terminal to split right now",
            "pinned": ("both panels are waiting on you — close one yourself "
                       "and ask again"),
            "offer": f"I'd need to close the {victim} panel — alright?",
        }.get(key, "I can't put that on a screen right now — I can read you "
                   "the state instead")

    def evict_and_open(self, label: str) -> tuple[bool, str]:
        """The eviction offer was accepted: close the candidate, open."""
        with self._lock:
            shown = [q for q in self.panels.values() if not q.hidden]
            victim = self._eviction_candidate(shown)
            if victim is not None:
                self.panels.pop(victim.label, None)
        return self.request_panel(label)

    def _eviction_candidate(self, shown: list[Panel]) -> Panel | None:
        """Least-recently-engaged panel that is NOT pinned. Blocked workers
        awaiting the user are pinned — the criterion is engagement, not
        process liveness (§4.9)."""
        unpinned = [p for p in shown
                    if self.worker_status(p.label) != "blocked"]
        if not unpinned:
            return None
        return min(unpinned, key=lambda p: p.engaged_at)

    def _buffer_for(self, label: str) -> LineBuffer:
        buf = getattr(self._worker_for(label), "tail", None)
        return buf if isinstance(buf, LineBuffer) else LineBuffer()

    def _worker_for(self, label: str):
        # Late import; the session wires `worker_lookup` when workers exist.
        return self.worker_lookup(label) if hasattr(self, "worker_lookup") \
            else None

    # -- closing, hiding, resetting -------------------------------------------

    def close_panel(self, label: str) -> bool:
        """Take it down from wherever it is. The mirror of the open path,
        and it has to be: once the browser can hold a panel the terminal
        never had, a close gated on `gone` would leave the scratchpad up
        and answer "no panel for that" while the user is looking at it. Each
        surface closes on its own state; True means at least one did."""
        with self._lock:
            gone = self.panels.pop(label, None) is not None
        self._sync_app()
        # a component occupant has no label; close_panel(label) only ever
        # takes down the agent occupant it names — bare `hide` (hide_all)
        # is what clears a component
        closed_browser = (self._scratchpad_label is not None
                          and label == self._scratchpad_label)
        if closed_browser:
            self._scratchpad_label = None
            self.publish_scratchpad(None)
        return gone or closed_browser

    def hide_all(self) -> None:
        """One keystroke, everything collapses — hide, not close (§4.11):
        scroll position and buffers survive, reopening is instant. The
        browser scratchpad has no hidden-but-present state of its own, so
        it closes outright — "hide" is the voice command for taking the
        screen back, and the user means all of it. (Contrast `collapse_split`,
        which is a geometry event rather than a request.)"""
        self._hide_terminal()
        self._close_scratchpad()

    def collapse_split(self) -> bool:
        """§4.4's continuous width check fired: the window shrank under the
        minimum while split. A fact about columns has terminal-side
        consequences and no others — the browser reflows on its own and
        keeps what it has. Returns whether the scratchpad still holds a
        panel, so the caller's spoken line can say so instead of implying
        the content is gone."""
        self._hide_terminal()
        return self._scratchpad_label is not None

    def reset(self) -> None:
        """§6.4 manual reset: kill the display layer, keep the session."""
        with self._lock:
            self.panels.clear()
        self._exit_app()
        self._close_scratchpad()

    def _hide_terminal(self) -> None:
        with self._lock:
            for p in self.panels.values():
                p.hidden = True
        self._exit_app()

    def _close_scratchpad(self) -> None:
        if self._scratchpad_label is not None or self._scratchpad_component:
            self._scratchpad_label = None
            self._scratchpad_component = False
            self.publish_scratchpad(None)

    def close_scratchpad(self, if_opened_at: float | None = None) -> bool:
        """The browser's manual × (padclose act) — the mirror of
        `_close_scratchpad` above, but reachable from the browser itself
        rather than only from a voice `hide`, and guarded against a push
        that raced it (`close_scratchpad_slot`'s own check). Returns
        whether it actually closed, so the act can tell the browser its ×
        lost the race to a fresher push rather than lying about it."""
        if self._scratchpad_label is None and not self._scratchpad_component:
            return False
        if not self.close_scratchpad_slot(if_opened_at):
            return False
        self._scratchpad_label = None
        self._scratchpad_component = False
        return True

    def panic_reset(self) -> None:
        """The escape-hatch key's handler (§15) — the same known-good-
        baseline teardown as `reset()` above, given its own name because it
        is reached a different way: a raw key, meant to be dispatched ahead
        of the renderer, rather than a typed command that needs a working
        input line to reach in the first place. Deliberately calls `reset()`
        and nothing more clever — not `hide_all`, not `close_panel` — since
        those ask the *current* renderer to do something with per-panel
        state, and "ask the current renderer to do something" is exactly
        what cannot be trusted when the current renderer is the thing that's
        wedged. Idempotent, thread-safe, never raises: safe to hit when
        nothing is wrong."""
        self.reset()

    def auto_close_due(self) -> list[str]:
        """Panels idle past the threshold (§4.9). Called by the app's
        timer; closing is code, the spoken note is the caller's."""
        cutoff = clock.now() - CFG.UI_PANEL_IDLE_CLOSE_S
        with self._lock:
            return [p.label for p in self.panels.values()
                    if not p.hidden and p.engaged_at < cutoff]

    def dump_panel(self, label: str) -> str | None:
        """Write a panel's buffer to a file — the copy/paste workaround the
        spec's §6 note anticipates for terminals where Textual owns the
        mouse. Returns the path, or None."""
        import os
        with self._lock:
            p = self.panels.get(label)
        if p is None:
            return None
        path = str(paths.home() / f"log/panel-{label}.txt")
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(p.buffer.dump()) + "\n")
            return path
        except OSError:
            return None

    # -- split-mode lifecycle --------------------------------------------------

    def _sync_app(self) -> bool:
        """Panel set changed. Enter split, leave it, or repaint — whichever
        the state now calls for. Never raises past this frame (§0). Returns
        False only when a split was actually asked for and declined — the
        one outcome `request_panel` must not report as a success."""
        try:
            shown = self.visible()
            app = self._app
            if app is not None:
                if shown:
                    app.call_from_thread(app.sync_panels)
                else:
                    self._exit_app()
                return True
            if shown and self.ui is not None and not self._split_pending:
                self._split_pending = True
                if not self.ui.request_split(self._run_split):
                    self._split_pending = False
                    return False
            return True
        except Exception:
            self._app = None
            self._split_pending = False
            return False

    def _exit_app(self) -> None:
        """Ask the app to die, from whichever thread is asking. ctrl-b
        arrives on the app's own thread — where call_from_thread refuses to
        run — while a voice "hide them" arrives on a session thread, where
        a direct exit() would race the loop. Try the cross-thread door
        first and fall back to the same-thread one; between them every
        caller has a working exit."""
        app = self._app
        if app is None:
            return
        try:
            app.call_from_thread(app.exit)
        except Exception:
            try:
                app.exit()
            except Exception:
                self._app = None

    def _run_split(self) -> None:
        """Run the Textual app on the prompt thread. Every failure lands in
        one place: flowing mode, with one honest sentence."""
        self._split_pending = False
        try:
            from .screen_app import SplitApp

            app = SplitApp(self)
            self._app = app
            app.run()
        except Exception as e:
            try:
                self.speak("The panel view failed — staying with plain "
                           "output.")
                if self.ui is not None:
                    self.ui.event("error", f"   panel view failed: {e}")
            except Exception:
                pass
        finally:
            # Every return from split mode funnels through here — clean
            # exit, an uncaught crash above, or the escape hatch — so this
            # is the one place that has to hold requirement 4 regardless of
            # which of those it was: Textual's own teardown is trusted to
            # restore the terminal on a clean exit, but a crash or a wedge
            # is exactly the case where that trust is misplaced.
            sanitize_terminal()
            self._app = None

    # -- the docked status line's text (§4.10), also used by tests ------------

    def status_line(self, vori_state: str) -> str:
        parts = [f"Ginu {vori_state}"]
        with self._lock:
            for p in self.panels.values():
                st = self.worker_status(p.label) or "?"
                glyph = STATE_GLYPH.get(st, "·")
                hid = " (hidden)" if p.hidden else ""
                parts.append(f"{glyph} {p.label}{hid}")
        return "  ·  ".join(parts)
