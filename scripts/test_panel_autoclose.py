#!/usr/bin/env python3
"""Defect 1: the panel-close
announcement, and the latch that never reset.

`_auto_close` (screen_app.py) used to `manager.speak(...)` a hard-coded
sentence every time an idle panel closed itself — the exact line
`_speak_unprompted` had no way to withhold, §3 of the same report. The
panel visibly leaving the split is the notification; this pins that the
close still happens and still leaves a record, but the harness no longer
opens its mouth to say so.

`_spoken_close` (§2.4) is a second, independent bug on the same function:
it is never cleared, and it guards `close_panel` as well as the speech —
so a panel auto-closed once could never auto-close again within the same
split session, silently or otherwise, even after being reopened. Pinned
here via `sync_panels`, which is the app's own signal (wired through
`ScreenManager._sync_app`) that a panel's visibility just changed.

    .venv/bin/python scripts/test_panel_autoclose.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import clock              # noqa: E402
from vori import screen as S        # noqa: E402
from vori import ui as U            # noqa: E402
from vori.config import CFG         # noqa: E402
from vori.screen_app import SplitApp  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


class FakeUI:
    """Just enough of `Interface` for `SplitApp` to drive headless, plus
    `event` — recorded rather than printed, so the test can check what got
    left as a record without a mouth ever being reached."""

    def __init__(self) -> None:
        self.tap = S.LineBuffer(200)
        self.partial = ""
        self.events: list[tuple[str, str, int]] = []

    def on_line(self, text: str) -> None:
        pass

    def _command(self, text: str) -> None:
        pass

    def _partial_text(self) -> str:
        return self.partial

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text, level))


def manager() -> tuple[S.ScreenManager, list[str]]:
    m = S.ScreenManager()
    m.ui = FakeUI()
    m.worker_status = lambda label: "running"
    m.worker_lookup = lambda label: None
    spoken: list[str] = []
    # Stands in for what `_speak_unprompted` used to be reached through —
    # if `_auto_close` still called it, this list would show it.
    m.speak = lambda text: spoken.append(text)
    m.panels = {"tests": S.Panel("tests", S.LineBuffer())}
    return m, spoken


def stale(panel: S.Panel) -> None:
    panel.engaged_at = clock.now() - CFG.UI_PANEL_IDLE_CLOSE_S - 10


async def main() -> int:
    CFG.UI_PANELS = True

    print("\n\033[1mthe close no longer speaks (§2.5)\033[0m\n")
    m, spoken = manager()
    stale(m.panels["tests"])
    app = SplitApp(m)
    # `_auto_close` queries no widget — it's safe to call before mount,
    # same as the real 30s timer calling it on a live app.
    app._auto_close()

    check(spoken == [], f"nothing reached speak(): {spoken}")
    check("tests" not in m.panels, "the panel still actually closed")
    check(
        any(k == U.KIND_NOTICE and "gone quiet" in t
            for k, t, _ in m.ui.events),
        f"a notice line records it instead: {m.ui.events}")

    print("\n\033[1mit still closes only once per idle stretch\033[0m\n")
    m, spoken = manager()
    stale(m.panels["tests"])
    app = SplitApp(m)
    app._auto_close()
    app._auto_close()          # the 30s timer firing again, panel now gone
    check(spoken == [], "still nothing spoken on the repeat tick")
    check(len(m.ui.events) == 1,
          f"the notice is written once, not once per tick: {m.ui.events}")

    print("\n\033[1ma reopened panel can auto-close again (§2.4)\033[0m\n")
    m, spoken = manager()
    stale(m.panels["tests"])
    app = SplitApp(m)
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        app._auto_close()
        check("tests" not in m.panels, "closed the first time")
        check(len(m.ui.events) == 1, "one notice for the first close")

        # The user reopens it — same label, fresh engagement, the same way
        # `_open_terminal` (screen.py) sets `engaged_at` on a fresh panel.
        m.panels["tests"] = S.Panel("tests", S.LineBuffer())
        app.sync_panels()
        await pilot.pause()
        check("tests" not in app._spoken_close,
              f"the latch cleared on reopen: {app._spoken_close}")

        stale(m.panels["tests"])
        app._auto_close()
        check("tests" not in m.panels,
              "auto-close fires again for the reopened panel")
        check(len(m.ui.events) == 2,
              f"a second notice was written: {m.ui.events}")

    print()
    if FAILS:
        print(f"  {len(FAILS)} failed")
        return 1
    print("  all passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
