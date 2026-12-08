"""Windows-safety of scripts/tmux_testkit.py's platform-facing surface:
`socket_dir()` and `sweep()` where there is no `os.getuid` and/or no tmux
binary at all.

Deliberately starts no real tmux server — every other tmux_testkit test
(test_shell_manager.py, test_shell_registry.py, test_shell_verbs.py,
test_tmux.py, test_tmux_leak.py) does that and so cannot run without tmux;
this file is what proves the *absence* of tmux is handled, so it has to be
able to run on a box that has none. It uses `sys.platform`-monkeypatch-style
faking (`del os.getuid`, `shutil.which` patched to return `None`) rather
than claiming to have run on real Windows — the same discipline
test_platform_windows.py and test_platform_linux.py already use for the
platform seam.

    python scripts/test_tmux_testkit_platform.py
"""
from __future__ import annotations

import getpass
import importlib
import os
import pathlib
import sys
import tempfile

SCRIPTS = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS.parent))
sys.path.insert(0, str(SCRIPTS))

import tmux_testkit as kit  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


# ---------------------------------------------------------------------------
# socket_dir() without os.getuid (the actual Windows AttributeError site)
# ---------------------------------------------------------------------------

print("\n  socket_dir() with no os.getuid\n")

_had_getuid = hasattr(os, "getuid")
_orig_getuid = getattr(os, "getuid", None)
if _had_getuid:
    del os.getuid
try:
    d = kit.socket_dir()
    raised = None
except Exception as e:  # the exact regression: AttributeError from os.getuid()
    d = None
    raised = e
finally:
    if _had_getuid:
        os.getuid = _orig_getuid

check("socket_dir() does not raise when os.getuid is absent", raised is None,
      f"raised {type(raised).__name__}: {raised}" if raised else "")
if d is not None:
    check("falls back to getpass.getuser(), not a hard-coded name",
          d.name == f"tmux-{getpass.getuser()}", f"got {d.name!r}")
    check("falls back to tempfile.gettempdir(), not a hard-coded path",
          d.parent == pathlib.Path(tempfile.gettempdir()), f"got {d.parent}")

print("\n  socket_dir() with os.getuid present (unchanged POSIX behaviour)\n")

if _had_getuid:
    d2 = kit.socket_dir()
    check("still keys off os.getuid() when it exists",
          d2.name == f"tmux-{os.getuid()}", f"got {d2.name!r}")
else:
    print("  (skipped — this interpreter has no os.getuid to begin with)")


# ---------------------------------------------------------------------------
# tmux_available() / sweep() with no tmux binary
# ---------------------------------------------------------------------------

print("\n  tmux_available() and sweep() with no tmux on PATH\n")

_orig_which = kit.shutil.which
kit.shutil.which = lambda name: None
try:
    check("tmux_available() is False when CFG.TMUX_BIN resolves to nothing",
          kit.tmux_available() is False)

    _dir_calls = []
    _orig_socket_dir = kit.socket_dir
    kit.socket_dir = lambda: (_dir_calls.append(1) or _orig_socket_dir())
    try:
        taken = kit.sweep(verbose=False)
    finally:
        kit.socket_dir = _orig_socket_dir
    check("sweep() returns [] rather than raising when tmux is absent",
          taken == [], f"got {taken!r}")
    check("sweep() never calls socket_dir() once it knows there's no tmux",
          _dir_calls == [], f"socket_dir() called {len(_dir_calls)} time(s)")

    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        kit.sweep(verbose=True)
    printed = buf.getvalue()
    check("sweep(verbose=True) says explicitly that there's nothing to sweep",
          "nothing to sweep" in printed, f"printed: {printed!r}")
finally:
    kit.shutil.which = _orig_which

# Not hard-coded True: this file has to pass on a box with no real tmux
# either (that is the whole point of it), so the honest check is that
# restoring shutil.which restores tmux_available()'s real-world answer.
check("tmux_available() goes back to answering the real PATH once restored",
      kit.tmux_available() == (kit.shutil.which(kit.CFG.TMUX_BIN) is not None))


# ---------------------------------------------------------------------------
# run_offline_tests.py's SKIP list follows tmux_available(), not a guess
# ---------------------------------------------------------------------------

print("\n  run_offline_tests.py SKIP list vs tmux_available()\n")

TMUX_TESTS = {
    "test_shell_manager.py", "test_shell_registry.py", "test_shell_verbs.py",
    "test_tmux.py", "test_tmux_leak.py",
}


def _load_run_offline_tests(*, tmux_present: bool):
    orig = kit.tmux_available
    kit.tmux_available = lambda: tmux_present
    try:
        if "run_offline_tests" in sys.modules:
            return importlib.reload(sys.modules["run_offline_tests"])
        return importlib.import_module("run_offline_tests")
    finally:
        kit.tmux_available = orig


mod_present = _load_run_offline_tests(tmux_present=True)
check("no tmux-server tests are skipped when tmux_available() is True",
      not (TMUX_TESTS & mod_present.SKIP.keys()),
      f"unexpectedly skipped: {TMUX_TESTS & mod_present.SKIP.keys()}")

mod_absent = _load_run_offline_tests(tmux_present=False)
check("all five tmux-server tests are skipped when tmux_available() is False",
      TMUX_TESTS <= mod_absent.SKIP.keys(),
      f"missing: {TMUX_TESTS - mod_absent.SKIP.keys()}")
check("each skip reason names why (no tmux on PATH), not a bare platform guess",
      all("tmux" in mod_absent.SKIP.get(name, "").lower() for name in TMUX_TESTS))
check("the hardware/interactive SKIP entries are untouched by the tmux check",
      {"test_barge_in.py", "test_aec.py", "test_wall_replay.py"} <=
      mod_absent.SKIP.keys())

# Leave the module in the state the rest of this process would expect.
_load_run_offline_tests(tmux_present=kit.tmux_available())


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
