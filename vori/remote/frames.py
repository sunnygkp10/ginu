"""The frame serialiser: `RemoteViews.render()` output -> the exact wire
`frame` message.

remote-build-plan.md remote/19 (Phase D, spec §7.1). `RemoteViews.render()`
(remote/18, `vori/remote/views.py`) already produces a dict shaped like the
wire's `type: "frame"` message and already filters fragment styles against
its own copy of wire-protocol.md §4.1's vocabulary. This module is the
actual wire boundary, though, so it re-owns that same contract independently
rather than trusting the caller got it right — an unrecognised style
degrades to `""` here too, not only upstream, and the byte ceiling
(wire-protocol.md §1) is asserted against the bytes that would actually
leave the process, not against a line count. The point, per wire-protocol.md
§4.1's own framing of the server plan's task 7, is that this module and
whatever the browser/server side wrote are only kept honest by both reading
the same document — see the golden fixture in
`scripts/test_remote_frames.py`, copied verbatim from the wire doc's worked
example, never imported from here.
"""
from __future__ import annotations

import json
from typing import Any

# wire-protocol.md §4.1's style table, the closed vocabulary a fragment's
# `style` must be a member of. Reprinted rather than imported from
# `vori.remote.views` or `vori.ui.PALETTE`: this module is the wire
# boundary, and the guarantee "every emitted style is in the wire table"
# has to hold here even if an upstream caller's own filtering is ever
# loosened or bypassed.
WIRE_STYLES = frozenset({
    "", "you", "claude", "pending", "tool", "interrupted", "error",
    "system", "diff.add", "diff.remove",
})

# wire-protocol.md §1: "keep every message under ~16 KB ... a `frame` that
# would exceed this is a bug in the line budget (§4.1), not a reason to
# raise the ceiling." So this is asserted, never enforced by truncating —
# a frame this large means REMOTE_FRAME_WINDOW_LINES (or a single absurd
# line) is wrong, and the fix belongs in the window, not in this module.
MAX_FRAME_BYTES = 16 * 1024

_REQUIRED_TOP_FIELDS = frozenset(
    {"type", "view", "columns", "scroll", "lines", "status_line"})
_REQUIRED_VIEW_FIELDS = frozenset({"id", "kind", "title", "index", "count"})
_REQUIRED_SCROLL_FIELDS = frozenset({"offset", "total"})
_FRAGMENT_FIELDS = frozenset({"text", "style", "bold"})


def _fragment_dict(fragment: Any) -> dict:
    """One fragment (a `views.Fragment` or any object/mapping carrying
    `text`/`style`/`bold`) -> the wire shape `{text, style, bold?}` —
    `bold` omitted entirely when false, matching the wire doc's worked
    example, where most fragments carry no `bold` key at all."""
    if isinstance(fragment, dict):
        text, style = fragment["text"], fragment["style"]
        bold = fragment.get("bold", False)
    else:
        text, style, bold = fragment.text, fragment.style, fragment.bold
    if style not in WIRE_STYLES:
        style = ""
    d = {"text": text, "style": style}
    if bold:
        d["bold"] = True
    return d


def to_frame_message(view: dict) -> dict:
    """`RemoteViews.render(columns)` output -> the wire's `type: "frame"`
    message (wire-protocol.md §4.1). Pure dict-to-dict, no I/O; raises
    `AssertionError` if the result would exceed the wire's size ceiling."""
    message = {
        "type": "frame",
        "view": dict(view["view"]),
        "columns": view["columns"],
        "scroll": dict(view["scroll"]),
        "lines": [[_fragment_dict(f) for f in row] for row in view["lines"]],
        "status_line": view["status_line"],
    }
    size = len(json.dumps(message, ensure_ascii=False).encode("utf-8"))
    assert size <= MAX_FRAME_BYTES, (
        f"frame serialised to {size} bytes, over wire-protocol.md §1's "
        f"~{MAX_FRAME_BYTES}-byte ceiling — a bug in the line-budget "
        "window (REMOTE_FRAME_WINDOW_LINES), not a reason to raise this "
        "constant"
    )
    return message


def validate_frame_message(message: dict) -> None:
    """Structural check against wire-protocol.md §4.1 — the same shape a
    receiver (the phone, or a test harness standing in for it) would enforce
    before trusting a frame. Raises `AssertionError` naming what's wrong.
    Used on both this module's own output and on the golden fixture copied
    verbatim from the wire doc, so the two are held to one shared notion of
    the shape instead of the test only ever checking its own code's idea of
    itself."""
    missing = _REQUIRED_TOP_FIELDS - message.keys()
    assert not missing, f"frame missing top-level fields: {missing}"
    assert message["type"] == "frame", f"type must be 'frame', got {message['type']!r}"

    view = message["view"]
    missing = _REQUIRED_VIEW_FIELDS - view.keys()
    assert not missing, f"frame.view missing fields: {missing}"
    assert view["kind"] in ("conversation", "worker"), \
        f"view.kind must be 'conversation' or 'worker', got {view['kind']!r}"
    assert isinstance(view["index"], int) and isinstance(view["count"], int)

    assert isinstance(message["columns"], int)

    scroll = message["scroll"]
    missing = _REQUIRED_SCROLL_FIELDS - scroll.keys()
    assert not missing, f"frame.scroll missing fields: {missing}"

    for row in message["lines"]:
        for fragment in row:
            extra = fragment.keys() - _FRAGMENT_FIELDS
            assert not extra, f"fragment has fields outside the wire shape: {extra}"
            assert "text" in fragment and "style" in fragment, \
                f"fragment missing text/style: {fragment}"
            assert fragment["style"] in WIRE_STYLES, \
                f"fragment style {fragment['style']!r} not in the wire table"

    assert isinstance(message["status_line"], str)
