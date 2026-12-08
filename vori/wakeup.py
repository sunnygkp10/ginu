"""Noticing that the machine slept.

The scenario this exists for: you are mid-conversation, you close the lid,
you come back an hour later and expect to carry straight on — with whatever
was running in the background still running. Before this, nothing in the
process knew the machine had ever stopped. The CLI child survived (suspended,
not killed) but its network connection did not, so the first turn after
waking hung instead of failing; every elapsed-time reading had three hours
dumped into it at once; and any background worker was sitting behind a dead
socket with nobody to tell it so.

Two halves, deliberately separated the way `watchdog.py` separates them:

**The decision** — `SleepDetector`, pure logic on a clock it is handed, so
it can be driven from a test with no threads and no lid to close.

**The mechanism** — a `SleepWatcher`: something that runs and calls back
with "the machine slept, for about this long". This is a *platform
interface* in the sense `docs/rewrite-notes.md` means it: the capability is
"tell me the machine stopped and how long for", never the mechanism.
`DivergenceWatcher` is implementation #1 and happens to be portable;
a `DarwinWakeWatcher` on NSWorkspace's `didWakeNotification` would be
implementation #2 and nothing above the seam would change.

## Why the portable one is #1 and not the fallback

The obvious macOS answer is `NSWorkspace.sharedWorkspace().
notificationCenter().addObserver_...didWakeNotification`. Two things
against it, and they are the same two that already made `devices.py` poll
CoreAudio rather than register a listener:

1. **pyobjc is not a dependency** (checked against `pyproject.toml`, and
   `import AppKit` fails in this venv). It is a large one to add for a
   single boolean.
2. **A notification has to be serviced on a run loop**, and this process
   does not have one. Giving it a dedicated NSRunLoop thread is possible
   but it is real machinery, and `devices.py` already recorded that the
   trade was not worth taking for a signal available by sampling.

So this samples. The seam stays, because the day pyobjc arrives for some
other reason, the notification is strictly better: it is exact, immediate,
and cannot be confused with the thing below.

## What sampling can be wrong about

The detector watches for time that went unaccounted for between two
samples. Two clocks are read because only one of them is guaranteed to
show the gap, and which one depends on the platform:

- If the monotonic clock is suspended with the machine (macOS, Linux), the
  wall clock shows the gap and monotonic shows almost nothing.
- If the monotonic clock keeps counting through suspend (Windows modern
  standby), both show it — the sampling thread's own wait overran.

Taking the larger of the two catches both. The cost of that is that a large
FORWARD step of the wall clock — an NTP correction on a machine whose clock
was badly wrong — has the same signature as a sleep on the platforms where
monotonic stops, and there is no way to tell them apart without asking the
OS. That is accepted on purpose: a false wake costs one bridge restart and
one honest line of report, a missed wake costs a session that looks fine
and is not. When the two errors are that asymmetric you take the cheap one.

Backwards wall-clock steps are ignored outright — they are never a sleep.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

from . import clock
from .config import CFG

__all__ = [
    "SleepDetector", "SleepWatcher", "DivergenceWatcher", "watcher",
    "SLEEP_RESUME_NOTE", "sleep_resume_note", "describe",
    "interrupted_resume_note", "INTERRUPTED_HOW",
]


def describe(seconds: float) -> str:
    """A slept-for figure as it should be said aloud, not printed."""
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{int(seconds)} seconds"
    minutes = seconds / 60
    if minutes < 90:
        return f"{int(round(minutes))} minutes"
    hours = minutes / 60
    if hours < 24:
        whole = int(hours)
        rest = int(round((hours - whole) * 60))
        if rest >= 55:
            whole, rest = whole + 1, 0
        if rest < 5:
            return f"{whole} hour{'s' if whole != 1 else ''}"
        return f"{whole}h{rest:02d}"
    days = hours / 24
    return f"{days:.1f} days"


@dataclass
class SleepDetector:
    """Decides, per sample, whether the machine stopped between two of them.

    Handed both clocks rather than reading them, so a test can move time by
    hours without waiting for any. `interval` is what the sampler *asked*
    to wait; anything meaningfully beyond that on either clock is time this
    process did not get.
    """

    interval: float = 5.0
    # Below this, it was scheduling jitter, a garbage collection pause, a
    # model load holding the GIL, or a laptop that dozed for a moment and
    # came straight back — none of which need a bridge restart. A minute is
    # far above anything the process does to itself and far below any lid
    # close worth recovering from.
    threshold: float = 60.0

    # DarkWake guard. macOS wakes for a few seconds at a time (Power Nap,
    # network keepalives) without the user being back; each wake looks like
    # a lid-open to this detector, and recovering on each restarts the
    # bridge into a machine that is about to sleep again. So a gap is held,
    # not reported, until the machine has stayed awake: at least this many
    # consecutive in-budget ticks AND at least this many seconds of them.
    # A further gap while holding resets the count and adds to the total.
    confirm_ticks: int = 4
    min_awake_s: float = 20.0

    _last_mono: float = field(default=0.0, init=False)
    _last_wall: float = field(default=0.0, init=False)
    _primed: bool = field(default=False, init=False)
    _pending: float = field(default=0.0, init=False)
    _normal: int = field(default=0, init=False)

    def prime(self, mono: float, wall: float) -> None:
        """Take the first reading. Nothing before this can be a gap.

        Also drops any gap being held: priming is "start counting from
        here", used after a recovery that already dealt with it.
        """
        self._last_mono, self._last_wall = mono, wall
        self._primed = True
        self._pending = 0.0
        self._normal = 0

    def tick(self, mono: float, wall: float) -> float:
        """Seconds the machine appears to have been away, or 0.0.

        A gap is held until `confirm_ticks` consecutive normal ticks (and
        `min_awake_s` of them) prove the machine is really back; gaps seen
        meanwhile are summed, so the report is the true total across a
        DarkWake storm. Always advances its own anchors — a gap is reported
        exactly once, never re-reported on the next tick.
        """
        if not self._primed:
            self.prime(mono, wall)
            return 0.0
        mono_gap = (mono - self._last_mono) - self.interval
        wall_gap = (wall - self._last_wall) - self.interval
        self._last_mono, self._last_wall = mono, wall
        # max, not min: see the module docstring. Only one of the two is
        # guaranteed to see it, and which one is a platform detail.
        gap = max(mono_gap, wall_gap)
        if gap >= self.threshold:
            self._pending += gap
            self._normal = 0
            return 0.0
        if not self._pending:
            return 0.0
        self._normal += 1
        if (self._normal < self.confirm_ticks
                or self._normal * self.interval < self.min_awake_s):
            return 0.0
        total, self._pending, self._normal = self._pending, 0.0, 0
        return total


class SleepWatcher:
    """The platform interface: run, and call back when the machine woke.

    The whole contract is `on_wake(slept_seconds)`, called once per wake,
    on a background thread, with a best-effort duration. Implementations
    may be exact (an OS notification) or approximate (this one). Nothing
    above the seam is allowed to care which.
    """

    #: False when this implementation cannot run here at all.
    available: bool = False

    def start(self) -> None:      # pragma: no cover - interface
        raise NotImplementedError

    def stop(self) -> None:       # pragma: no cover - interface
        raise NotImplementedError


class DivergenceWatcher(SleepWatcher):
    """Implementation #1: sample both clocks and notice the missing time.

    Portable, dependency-free, and correct on any platform whichever way its
    monotonic clock treats suspend. See the module docstring for what it can
    be wrong about.
    """

    available = True

    def __init__(self, on_wake: Callable[[float], None],
                 interval: float | None = None,
                 threshold: float | None = None,
                 confirm_ticks: int | None = None,
                 min_awake_s: float | None = None) -> None:
        self._on_wake = on_wake
        self.interval = (CFG.WAKE_POLL_S if interval is None else interval)
        self.detector = SleepDetector(
            interval=self.interval,
            threshold=(CFG.WAKE_MIN_SLEEP_S if threshold is None
                       else threshold),
            **({} if confirm_ticks is None else {"confirm_ticks": confirm_ticks}),
            **({} if min_awake_s is None else {"min_awake_s": min_awake_s}),
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.detector.prime(clock.now(), clock.wall())
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="wake-watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        from . import ui

        while not self._stop.wait(self.interval):
            try:
                slept = self.detector.tick(clock.now(), clock.wall())
            except Exception:
                continue
            if not slept:
                continue
            try:
                self._on_wake(slept)
            except Exception as e:
                # Recovery failing must never take the watcher down with it,
                # or the next sleep goes unnoticed as well.
                ui.event("error", f"[wake] recovery failed: {e}", ui.DEBUG)
            finally:
                # Recovery is slow on purpose — a CLI respawn and a room
                # re-measure — and this thread is inside it, not sampling.
                # Without re-priming, that dead time is itself unaccounted
                # for and a long recovery detects its own wake all over
                # again. Set after, not before, and in `finally` so a
                # recovery that raised does not leave the loop armed.
                self.detector.prime(clock.now(), clock.wall())


def watcher(on_wake: Callable[[float], None]) -> SleepWatcher | None:
    """The best available implementation for this machine, or None.

    One place to add a platform, and the only place that is allowed to know
    there is more than one.
    """
    if not CFG.WAKE_WATCH:
        return None
    w = DivergenceWatcher(on_wake)
    return w if w.available else None


# -- what a resumed worker is told --------------------------------------------
#
# This is the judgement in the whole feature, and it is worth stating plainly:
# removing the human from the loop must not mean removing the check.
#
# A worker resumed from its transcript picks up as though its last tool call
# had just returned normally. If it was suspended mid-write, the transcript
# can show the call issued and never completed — so the model's belief about
# what is on disk and what is actually on disk can disagree, in the direction
# that makes it re-apply an edit it already made. That is a silent corruption,
# and it is not detectable afterwards without reading the diff.
#
# One extra turn fixes it. The worker is told, in words, that it was
# interrupted by a machine sleep and that it must reconcile its worktree with
# its own beliefs BEFORE it touches anything. The cost is one cheap turn per
# worker; the alternative is a duplicated edit nobody sees.

_SLEEP_RESUME = """\
[interrupted: this machine went to sleep for about {slept} and your process \
was suspended part-way through what you were doing. You were not stopped \
cleanly — your transcript may show a tool call that was issued but never \
actually completed, so what you believe is on disk and what IS on disk can \
disagree.

Before you continue, reconcile the two. Run `git status` and `git diff` in \
your worktree, and read back any file your last few actions claim to have \
changed. Do not re-apply an edit without reading the file first: the most \
likely damage here is applying the same change twice.

Then say ONE line about what you found — either the disk matches what you \
expected and you are carrying on, or it does not and here is what you are \
redoing — and carry on with the task from there. Do not restart the task, \
and do not ask me whether to continue; you already have that answer.]"""

_SLEEP_RESUME_PERMISSION = """

