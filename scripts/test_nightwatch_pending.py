#!/usr/bin/env python3
"""The pending readback (Part A).

`nightwatch.report()` parks its line in `~/.vori/nightwatch/pending.md`
whenever the session socket is unreachable — the outage the watcher exists
to survive — and until this nothing had ever read that file back. Every
notice raised during every vori outage since the watcher was built was
written down and never read.

What is pinned here is behaviour at the boundary, not the call graph: given
a file with a stale line, an overtaken line, a still-current line and a
duplicate, what reaches the outbound queue, and what is left on disk.

Run:  python scripts/test_nightwatch_pending.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-nw-pending-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import clock, nightwatch as nw, outbound, session as session_mod  # noqa: E402
from vori import tasks as taskmod  # noqa: E402
from vori.config import CFG  # noqa: E402

CFG.INCOGNITO = True

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class _Pool:
    def __init__(self, store) -> None:
        self.store = store


def _session():
    """A VoiceSession without its heavy audio-wired __init__ — the readback
    only ever touches `_pool`, `_outbound` and `_log`."""
    s = object.__new__(session_mod.VoiceSession)
    s._outbound = outbound.OutboundQueue()
    s._pool = _Pool(taskmod.TaskStore())
    s._log = lambda *a, **k: None
    return s


def _park(label: str, text: str, ago_s: float = 0.0) -> None:
    """Append one line exactly the way the watcher does, backdated."""
    path = nw.pending_path()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S",
                          time.localtime(time.time() - ago_s))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as fh:
        fh.write(f"- {stamp} — [{label}] {text}\n")


def _record(label: str, **fields) -> None:
    store = taskmod.TaskStore()
    rec = taskmod.TaskRecord(label=label, prompt="p")
    for k, v in fields.items():
        setattr(rec, k, v)
    store.save(rec)


DAY = 24 * 3600.0

# ---------------------------------------------------------------------------
print("\n\033[1m1. ageing: stale out, overtaken out, current in\033[0m")

_record("mergedone", status=taskmod.FINISHED, done_at=clock.wall() - 100)
_record("stillstuck", status=taskmod.RUNNING)
_record("failedquiet", status=taskmod.FAILED)          # closed, nobody looked

_park("ancient", "an orphan nobody will ever care about again", ago_s=4 * DAY)
_park("mergedone", "the 'mergedone' task finished and never landed", ago_s=3600)
_park("failedquiet", "the 'failedquiet' task failed", ago_s=1800)
_park("stillstuck", "no progress for 40m — worth checking on", ago_s=900)

sess = _session()
sess._read_nightwatch_pending()
items = sess._outbound.snapshot()
check("exactly one outbound item, however many lines were parked", len(items), 1)
text = items[0].text if items else ""
check("the still-live task is named", "stillstuck" in text)
check("a closed task the janitor already proved merged is NOT named",
      "mergedone" in text, False)
check("a closed task NOBODY has looked at is still named — silence is not "
      "the same as dealt with", "failedquiet" in text)
check("a four-day-old line is dropped", "ancient" in text, False)
check("...and the drop is counted, not hidden", "2 older or overtaken" in text,
      True)
check("it says how many were parked in total", "parked 4 notices" in text)
check("it points at the consumed spool so nothing is unrecoverable",
      ".read" in text)
check("pending.md is consumed, not left to be read twice",
      os.path.exists(nw.pending_path()), False)
check("delivered through the model, not read verbatim", items[0].via_model, True)
check("...as a REPORT, tagged as the watcher's",
      (items[0].source, items[0].tag), (outbound.REPORT, "nightwatch:pending"))
check("...and it cannot expire before the first turn", items[0].expires_at,
      float("inf"))

# ---------------------------------------------------------------------------
print("\n\033[1m2. an empty or all-stale file says nothing at all\033[0m")

sess = _session()
sess._read_nightwatch_pending()
check("no file, no item", len(sess._outbound), 0)

_park("ancient2", "long gone", ago_s=5 * DAY)
sess = _session()
sess._read_nightwatch_pending()
check("everything aged out pushes nothing", len(sess._outbound), 0)
check("...but the file is still consumed", os.path.exists(nw.pending_path()),
      False)

# ---------------------------------------------------------------------------
print("\n\033[1m3. collapse per label, then cap at four names\033[0m")

for i in range(6):
    _record(f"live{i}", status=taskmod.RUNNING)
    _park(f"live{i}", f"no progress on live{i}", ago_s=600 - i * 10)
_park("live0", "no progress on live0 — SECOND, newer line", ago_s=5)

sess = _session()
sess._read_nightwatch_pending()
text = sess._outbound.snapshot()[0].text
check("the same label parked twice is named once",
      text.count("[live0]"), 1)
check("...and it is the newer of the two lines", "SECOND" in text)
check("only four are named", sum(text.count(f"[live{i}]") for i in range(6)), 4)
check("the rest are counted", "and 2 more" in text, True)

# ---------------------------------------------------------------------------
print("\n\033[1m4. a stream label resolves against the register, not the "
      "task store\033[0m")

_park("stream:ghost-work", "the 'ghost work' you own has had no movement",
      ago_s=600)
sess = _session()
sess._read_nightwatch_pending()
check("a stream that no longer exists is overtaken, not chased",
      len(sess._outbound), 0)

# ---------------------------------------------------------------------------
print("\n\033[1m5. a chain-stall label is not a task and must survive\033[0m")

_park("overnight", "chain 'overnight' stalled after lane-46", ago_s=600)
sess = _session()
sess._read_nightwatch_pending()
check("a bare chain slug loads as no record and stays current",
      len(sess._outbound), 1)

# ---------------------------------------------------------------------------
print("\n\033[1m6. the readback is wired into boot OUTSIDE the "
      "NIGHTWATCH flag\033[0m")

src = pathlib.Path(session_mod.__file__).read_text()
start = src.index("def start(self)")
# The method's own extent, not a fixed window: start() keeps growing and a
# character budget silently stops covering the readback.
end = src.index("\n    def ", start + 1)
body = src[start:end]
call = body.index("self._read_nightwatch_pending()")
flag = body.index("if CFG.NIGHTWATCH:")
check("start() calls it", call > 0)
check("...after the watcher is launched", call > flag)
# A file written by a session that had the watcher on must still be read by
# one that has it off. The readback sits under a `try:` of its own; that `try:` must be at the
# same indent as `if CFG.NIGHTWATCH:` — a sibling of the flag block, not a
# child of it.
guard = body.rindex("try:", flag, call)
check("...and at the flag block's own indent, not inside it",
      len(body[body.rindex("\n", 0, guard) + 1:guard]),
      len(body[body.rindex("\n", 0, flag) + 1:flag]))

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
