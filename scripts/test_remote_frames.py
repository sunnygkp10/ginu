#!/usr/bin/env python3
"""Does the frame serialiser produce exactly what wire-protocol.md §4.1
says, and only that?

remote-build-plan.md remote/19: `vori/remote/frames.py` turns
`RemoteViews.render()` output into the wire's `type: "frame"` message. The
golden fixture below is copied **verbatim** from the wire doc's own worked
example — not re-derived from this module's code — so a drift between the
document and either implementation shows up here rather than being
laundered by a test that only checks the code against itself. What's
covered: the golden example validates structurally, every style this module
emits is a member of the wire table, a large view still serialises under
the ~16 KB ceiling (and a genuinely oversized one is refused, not shipped),
and an unrecognised style degrades to `""` rather than raising.

    .venv/bin/python scripts/test_remote_frames.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.screen import LineBuffer  # noqa: E402
from vori.remote.frames import (  # noqa: E402
    MAX_FRAME_BYTES, WIRE_STYLES, to_frame_message, validate_frame_message,
)
from vori.remote.views import RemoteViews  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


# Copied character-for-character from wire-protocol.md §4.1's worked
# example — the document's own JSON, not this module's idea of it.
GOLDEN_FRAME = {
    "type": "frame",
    "view": {"id": "conversation", "kind": "conversation", "title": "vori",
              "index": 0, "count": 2},
    "columns": 40,
    "scroll": {"offset": 214, "total": 340},
    "lines": [
        [{"text": "▌ ", "style": "you"},
         {"text": "robin  ", "style": "you", "bold": True},
         {"text": "how's the migration going", "style": ""}],
        [{"text": "─" * 38, "style": "system"}],
        [{"text": "▌ ", "style": "claude"},
         {"text": "vori", "style": "claude", "bold": True}],
        [{"text": "  Two files left, auth-router-tests", "style": "claude"}],
        [{"text": "  ┆ still finishing the last one.", "style": "pending"}],
    ],
    "status_line": "vori thinking  ·  ● auth-router-tests",
}


def fake_tap(n: int, kind: str = "you") -> LineBuffer:
    buf = LineBuffer(2000)
    for i in range(n):
        buf.append(f"{kind}\x1fline {i}")
    return buf


def main() -> int:
    print("\033[1mgolden example, copied verbatim from wire-protocol.md §4.1\033[0m\n")
    validate_frame_message(GOLDEN_FRAME)
    check(True, "the document's own worked example validates structurally")
    check(len(GOLDEN_FRAME["lines"]) == 5,
          "sanity: the fixture really has five rows")

    print("\n\033[1mRemoteViews.render() -> to_frame_message() round-trips\033[0m\n")
    tap = LineBuffer(2000)
    tap.append("you\x1fhow's the migration going")
    tap.append("claude\x1fTwo files left")
    rv = RemoteViews(tap, lambda: "vori thinking", window_lines=10)
    message = to_frame_message(rv.render(40))
    validate_frame_message(message)
    check(True, "a real RemoteViews frame validates structurally")
    check(message["type"] == "frame", "type is 'frame'")
    check(message["view"]["id"] == "conversation" and message["columns"] == 40,
          "view identity and columns echo the render() call")

    print("\n\033[1mevery emitted style is in the wire table\033[0m\n")
    tap2 = LineBuffer(2000)
    for style in ["you", "claude", "system", "tool", "error",
                  "interrupted", "diff.add", "diff.remove", "pending"]:
        tap2.append(f"{style}\x1fa line styled {style}")
    rv2 = RemoteViews(tap2, lambda: "", window_lines=20)
    message2 = to_frame_message(rv2.render(40))
    styles = {frag["style"] for row in message2["lines"] for frag in row}
    check(styles <= WIRE_STYLES,
          f"every style this module emitted is in WIRE_STYLES: {styles}")

    print("\n\033[1munknown-style input degrades to \"\", never an error\033[0m\n")
    view_with_bogus_style = {
        "view": {"id": "conversation", "kind": "conversation", "title": "vori",
                  "index": 0, "count": 1},
        "columns": 40,
        "scroll": {"offset": 0, "total": 1},
        "lines": [[{"text": "hello", "style": "not-a-real-style"}]],
        "status_line": "",
    }
    degraded = to_frame_message(view_with_bogus_style)
    check(degraded["lines"][0][0]["style"] == "",
          "a style outside the wire table becomes '' rather than raising")
    validate_frame_message(degraded)
    check(True, "the degraded frame still validates structurally")

    print("\n\033[1msize ceiling: a big view stays under it, an absurd one is refused\033[0m\n")
    big_tap = fake_tap(500, kind="claude")
    rv3 = RemoteViews(big_tap, lambda: "vori listening", window_lines=100)
    big_message = to_frame_message(rv3.render(80))
    size = len(json.dumps(big_message).encode("utf-8"))
    check(size <= MAX_FRAME_BYTES,
          f"a 500-line buffer's frame ({size} bytes) stays under the "
          f"{MAX_FRAME_BYTES}-byte ceiling")

    absurd_tap = LineBuffer(2)
    absurd_tap.append("claude\x1f" + "x" * (MAX_FRAME_BYTES * 2))
    rv4 = RemoteViews(absurd_tap, lambda: "", window_lines=1)
    raised = False
    try:
        to_frame_message(rv4.render(200))
    except AssertionError:
        raised = True
    check(raised,
          "a frame that genuinely can't fit the ceiling raises, rather than "
          "shipping an oversized message")

    n = 10
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
