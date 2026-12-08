"""The mobile view-set: mobile mode as its own deterministic layout.

remote-build-plan.md remote/18 (Phase D, spec §7.2). `screen.py` stays the
split-mode machine; this is the remote one — same idea as `screen_app.py`
being its own module rather than a mode flag bolted onto `screen.py`. Both
are pure, Textual-free, and read the same buffers `screen_app.py` already
reads (`Interface.tap`, a worker's `Worker.tail`) rather than opening a
second pipe into the conversation. Nothing here talks to a socket, a
thread, or the model — a `RemoteViews` is driven by two closures (a tap
buffer and a status-line callable) and two gestures, and it produces a
plain dict a later task's serialiser (remote/19, `frames.py`) turns into
the wire's exact JSON.

Two interpretive calls worth recording, since the plan's prose and the wire
contract (`wire-protocol.md`, vori-server repo) don't quite say the same
thing in the same words:

- **Multi-fragment collapse.** `Interface.tap` records one already-composed
  string per logical line (gutter + label + text, all one string — see
  `ui.py`'s `_record`), not the list of styled fragments that built it. So
  a re-wrapped tap line can only ever carry the one style its `kind` tag
  names — a speaker row's bold label is lost, same as `screen_app.py`'s own
  `_styled_tap_line` already accepts for the split-mode conversation pane.
  Accepted here for the same reason: the tap has no richer information to
  read back.
- **`scroll.offset` is the index of the first *logical* line in the
  window, not a wrapped-row count, and not literally centred.** The plan's
  prose says "a window ... centred on the offset"; the wire doc's field
  table says `offset` = "how many lines into this view's full buffer the
  first rendered line sits." Read literally, those can't both be true —
  reporting a centred value as if it were the first line would make the
  field lie about what `lines` actually starts with. The wire document is
  the contract both repos implement against (its own opening line), so it
  wins: `offset` anchors the window's start, keeping indexing independent
  of `columns` (wrapping only ever expands one logical line into more
  physical rows within an already-chosen window, never changes which
  logical lines are in it) so a scroll survives a rotation cleanly.
"""
from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import Callable

from ..screen import LineBuffer
from ..ui import PRODUCT, decode_tap_line

CONVERSATION = "conversation"

# wire-protocol.md §9.1's proposed default, unmeasured against a real phone
# yet (the doc says so itself). The real knob is `CFG.REMOTE_FRAME_WINDOW_LINES`
# once remote/3 lands; this module takes it as a constructor default instead
# of importing config, so it stays fake-buffer testable with zero coupling
# to session/config — Phase D's own rule ("no dependency on phases B/C").
_DEFAULT_WINDOW_LINES = 100

# The wire table's style vocabulary (wire-protocol.md §4.1) *is* `ui.PALETTE`'s
# content-role key set, by design — reprinted here as its own frozenset
# rather than importing PALETTE, because PALETTE also carries UI chrome
# ("bar", "hint", "state.*", "metrics"...) that a tap `kind` never is and a
# wire `style` must never become. An unrecognised kind degrades to "" here,
# the same "degrade, don't assume" rule `_styled_tap_line` already applies.
_WIRE_STYLES = frozenset({
    "", "you", "claude", "pending", "tool", "interrupted", "error",
    "system", "diff.add", "diff.remove",
})


def _as_text_style(raw: str) -> tuple[str, str]:
    """One tap line, as (text, style) — `decode_tap_line` returns
    (kind, text); every `_View.rows()` callable, conversation or worker,
    agrees on (text, style) order so `render()` doesn't have to know which
    kind of view it's currently reading."""
    kind, text = decode_tap_line(raw)
    return text, kind


@dataclass(frozen=True)
class Fragment:
    """One styled span. `lines` in the frame dict is a list of rows, each
    row a list of these — see the module docstring on why every row this
    module produces carries exactly one."""
    text: str
    style: str
    bold: bool = False


@dataclass
class _View:
    id: str
    kind: str            # "conversation" | "worker"
    title: str
    rows: Callable[[], list[tuple[str, str]]]   # () -> [(text, style), ...]
    offset: int | None = None   # None = never scrolled; render() picks the newest window


