#!/usr/bin/env python3
"""The unconditional escape hatch, screen.py's
`panic_reset`/`sanitize_terminal`, screen_app.py's `ctrl+r` priority binding.

Built because a real session got wedged in split mode with no usable input
line, and the only way out was force-quitting the terminal window. `/ui
reset` (§6.4) already existed, but it is a *typed* command — useless exactly
when the input line is the thing that's gone. This covers the raw key that
doesn't have that problem, and the two things that make it trustworthy
rather than just present:

1. It dispatches ahead of normal UI-level routing, not through it. In
   flowing mode that means registered explicitly in `_bindings()`, the same
   way `ctrl-T`/`ctrl-G` already have to be (prompt_toolkit hands ctrl-R to
   nothing on its own). In split mode it means Textual's `priority=True`,
   checked by `App._check_bindings` before the key is ever forwarded to
   whichever widget has focus — proven below by giving a decoy widget its
   own (losing) binding for the same key.
2. Its teardown doesn't ask the current renderer to do anything clever.
   `panic_reset` calls `reset()` directly — the same one `/ui reset` already
   used — never `hide_all`/`close_panel`, which lean on per-panel state that
   a wedged renderer cannot be trusted to have gotten right. And it never
   touches a worker: `ScreenManager.panels` is UI bookkeeping (labels +
   LineBuffer tees) only, the worker processes live entirely in `tasks.py`/
   `workers.py` and this module has no handle on them at all.

Run:  .venv/bin/python scripts/test_escape_hatch.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-escapehatch-"), "home")

from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput
from textual.binding import Binding as TBinding

from vori import screen as S
from vori import ui
from vori.config import CFG
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the escape hatch\n")


class FakeUI:
    """`scripts/test_screen.py`'s fixture, minimal — a splittable terminal
    with the LineBuffer tap `SplitApp.on_mount` reads, plus `_partial_text`
    so the redraw timer's `_pump_partial` (reached here only if a test
    leaves the interval running long enough to fire) has something to call
    rather than an `AttributeError` this suite has no interest in testing."""

    def __init__(self):
        self.tap = S.LineBuffer(100)

    def can_split(self):
        return True

    def width(self):
        return 200

    def request_split(self, runner):
        return True

    def event(self, *a, **k):
        pass

    def _partial_text(self):
        return ""


def manager(statuses: dict) -> S.ScreenManager:
    m = S.ScreenManager()
    m.ui = FakeUI()
    m.worker_status = lambda label: statuses.get(label)
    m.worker_lookup = lambda label: None
    m.speak = lambda text: None
    return m


CFG.UI_PANELS = True

# -- screen.py: panic_reset is reset(), and nothing more, or less -----------

print("panic_reset — the manager side\n")

m = manager({"auth": "running", "tests": "running"})
m.request_panel("auth")
m.request_panel("tests")
worker_lookup_calls = []
m.worker_lookup = lambda label: worker_lookup_calls.append(label)
m.panic_reset()
check("panic_reset forgets every panel, like reset() (§6.4)",
      len(m.panels), 0)
check("panic_reset never asks after a worker — it only touches UI "
      "bookkeeping, so no running worker can be affected by it",
      worker_lookup_calls, [])

m_empty = manager({})
try:
    m_empty.panic_reset()
    m_empty.panic_reset()
    raised = False
except Exception:
    raised = True
check("panic_reset with nothing open, called twice, never raises "
      "(requirement 3 — idempotent, harmless when nothing is wrong)",
      raised, False)

# -- screen.py: sanitize_terminal / capture_terminal_baseline ---------------

print("\nterminal sanitize\n")

_writes: list[bytes] = []
_orig_write = os.write
_orig_stdout_isatty = sys.stdout.isatty
_orig_stdin_isatty = sys.stdin.isatty
os.write = lambda fd, data: (_writes.append(data), len(data))[1]
sys.stdout.isatty = lambda: True
sys.stdin.isatty = lambda: False   # skip touching real termios state
try:
    S._termios_baseline = None
    S.capture_terminal_baseline()
    check("capture_terminal_baseline is a no-op off a real tty (stdin here)",
          S._termios_baseline, None)
    S.sanitize_terminal()
    check("sanitize_terminal writes exactly one reset sequence",
          len(_writes), 1)
    check("...cursor made visible", b"\x1b[?25h" in _writes[0], True)
    check("...alternate screen exited", b"\x1b[?1049l" in _writes[0], True)
    check("...mouse tracking turned off", b"\x1b[?1000l" in _writes[0], True)
finally:
    os.write = _orig_write
    sys.stdout.isatty = _orig_stdout_isatty
    sys.stdin.isatty = _orig_stdin_isatty

def _boom_write(fd, data):
    raise OSError("pretend the fd is already gone")

os.write = _boom_write
sys.stdout.isatty = lambda: True
try:
    S.sanitize_terminal()
    raised = False
except Exception:
    raised = True
finally:
    os.write = _orig_write
    sys.stdout.isatty = _orig_stdout_isatty
check("sanitize_terminal swallows its own OSError rather than adding one "
      "to an already-broken screen", raised, False)

# -- screen.py: every exit from split mode funnels through one sanitize -----

print("\n_run_split's single choke point (requirement 4)\n")

import vori.screen_app as screen_app_mod

sanitize_calls = []
_orig_sanitize = S.sanitize_terminal
S.sanitize_terminal = lambda: sanitize_calls.append(1)


class _CrashingApp:
    def run(self):
        raise RuntimeError("simulated Textual crash mid-render")


_orig_split_app = screen_app_mod.SplitApp
screen_app_mod.SplitApp = lambda manager: _CrashingApp()
try:
    m_crash = manager({})
    m_crash._run_split()
    check("a crash inside app.run() still sanitizes the terminal on the way "
          "out — the whole point being that Textual's own cleanup, which "
          "crashed, cannot be trusted to have run",
          sanitize_calls, [1])
    check("and the crash itself lands nowhere but flowing mode — no "
          "exception escapes _run_split",
          m_crash._app, None)
finally:
    screen_app_mod.SplitApp = _orig_split_app
    S.sanitize_terminal = _orig_sanitize

# -- ui.py: real key dispatch, not just the action-dict lookup --------------
# Mirrors scripts/test_face.py's ctrl-P/ctrl-O/ctrl-G pattern: build the real
# KeyBindings, ask it which binding wins for the chord, invoke that handler
# the way KeyProcessor would — not just `key_actions["panic_reset"]()`
# directly, which would only prove the dict entry, not that a keypress ever
# reaches it.

print("\nflowing mode: real key dispatch\n")

s = VoiceSession(no_ears=True)
s._register_commands()   # wires key_actions without paying for start()
s.screen.panels["decoy"] = S.Panel("decoy", S.LineBuffer())
check("a panel exists before the key", len(s.screen.panels), 1)

kb = s.ui._bindings()
matches = kb.get_bindings_for_keys((Keys.ControlR,))
check("a binding exists for ctrl-r", len(matches) > 0, True)
matches[-1].handler(None)
check("ctrl-R reaches the real panic_reset action, through key dispatch — "
      "not hide_all, not close_panel — so the panel is gone, not just hidden",
      len(s.screen.panels), 0)

# -- ui.py: ctrl-r is a key, not a character — it must never land in the
# typed line the way it would if the `<any>` catch-all won instead. Drives
# the real Interface.run() loop over a pipe, like scripts/test_ui.py.


class Harness:
    def __init__(self):
        self.lines: list[str] = []
        self.panics: list[str] = []
        self._pipe_cm = create_pipe_input()
        self.pipe = self._pipe_cm.__enter__()
        self.ui = ui.Interface(
            on_line=self.lines.append, input=self.pipe, output=DummyOutput())
        self.ui.key_actions["panic_reset"] = lambda: self.panics.append("hit")
        self.thread = threading.Thread(target=self.ui.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        time.sleep(0.3)
        return self

    def __exit__(self, *exc):
        self.ui.stop()
        self.thread.join(timeout=2)
        self._pipe_cm.__exit__(None, None, None)

    def type(self, text: str) -> None:
        self.pipe.send_text(text)
        time.sleep(0.25)


with Harness() as h:
    h.type("\x12")          # ctrl-R
    check("ctrl-R triggers the registered panic action, through the real "
          "prompt loop", h.panics, ["hit"])
    check("...and is never delivered as a typed line", h.lines, [])

with Harness() as h:
    h.type("hello\x12world\r")
    check("ctrl-R mid-line still fires the action", h.panics, ["hit"])
    check("...without corrupting the line being typed around it",
          h.lines, ["helloworld"])

# -- screen_app.py: Textual's own dispatch, priority=True beats a competing
# widget-level binding for the same key ---------------------------------


async def _split_mode_tests() -> None:
    from vori.screen_app import SplitApp, WorkerPane

    # 1) The realistic reproduction: focus sitting inside an ordinary panel's
    # own input box (exactly "no usable input line" — the box that has focus
    # is not the one that gets you out) — the key still reaches the app.
    m1 = manager({"auth": "running", "tests": "running"})
    m1.request_panel("auth")
    m1.request_panel("tests")
    app1 = SplitApp(m1)
    async with app1.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        say_boxes = app1.query("#say")
        app1.set_focus(say_boxes.first())
        await pilot.pause()
        check("a worker pane's own input box has focus before the key",
              app1.focused is not None and app1.focused.id == "say", True)
        await pilot.press("ctrl+r")
        await pilot.pause()
        check("ctrl-r reaches the escape hatch with a panel input focused — "
              "hide_all would have kept both panels, this forgets them",
              len(m1.panels), 0)
        check("the split app exits", app1.is_running, False)

    # 2) The rigorous version: a widget that would WIN the key for itself if
    # priority didn't put the App ahead of it. If this ever fires, the App
    # binding lost the race — proves priority=True is load-bearing, not
    # incidental (Input itself never claims ctrl+r, so test 1 above would
    # pass even without priority; this one would not).
    class DecoyPane(WorkerPane):
        BINDINGS = [TBinding("ctrl+r", "decoy", "decoy", priority=False)]

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.decoyed = False

        def action_decoy(self) -> None:
            self.decoyed = True

    m2 = manager({"x": "running"})
    m2.request_panel("x")
    app2 = SplitApp(m2)
    async with app2.run_test(size=(160, 40)) as pilot:
        workers = app2.query_one("#workers")
        for pane in list(workers.query(WorkerPane)):
            pane.remove()
        await pilot.pause()
        panel = next(iter(m2.panels.values()))
        decoy = DecoyPane(m2, panel)
        await workers.mount(decoy)
        await pilot.pause()
        app2.set_focus(decoy.query_one("#say"))
        await pilot.pause()
        check("focus lands in the decoy's own input box",
              app2.focused is not None and app2.focused.id == "say", True)
        await pilot.press("ctrl+r")
        await pilot.pause()
        check("a focused widget's OWN binding for the same key never fires "
              "— the App's priority=True binding wins the race",
              decoy.decoyed, False)
        check("...and the real escape hatch still ran to completion",
              len(m2.panels), 0)

    # 3) Nothing to reset: pressing it is a harmless redraw, not destructive.
    m3 = manager({})
    app3 = SplitApp(m3)
    async with app3.run_test(size=(160, 40)) as pilot:
        await pilot.press("ctrl+r")
        await pilot.pause()
        check("pressing it with no panels open raises nothing and just "
              "exits cleanly", app3.is_running, False)


asyncio.run(_split_mode_tests())

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
