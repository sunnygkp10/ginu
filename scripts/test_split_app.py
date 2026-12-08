#!/usr/bin/env python3
"""Does split mode's conversation pane share flowing mode's renderer?

Regression coverage for the split-mode lockout: opening a worker panel used
to strip the conversation pane's colour (screen_app.py built its own bare
RichLog instead of reading `Interface.tap`'s styling), leave it with no
way to type at all (no input box existed for the conversation pane — only
worker panels had one), and drop the live ASR partial flowing mode's prompt
shows as you speak. All three were forks of behaviour flowing mode already
had, not missing wires in a shared renderer — see `vori/ui.py`'s
`decode_tap_line`/`_TAP_SEP`/`_partial_text` and `screen_app.py`'s
`_styled_tap_line`/`_pump_partial`.

Drives the real `SplitApp` headless (Textual's own pilot harness), not a
fake of it — the bug was in the wiring between `screen_app.py` and `ui.py`,
which a fake conversation pane would paper straight over.

    .venv/bin/python scripts/test_split_app.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rich.style import Style  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori import screen as S  # noqa: E402
from vori import ui as U  # noqa: E402
from vori.screen_app import SplitApp, _styled_tap_line  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


class FakeUI:
    """Just enough of `Interface` for `SplitApp` to drive: a real `tap` (so
    the `kind\\x1ftext` encoding round-trips for real) plus `on_line` /
    `_command`, recorded rather than acted on, plus `_partial_text` — the
    same pull-not-push shape `Interface._partial_text` has (read fresh at
    paint time, never stored on the line), just backed by a plain field a
    test can set directly instead of a real ASR partial."""

    def __init__(self) -> None:
        self.tap = S.LineBuffer(200)
        self.lines_sent: list[str] = []
        self.commands: list[str] = []
        self.partial = ""

    def on_line(self, text: str) -> None:
        self.lines_sent.append(text)

    def _command(self, text: str) -> None:
        self.commands.append(text)

    def _partial_text(self) -> str:
        return self.partial


def manager(statuses: dict) -> S.ScreenManager:
    m = S.ScreenManager()
    m.ui = FakeUI()
    m.worker_status = lambda label: statuses.get(label)
    m.worker_lookup = lambda label: None
    m.speak = lambda text: None
    m.panels = {"tests": S.Panel("tests", S.LineBuffer())}
    return m


async def main() -> int:
    CFG.UI_PANELS = True
    m = manager({"tests": "running"})
    # Seeded the way `Interface._record` really encodes a line, before the
    # app ever mounts — history surviving the transition into split mode
    # (§4.1), with the colour class attached the way flowing mode attaches it.
    m.ui.tap.append(f"claude\x1fhello from vori")

    app = SplitApp(m)
    # Wider than CFG.UI_MIN_SPLIT_COLS (120) — the pilot's default 80-column
    # size is exactly what §4.4's own guard collapses the split for, which
    # would otherwise hide every panel before the first assertion runs.
    async with app.run_test(size=(160, 40)) as pilot:
        from textual.widgets import RichLog, Input

        await pilot.pause()  # let mount's deferred writes and worker-pane
                              # mounting (both async under the hood) settle

        print("\n\033[1mthe conversation pane is not a fork of it\033[0m\n")

        want = _styled_tap_line("claude\x1fhello from vori")
        check(want.plain == "hello from vori", "tap line decodes back to its text")
        check(want.style == U.PALETTE["claude"],
              "...and keeps the same colour flowing mode would print it in")

        conv = app.query_one("#conv-log", RichLog)
        check(len(conv.lines) >= 1, "conversation pane seeded from the tap on mount")

        say = app.query_one("#conv-say", Input)
        check(say is not None, "the conversation has its own input box")
        check(app.focused is say,
              "...focused on open, so a panel doesn't cost you your typing")

        say.value = "hi there"
        await pilot.press("enter")
        await pilot.pause()
        check(m.ui.lines_sent == ["hi there"],
              "typed text reaches the same on_line() flowing mode's prompt uses")
        check(say.value == "", "the box clears after submit")

        say.value = "/hide"
        await pilot.press("enter")
        await pilot.pause()
        check(m.ui.commands == ["/hide"],
              "a slash line dispatches through _command, same as flowing mode")

        worker_say = app.query_one("#say", Input)
        worker_say.value = "to the worker"
        await pilot.click("#say")
        await pilot.press("enter")
        await pilot.pause()
        check(m.ui.lines_sent == ["hi there"],
              "a worker panel's own input box never calls the conversation's on_line")

        print("\n\033[1mthe rendered pane actually carries the colour (user-visible)\033[0m\n")

        # `want.style` above only proves the helper function returns the
        # right string — this checks the RENDERED line the pane actually
        # draws, the same way an eye looking at the screen would notice a
        # missing colour.
        seeded_segments = list(conv.lines[-1])
        seeded_style = seeded_segments[0].style if seeded_segments else None
        check(seeded_style == Style.parse(U.PALETTE["claude"]),
              "the transcript line renders in Ginu's hue, not the fork's plain white")

        print("\n\033[1mthe live partial streams into the conversation's own box (§4.1)\033[0m\n")

        check(say.placeholder == "→ Ginu", "no partial yet: the box shows its plain hint")

        m.ui.partial = "so i was thinking"
        app._pump()
        await pilot.pause()
        check(say.placeholder == "so i was thinking",
              "a live ASR partial streams into the placeholder, same as flowing mode's prompt")
        check(say.value == "", "...never lands in the buffer the user would actually submit")

        m.ui.partial = ""
        app._pump()
        await pilot.pause()
        check(say.placeholder == "→ Ginu",
              "the partial clearing falls back to the box's plain hint, not a stuck echo")

        print("\n\033[1mctrl-b hides, without discarding (§4.11)\033[0m\n")

        # `action_hide_all` is the key binding's own handler — exercised
        # directly (not via `_run_split`'s cross-thread `call_from_thread`
        # hop, which this single-threaded harness can't reproduce) to prove
        # the binding reaches `ScreenManager.hide_all` at all. The screen
        # actually clearing when the app exits is covered by `test_screen.py`
        # ("hide-all empties the screen, keeps the panels") at the
        # deterministic layer split mode sits on.
        keys = {b[0] if isinstance(b, tuple) else b.key for b in SplitApp.BINDINGS}
        check("ctrl+g" not in keys, "ctrl-g is not bound in split mode: it stays the mute key")
        check("ctrl+b" in keys, "hide-all moved to ctrl-b")
        app.action_hide_all()
        check(list(m.panels.keys()) == ["tests"],
              "hide-all doesn't discard the panel — hide, not close")
        check(m.panels["tests"].hidden is True, "...just marks it hidden")

    print()
    if FAILS:
        print(f"  {len(FAILS)} failed")
        return 1
    print("  all passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
