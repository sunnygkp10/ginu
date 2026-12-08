#!/usr/bin/env python3
"""Does the mobile view-set behave like a real phone would need it to,
purely from fake buffers?

`vori/remote/views.py` (remote-build-plan.md remote/18) is the deterministic
half of the mobile layout — no socket, no thread, no Textual, exactly like
`vori/screen.py`'s own test proves for split mode. What's covered: swipe
order and wraparound over conversation + worker views, scroll clamping at
both ends of a buffer, per-view scroll offset surviving a swipe away and
back, the window size actually bounding what's returned, and view
index/count staying correct as panels open and close.

    .venv/bin/python scripts/test_remote_views.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.screen import LineBuffer  # noqa: E402
from vori.remote.views import CONVERSATION, RemoteViews  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def fake_tap(n: int, kind: str = "you") -> LineBuffer:
    buf = LineBuffer(2000)
    for i in range(n):
        buf.append(f"{kind}\x1fline {i}")
    return buf


def texts(frame: dict) -> list[str]:
    return [row[0].text for row in frame["lines"]]


def main() -> int:
    print("\033[1mstyle mapping and multi-fragment collapse\033[0m\n")
    tap = LineBuffer(2000)
    tap.append("you\x1fhello there")
    tap.append("claude\x1fhi, how can I help")
    tap.append("bogus-kind\x1fsome unrecognised tap kind")
    rv = RemoteViews(tap, lambda: "Ginu listening", window_lines=10)
    frame = rv.render(40)
    check(texts(frame) == ["hello there", "hi, how can I help",
                            "some unrecognised tap kind"],
          "tap lines re-wrap as (text) with the kind's label stripped")
    styles = [row[0].style for row in frame["lines"]]
    check(styles == ["you", "claude", ""],
          f"known kinds keep their style, unknown degrades to '': {styles}")
    check(frame["view"] == {"id": "conversation", "kind": "conversation",
                             "title": "Ginu", "index": 0, "count": 1},
          f"conversation view identity: {frame['view']}")
    check(frame["status_line"] == "Ginu listening",
          "status_line is read straight from the callable")

    print("\n\033[1mpanel open/close: index and count\033[0m\n")
    rv2 = RemoteViews(fake_tap(1), lambda: "", window_lines=10)
    w1, w2 = LineBuffer(50), LineBuffer(50)
    w1.append("worker one line")
    w2.append("worker two line")
    rv2.open_worker("auth", w1)
    rv2.open_worker("tests", w2)
    check(rv2.render(40)["view"] == {"id": CONVERSATION, "kind": "conversation",
                                      "title": "Ginu", "index": 0, "count": 3},
          "opening two panels doesn't move the current view, but count grows to 3")
    rv2.open_worker("auth", LineBuffer())  # re-opening an already-open label
    check(rv2.render(40)["view"]["count"] == 3,
          "re-opening an already-open label is a no-op, not a duplicate")
    rv2.close_worker("tests")
    check(rv2.render(40)["view"]["count"] == 2,
          "closing a panel drops it from count immediately")

    print("\n\033[1mswipe: order and wraparound\033[0m\n")
    rv3 = RemoteViews(fake_tap(1), lambda: "", window_lines=10)
    rv3.open_worker("auth", LineBuffer())
    rv3.open_worker("tests", LineBuffer())
    seen = [rv3.render(40)["view"]["id"]]
    for _ in range(3):
        rv3.swipe("left")
        seen.append(rv3.render(40)["view"]["id"])
    check(seen == [CONVERSATION, "auth", "tests", CONVERSATION],
          f"swiping left 3 times over 3 views wraps back to the start: {seen}")
    rv3.swipe("right")
    check(rv3.render(40)["view"]["id"] == "tests",
          "swiping right from the wrapped-to start goes to the last view")
    rv3.swipe("nonsense")
    check(rv3.render(40)["view"]["id"] == "tests",
          "an unrecognised gesture direction is a no-op, never a crash")

    print("\n\033[1mclosing the current view falls back to conversation\033[0m\n")
    rv3.swipe("left")  # -> conversation
    rv3.swipe("left")  # -> auth
    check(rv3.render(40)["view"]["id"] == "auth", "sanity: parked on 'auth'")
    rv3.close_worker("auth")
    check(rv3.render(40)["view"]["id"] == CONVERSATION,
          "closing the view the phone was looking at falls back to conversation")
    rv3.close_worker(CONVERSATION)
    check(rv3.render(40)["view"]["id"] == CONVERSATION,
          "close_worker(CONVERSATION) is refused, not a way to delete the "
          "one view guaranteed to always exist")

    print("\n\033[1mscroll: default position and clamping\033[0m\n")
    rv4 = RemoteViews(fake_tap(20), lambda: "", window_lines=5)
    frame = rv4.render(40)
    check(frame["scroll"] == {"offset": 15, "total": 20},
          f"never-scrolled view opens on the newest window: {frame['scroll']}")
    check(texts(frame) == [f"line {i}" for i in range(15, 20)],
          "the newest window really is the last N lines")

    rv4.scroll(-1000)
    frame = rv4.render(40)
    check(frame["scroll"]["offset"] == 0,
          f"scrolling far past the start clamps to 0: {frame['scroll']}")

    rv4.scroll(1000)
    frame = rv4.render(40)
    check(frame["scroll"]["offset"] == 19,
          f"scrolling far past the end clamps to the last line: {frame['scroll']}")
    check(frame["scroll"]["total"] == 20, "total is unaffected by clamping")

    print("\n\033[1mper-view scroll offset survives a swipe away and back\033[0m\n")
    rv5 = RemoteViews(fake_tap(20), lambda: "", window_lines=5)
    rv5.open_worker("auth", fake_tap(20, kind="tool"))
    rv5.scroll(-12)  # move conversation's offset off the default
    before = rv5.render(40)["scroll"]
    rv5.swipe("left")   # -> auth
    rv5.render(40)       # auth renders its own (never-scrolled) default
    rv5.swipe("right")  # -> back to conversation
    after = rv5.render(40)["scroll"]
    check(before == after,
          f"conversation's scroll offset is unchanged by visiting another "
          f"view: {before} vs {after}")

    print("\n\033[1mwindow size bounds the logical-line window\033[0m\n")
    rv6 = RemoteViews(fake_tap(250), lambda: "", window_lines=30)
    frame = rv6.render(40)
    check(len(frame["lines"]) == 30,
          f"a 250-line buffer with window_lines=30 returns exactly 30 rows, "
          f"got {len(frame['lines'])}")

    print("\n\033[1mlong lines wrap to the phone's column width\033[0m\n")
    tap7 = LineBuffer(10)
    tap7.append("claude\x1f" + "x" * 97)
    rv7 = RemoteViews(tap7, lambda: "", window_lines=5)
    frame = rv7.render(20)
    check(len(frame["lines"]) == 5 and all(len(r[0].text) <= 20 for r in frame["lines"]),
          f"a 97-char line at 20 columns wraps into multiple <=20-char rows, "
          f"got {[len(r[0].text) for r in frame['lines']]}")
    check("".join(r[0].text for r in frame["lines"]) == "x" * 97,
          "wrapping doesn't drop or duplicate any characters")

    n = 22
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
