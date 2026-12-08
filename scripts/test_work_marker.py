#!/usr/bin/env python3
"""The owned-work marker — the register's main surface, and a silent one.
`Work.marker()` is the cache-safe suffix of every turn. Putting the
register there is the shape of the whole feature: the model knows on every
single turn what is being carried, and not one word of it is said. The boot
brief no longer recites it and nothing else does either
(Q4: one reminder at a time, never the whole list).

Run:  python scripts/test_work_marker.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_HOME = tempfile.mkdtemp(prefix="vori-work-marker-")
os.environ["VORI_HOME"] = _HOME

from vori import work as work_mod  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


STREAMS = os.path.join(_HOME, "vault", "streams")
os.makedirs(STREAMS, exist_ok=True)
os.makedirs(os.path.join(_HOME, "tasks"), exist_ok=True)
NOW = time.time()
DAY = 86400.0


def stream(slug, name, *, state="owned", ago_s=0.0):
    at = NOW - ago_s
    path = os.path.join(STREAMS, f"{slug}.md")
    with open(path, "w") as fh:
        fh.write(f"---\nname: {name}\nslug: {slug}\nkind: loose\n"
                 f"project: ''\nstate: {state}\nowned_at: {at}\n"
                 f"parked_at: 0.0\ndone_at: 0.0\ndone_when: ''\n"
                 f"touched_at: {at}\n---\n\n{name}\n")
    os.utime(path, (at, at))


def wipe():
    for n in os.listdir(STREAMS):
        os.remove(os.path.join(STREAMS, n))


def marker() -> str:
    """A Work without its heavy __init__ — owned_marker touches only the
    two cache fields and the register on disk."""
    w = object.__new__(work_mod.Work)
    w._owned_marker, w._owned_marker_at = "", 0.0
    return w.owned_marker()


# ---------------------------------------------------------------------------
print("\n\033[1m1. the shape\033[0m")

stream("remote", "Remote", ago_s=2 * DAY)
stream("website", "Website", ago_s=60)
stream("oldthing", "Old Thing", state="parked", ago_s=5 * DAY)
m = marker()
check("stalest first, moving marked, parked counted",
      m, "owned: Remote (quiet 2d), Website (moving); parked: 1")

wipe()
check("an empty register contributes nothing at all — not 'owned: none'",
      marker(), "")

stream("only", "Only One", state="parked")
check("parked with nothing owned still says so", marker(),
      "owned: none; parked: 1")

# ---------------------------------------------------------------------------
print("\n\033[1m2. it is bounded — there is no ceiling on the register, "
      "which is why the marker needs one\033[0m")

wipe()
for i in range(20):
    stream(f"s{i}", f"Stream Number {i}", ago_s=(20 - i) * DAY)
m = marker()
check("twenty owned do not become twenty names", m.count(",") < 20)
check("...eight are named", m.count("(quiet"), 8)
check("...and the rest are counted", "+12 more" in m)
check("the marker stays short enough to ride every turn", len(m) < 400)
check("the stalest survived the cap — it is what to pick up next",
      m.startswith("owned: Stream Number 0 (quiet 20d)"))

# ---------------------------------------------------------------------------
print("\n\033[1m3. marker() carries it beside the active project, and "
      "without one\033[0m")

wipe()
stream("remote", "Remote", ago_s=3 * DAY)
w = object.__new__(work_mod.Work)
w._owned_marker, w._owned_marker_at = "", 0.0
w.active = lambda: ""
check("no active project still carries the register — this used to return "
      "'' and drop it entirely", w.marker(), "owned: Remote (quiet 3d)")

w2 = object.__new__(work_mod.Work)
w2._owned_marker, w2._owned_marker_at = "", 0.0
w2.active = lambda: "beta"
w2.project = lambda slug: {"name": "Beta", "stage_label": "design",
                           "tasks": {"open": 3}}
check("with one, both ride, separated by the marker's own dot",
      w2.marker(), "Beta (design, 3 tasks open) · owned: Remote (quiet 3d)")

# ---------------------------------------------------------------------------
print("\n\033[1m4. it is cached, because it rides EVERY turn\033[0m")

w3 = object.__new__(work_mod.Work)
w3._owned_marker, w3._owned_marker_at = "", 0.0
first = w3.owned_marker()
stream("newone", "Brand New")
check("a second call inside the window does not re-read the directory",
      w3.owned_marker(), first)
w3._owned_marker_at = 0.0
check("...and past it, it does", "Brand New" in w3.owned_marker(), True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