class RemoteViews:
    """One phone's view-set: conversation first, then open worker panels in
    the order the Mac opened them (Mac-side state, wire §4.1 — the phone
    never chooses or requests a view, only swipes past it). `swipe`/`scroll`
    are pure mutations; `render` is the only place that reads the buffers
    and pays the cost of wrapping.
    """

    def __init__(self, tap: LineBuffer, status_line: Callable[[], str],
                 window_lines: int = _DEFAULT_WINDOW_LINES) -> None:
        self._status_line = status_line
        self._window = window_lines
        self._views: dict[str, _View] = {
            CONVERSATION: _View(
                CONVERSATION, CONVERSATION, PRODUCT,
                lambda: [_as_text_style(l) for l in tap.dump()],
            )
        }
        self._order: list[str] = [CONVERSATION]
        self._current = CONVERSATION

    # -- panel lifecycle: the controller calls these as panels open/close ---

    def open_worker(self, label: str, tail: LineBuffer) -> None:
        if label in self._views:
            return
        self._views[label] = _View(
            label, "worker", label,
            lambda tail=tail: [(l, "") for l in tail.dump()],
        )
        self._order.append(label)

    def close_worker(self, label: str) -> None:
        if label == CONVERSATION:
            return   # not a worker label; conversation always exists
        view = self._views.pop(label, None)
        if view is None:
            return
        self._order.remove(label)
        if self._current == label:
            # The view the phone was looking at just vanished from under it.
            # Conversation is the one view guaranteed to always exist, so
            # it's the only safe fallback — not the closed view's neighbour,
            # which the phone never asked for and might equally surprise it.
            self._current = CONVERSATION

    # -- what the text router needs to know (remote/20, wire §4.4) ----------

    @property
    def current_kind(self) -> str:
        return self._views[self._current].kind

    @property
    def current_id(self) -> str:
        return self._current

    # -- live panel sync (remote/20) -----------------------------------------

    def sync_workers(self, entries: list) -> None:
        """Reconcile the worker views with the screen manager's live panel
        list — `[(label, LineBuffer), ...]` in the order the Mac opened
        them (dict insertion order upstream, wire §4.1's rule). Called by
        the frame painter just before rendering, so the view list can never
        drift from the panels: a panel opened since the last frame appears,
        a closed one vanishes (and if the phone was looking at it, the
        conversation fallback in `close_worker` applies)."""
        wanted = [label for label, _ in entries]
        for label in [v for v in self._order
                      if v != CONVERSATION and v not in wanted]:
            self.close_worker(label)
        for label, tail in entries:
            self.open_worker(label, tail)

    # -- gestures (wire §4.3) ------------------------------------------------

    def swipe(self, direction: str) -> None:
        # "left" advances (as if paging through cards left-to-right, the
        # order they were opened in); "right" goes back. The wire doc
        # doesn't pin this down beyond "direction, not a target view id" —
        # any consistent mapping satisfies it, and this one matches how
        # `view.index` already reads left-to-right in ascending order.
        if direction not in ("left", "right"):
            return
        i = self._order.index(self._current)
        step = 1 if direction == "left" else -1
        self._current = self._order[(i + step) % len(self._order)]

    def scroll(self, delta: int) -> None:
        view = self._views[self._current]
        total = len(view.rows())
        base = view.offset if view.offset is not None else self._default_offset(total)
        view.offset = self._clamp(base + delta, total)

    # -- rendering (wire §4.1) ------------------------------------------------

    def render(self, columns: int) -> dict:
        view = self._views[self._current]
        rows = view.rows()
        total = len(rows)
        offset = view.offset if view.offset is not None else self._default_offset(total)
        offset = self._clamp(offset, total)
        window = rows[offset: offset + self._window]

        lines: list[list[Fragment]] = []
        for text, raw_style in window:
            style = raw_style if raw_style in _WIRE_STYLES else ""
            for physical in (textwrap.wrap(
                    text, columns, break_long_words=True,
                    break_on_hyphens=False) or [""]):
                lines.append([Fragment(physical, style)])

        return {
            "view": {
                "id": view.id,
                "kind": view.kind,
                "title": view.title,
                "index": self._order.index(self._current),
                "count": len(self._order),
            },
            "columns": columns,
            "scroll": {"offset": offset, "total": total},
            "lines": lines,
            "status_line": self._status_line(),
        }

    # -- offset arithmetic, shared by scroll() and render() -------------------

    def _default_offset(self, total: int) -> int:
        """Never-scrolled views open on the newest window, the same instinct
        a chat app opens scrolled to the bottom."""
        return max(0, total - self._window)

    @staticmethod
    def _clamp(offset: int, total: int) -> int:
        return max(0, min(offset, max(0, total - 1)))
