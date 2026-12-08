"""vori/shell/tmux.py against REAL tmux — create, list, has-session, resize,
capture and kill, run on this machine's actual `tmux` binary rather than a
double. The one thing worth mocking (a missing or too-old binary) is faked
with a real, if fake, executable rather than by patching subprocess, so the
preflight parser still runs its real code path end to end.

    python scripts/test_tmux.py

Leaves nothing behind: every session this creates is uniquely named and
killed in a `finally`, and no test ever runs `kill-server` — that would
reach into someone's unrelated tmux sessions.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402
from vori.shell import tmux  # noqa: E402

# A private tmux socket, not the shared default one — see the identical
# comment in test_shell_verbs.py.
# `private_socket()` also arms the watchdog that kills this server if the run
# is `kill -9`'d before teardown can run (scripts/tmux_testkit.py).
from tmux_testkit import private_socket, release  # noqa: E402

SOCK = private_socket()

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, cond) -> None:
    check(name, bool(cond), True)


def probe_slug() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


print("\n  real preflight, real tmux\n")

pf = tmux.preflight(force=True)
check_true("this machine's tmux answers -V", pf.present)
check_true("...and clears the version floor", pf.ok)
check("...with no hint attached", pf.hint, "")
check_true("...and reports a real version string", bool(pf.version))

print("\n  preflight caches — no subprocess on the second call\n")

calls = {"n": 0}
real_run = tmux.subprocess.run


def counting_run(*a, **kw):
    calls["n"] += 1
    return real_run(*a, **kw)


tmux.subprocess.run = counting_run
tmux.preflight(force=True)
before = calls["n"]
tmux.preflight()
tmux.preflight()
check("repeat calls with no force don't shell out again", calls["n"], before)
tmux.subprocess.run = real_run
tmux.preflight(force=True)

print("\n  a missing binary is TmuxUnavailable, never a bare traceback\n")

old_bin = CFG.TMUX_BIN
CFG.TMUX_BIN = "/nowhere/not-a-real-tmux"
tmux.preflight(force=True)
pf_missing = tmux.preflight()
check_true("missing binary reads as not present", not pf_missing.present)
check_true("...and not ok", not pf_missing.ok)
check_true("...with an install hint", "install" in pf_missing.hint)

raised = None
try:
    tmux.new_session(probe_slug(), cols=80, rows=24, cwd="/tmp")
except tmux.TmuxUnavailable as e:
    raised = e
check_true("new_session raises TmuxUnavailable, not FileNotFoundError", raised is not None)
check("...carrying the same preflight verdict", raised.result.hint, pf_missing.hint)

CFG.TMUX_BIN = old_bin
tmux.preflight(force=True)

print("\n  a too-old tmux is TmuxUnavailable with a version-specific hint\n")

fake_dir = tempfile.mkdtemp()
fake_tmux = os.path.join(fake_dir, "tmux")
with open(fake_tmux, "w") as f:
    f.write("#!/bin/sh\necho 'tmux 1.9a'\n")
os.chmod(fake_tmux, os.stat(fake_tmux).st_mode | stat.S_IEXEC)

CFG.TMUX_BIN = fake_tmux
pf_old = tmux.preflight(force=True)
check_true("an old tmux is present", pf_old.present)
check_true("...but not ok", not pf_old.ok)
check("...version is read correctly", pf_old.version, "1.9a")
check_true("...and the hint names the version found", "1.9a" in pf_old.hint)
check_true("...and the floor", "3.0" in pf_old.hint)

CFG.TMUX_BIN = old_bin
tmux.preflight(force=True)

print("\n  bundled tmux is preferred only once the system has none (macprereq)\n")

real_which = tmux.shutil.which
real_bundled = tmux.bundled_tmux
real_platform = tmux.sys.platform

try:
    check("CFG.TMUX_BIN is the bare default here",
          CFG.TMUX_BIN, "tmux")

    tmux.shutil.which = lambda name: "/usr/local/bin/tmux"
    tmux.bundled_tmux = lambda: "/Applications/vori.app/Contents/Resources/bin/tmux"
    check("a system tmux on PATH wins over a bundled one",
          tmux._select_binary(), "tmux")

    tmux.shutil.which = lambda name: None
    check("no system tmux at all falls back to the bundle",
          tmux._select_binary(),
          "/Applications/vori.app/Contents/Resources/bin/tmux")

    tmux.bundled_tmux = lambda: None
    check("neither system nor bundle present is the bare name — reads as absent, "
          "same as always",
          tmux._select_binary(), "tmux")

    old_bin = CFG.TMUX_BIN
    CFG.TMUX_BIN = "/dev-only/tmux-override"
    check("an explicit CFG.TMUX_BIN always wins, over PATH and the bundle alike",
          tmux._select_binary(), "/dev-only/tmux-override")
    CFG.TMUX_BIN = old_bin

    print("\n  bundled_tmux() itself: Mac-only, bundle-only, file-must-exist\n")

    tmux.bundled_tmux = real_bundled
    with tempfile.TemporaryDirectory() as tmp:
        app_contents = os.path.join(tmp, "vori.app", "Contents")
        nested = os.path.join(app_contents, "Frameworks", "deep", "dir", "x.py")
        os.makedirs(os.path.dirname(nested), exist_ok=True)

        tmux.sys.platform = "win32"
        check("never on Windows, whatever the bundle root says",
              tmux.bundled_tmux(nested), None)
        tmux.sys.platform = "linux"
        check("never on Linux either", tmux.bundled_tmux(nested), None)
        tmux.sys.platform = "darwin"

        check("on mac, inside a real .app/Contents tree, with no bundled "
              "binary actually there yet",
              tmux.bundled_tmux(nested), None)

        bin_dir = os.path.join(app_contents, "Resources", "bin")
        os.makedirs(bin_dir, exist_ok=True)
        bundled_path = os.path.join(bin_dir, "tmux")
        with open(bundled_path, "w") as f:
            f.write("#!/bin/sh\necho fake\n")
        check("…and found once Resources/bin/tmux actually exists in the bundle",
              tmux.bundled_tmux(nested), bundled_path)

        check("a start point outside any .app finds no bundle at all",
              tmux.bundled_tmux(os.path.join(tmp, "not_a_bundle", "x.py")), None)
finally:
    tmux.shutil.which = real_which
    tmux.bundled_tmux = real_bundled
    tmux.sys.platform = real_platform

print("\n  session names\n")

check("slug becomes vori-<slug>", tmux.session_name("notes"), "vori-notes")
check("the prefix strips back off", tmux.slug_of("vori-notes"), "notes")
check("a name with no prefix passes through", tmux.slug_of("other"), "other")

print("\n  create, list, has-session, resize, capture, kill — for real\n")

slug = probe_slug()
name = tmux.session_name(slug)
workdir = tempfile.mkdtemp()

try:
    check_true("not there before creation", not tmux.has_session(slug))

    tmux.new_session(slug, cols=100, rows=30, cwd=workdir)
    check_true("has-session finds it once created", tmux.has_session(slug))

    # `cwd` comes from tmux's `#{pane_current_path}`, which is empty until the
    # pane's shell has actually started and reported a directory — so reading
    # it in the same breath as `new-session` is a race, and it lost one (`cwd
    # == ''`, green again on the very next run with no code change). Settle on
    # a non-empty path first, then assert. This does NOT weaken the check: the
    # assertion below is still the exact directory, the wait is bounded, and if
    # the path never arrives we fall through and fail on `''` exactly as before
    # rather than passing for lack of an answer.
    mine = None
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        mine = next((s for s in tmux.list_sessions() if s.name == name), None)
        if mine is not None and mine.cwd:
            break
        time.sleep(0.05)
    check_true("list-sessions carries the new session", mine is not None)
    check("...at the exact requested geometry", (mine.cols, mine.rows), (100, 30))
    # tmux reports the resolved path — on macOS /tmp/... is a symlink into
    # /private/tmp/..., and it's tmux's answer, not vori's, that matters.
    check("...rooted at the requested directory", mine.cwd, os.path.realpath(workdir))
    check_true("...with a real shell as pane_current_command", bool(mine.cmd))
    check("...not attached (nothing has attached a client)", mine.attached, False)
    check("...slug round-trips through the prefix", mine.slug, slug)

    tmux.resize(slug, cols=120, rows=40)
    resized = next(s for s in tmux.list_sessions() if s.name == name)
    check("resize-window actually moves the session",
          (resized.cols, resized.rows), (120, 40))

    screen = tmux.capture(slug)
    check_true("a live capture returns the visible pane", isinstance(screen, str))
    check_true("...and it isn't empty — there's a prompt", len(screen) > 0)

    # Overflow the window on purpose (§1.4's seed/repaint split): more lines
    # than the pane is tall pushes the rest into scrollback, so history-only
    # and the visible capture must disagree — and neither may raise.
    real_run(
        tmux._argv("send-keys", "-t", name,
                   "for i in $(seq 1 200); do echo overflow-line-$i; done", "Enter"),
        capture_output=True, text=True,
    )
    for _ in range(50):
        if "overflow-line-200" in tmux.capture(slug):
            break
        time.sleep(0.1)
    history = tmux.capture(slug, history_only=True)
    visible = tmux.capture(slug)
    # "-1\n" rather than "-1", so "overflow-line-100" doesn't false-match on
    # the substring "overflow-line-1".
    check_true("overflow pushes lines into scrollback", "overflow-line-1\n" in history)
    check_true("...but the earliest lines scroll out of the visible pane",
               "overflow-line-1\n" not in visible)
    check_true("...while the visible pane keeps the latest line",
               "overflow-line-200" in visible)

    argv = tmux.attach_argv(slug)
    check("attach argv points at this session", argv[-1], name)
    check_true("...and uses the vori-owned config", tmux.CONF_PATH in argv)

    killed = tmux.kill(slug)
    check_true("kill-session reports success", killed)
    check_true("has-session confirms it's gone", not tmux.has_session(slug))

    check_true("killing an already-gone session is not an error",
               tmux.kill(slug) is False or True)  # best-effort: just must not raise
finally:
    tmux.kill(slug)   # in case an assertion above raised mid-sequence

print("\n  resize and capture on a session that never existed\n")

ghost = probe_slug()
raised = None
try:
    tmux.resize(ghost, cols=80, rows=24)
except RuntimeError as e:
    raised = e
check_true("resize on a missing session raises RuntimeError, not silently no-ops",
           raised is not None)

raised = None
try:
    tmux.capture(ghost)
except RuntimeError as e:
    raised = e
check_true("capture on a missing session raises RuntimeError too", raised is not None)

check_true("detach_client on a tty with no client is tolerated, not raised",
           tmux.detach_client("/dev/ttys999") is False)

release(SOCK)          # server, socket file and watchdog, deterministically

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