You were also parked waiting for permission to {obj} when the machine slept. \
That request died with the connection — it was never granted and never \
denied. If you still need to do it, do it again and it will be asked \
properly this time."""

_INTERRUPTED_RESUME = """\
[interrupted: Ginu was {how} about {ago} ago while you were mid-task. \
{harvest}Your transcript may show a tool call that was issued but never \
actually completed, so what you believe is on disk and what IS on disk can \
disagree.

Before you continue, reconcile the two. Run `git status` and `git diff` in \
your worktree, and read back any file your last few actions claim to have \
changed. Do not re-apply an edit without reading the file first: the most \
likely damage here is applying the same change twice.

Then say ONE line about what you found — either the disk matches what you \
expected and you are carrying on, or it does not and here is what you are \
redoing — and carry on with the task from there. Do not restart the task, \
and do not ask me whether to continue; you already have that answer.]"""

#: cause (`TaskRecord.interrupted_by`) -> the verb the note uses.
INTERRUPTED_HOW = {"shutdown": "quit", "crash": "killed", "reboot": "rebooted"}


def interrupted_resume_note(cause: str, ago: float, harvest_note: str = "",
                            permission: str = "") -> str:
    """The turn a lane gets when vori comes back up and finds it interrupted.

    The sleep note with the first sentence changed. Same judgement, same
    reason: a resumed transcript believes its last tool call returned.
    """
    note = _INTERRUPTED_RESUME.format(
        how=INTERRUPTED_HOW.get(cause, "killed"), ago=describe(ago),
        harvest=(f"Your uncommitted work was committed for you as "
                 f"\"{harvest_note}\". " if harvest_note else ""))
    if permission:
        note += _SLEEP_RESUME_PERMISSION.format(obj=permission)
    return note


#: The unparameterised text, for anything that only wants to recognise it.
SLEEP_RESUME_NOTE = _SLEEP_RESUME


def sleep_resume_note(slept: float, permission: str = "") -> str:
    """The turn a worker gets on resume. Never silent, never a bare 'continue'."""
    note = _SLEEP_RESUME.format(slept=describe(slept))
    if permission:
        note += _SLEEP_RESUME_PERMISSION.format(obj=permission)
    return note
