"""Auto-start on laptop open — owned explicitly, and off by default.

Proposal §1, with both marked calls settled: the agent wakes into
NAMED-ONLY (the mic listens for its name and discards everything else — the
same state `/mute` enters, so there is exactly one deaf-but-wakeable state in
the system, not two), and sleep/wake behaves identically to login — the
process simply stays resident and the device watcher re-acquires audio, so
lid-open needs no second code path here at all.

Off by default on a fresh install: auto-start is a choice, not a surprise —
nothing here runs unless `vori autostart enable` was typed. Disable removes
the entry entirely (the uninstall story from the packaging checklist), never
leaves it present-but-unloaded.

**What the OS does with that intention is the platform seam's**
(`Autostart`, design §1.2): a launchd user agent on macOS, a Run key on
Windows, a `.desktop` entry on Linux. This module is the part that is the
same everywhere — the decision to auto-start, the command to auto-start,
and the sentence the user reads back. It knows nothing about plists.

The command points at THIS interpreter (`sys.executable -m vori --mute`),
not at whatever `vori` is on the start-up environment's PATH, and it is
resolved at enable time rather than at boot: a start-up environment is
bare, and resolving the binary when the user asks is what makes the entry
survive it. The cost is honest — re-enabling after moving the virtualenv
is required, and `status` says so when the recorded interpreter has
vanished.
"""

from __future__ import annotations

import sys

from .capability import is_absent, reason_of
from .platform import select as platform_select
from .platform import services as platform_services


def default_command() -> list[str]:
    """What the start-up entry runs.

    `--mute` is the whole of proposal §1's call #1: the session comes up
    named-only, with models loaded and the greeting pre-composed, waiting
    silently for its name.

    `-m vori` under `sys.executable` rather than a `vori` console script,
    so the virtualenv alone is enough and nothing depends on a PATH the
    start-up environment does not have. Which command a *packaged* install
    should use is onboarding's to decide (design §11); until it does, this
    is it.
    """
    return [sys.executable, "-m", "vori", "--mute"]


def _impl():
    return platform_select.use(platform_services.AUTOSTART)


def _where(impl) -> str:
    """The implementation's human location, for the "on" line — the plist
    path on macOS, a registry key on Windows. Optional: an implementation
    with nothing useful to point at simply omits it."""
    fn = getattr(impl, "where", None)
    return fn() if fn is not None else ""


def _unavailable(impl) -> str:
    return (f"auto-start: unavailable on this machine — {reason_of(impl)}")


# `disable()` and `status()` below still say "launch agent". That is the
# one piece of macOS left above the seam, and it is copy rather than
# behaviour — left alone deliberately, so this move alters nothing a user
# reads. Generalising it belongs with T2.3, the commit that first gives
# the words a target they would be wrong about.


def enable(workdir: str | None = None) -> str:
    impl = _impl()
    if is_absent(impl):
        return _unavailable(impl)
    status = impl.enable(default_command(), workdir)
    loaded = ("and running" if status.loaded
              else f"({status.broken_reason} — it will still start at next "
                   f"login)")
    return (f"auto-start on: Ginu will open named-only at login {loaded}. "
            f"\"hey Ginu\" wakes it; ginu autostart disable removes this.")


def disable() -> str:
    impl = _impl()
    if is_absent(impl):
        return _unavailable(impl)
    # Asked before, because "removed" and "there was nothing to remove" are
    # the same end state and only the caller's report distinguishes them.
    was_enabled = impl.status().enabled
    status = impl.disable()
    if status.broken_reason:
        return status.broken_reason
    if not was_enabled:
        return "auto-start was not enabled — nothing to remove."
    return "auto-start off — the launch agent is removed."


def status() -> str:
    """One honest line — what `vori doctor` will fold in later."""
    impl = _impl()
    if is_absent(impl):
        return _unavailable(impl)
    st = impl.status()
    if st.broken_reason:
        return f"auto-start: {st.broken_reason}"
    if not st.enabled:
        return "auto-start: off (no launch agent installed)"
    loaded = "loaded" if st.loaded else "installed, loads at next login"
    where = _where(impl)
    return (f"auto-start: on ({loaded}) — wakes named-only"
            + (f"; {where}" if where else ""))
