#!/usr/bin/env python3
"""nightwatch signal 6 — the register of owned work.
The signal is EVENT-DRIVEN, not a cadence
(Q2: "if it pings you after three
days it's completely useless"). Three events; this process can see exactly
one of them — a lane finishing, or the lanes emptying — because boot and
conversational idleness are facts about a conversation it deliberately
cannot see. Those two fire session-side against the same composer.

What is pinned here: what fires it, what it picks, what it says, and — as
much of the file as anything else — the cases where it must stay quiet.

Run:  python scripts/test_nightwatch_owned.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_HOME = tempfile.mkdtemp(prefix="vori-nw-owned-")
os.environ["VORI_HOME"] = _HOME

from vori import nightwatch as nw  # noqa: E402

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
TASKS = os.path.join(_HOME, "tasks")
os.makedirs(TASKS, exist_ok=True)

NOW = time.time()
DAY = 86400.0


def stream(slug, *, name=None, state="owned", owned_at=None, touched_at=None,
           done_when="", kind="loose", project="", extra=""):
    owned_at = NOW - 10 * DAY if owned_at is None else owned_at
    touched_at = owned_at if touched_at is None else touched_at
    body = (f"---\nname: {name or slug}\nslug: {slug}\nkind: {kind}\n"
            f"project: '{project}'\nstate: {state}\nowned_at: {owned_at}\n"
            f"parked_at: 0.0\ndone_at: 0.0\n"
            f"done_when: '{done_when}'\ntouched_at: {touched_at}\n"
            f"{extra}---\n\n{name or slug}\n")
    path = os.path.join(STREAMS, f"{slug}.md")
    with open(path, "w") as fh:
        fh.write(body)
    # The mtime is one of movement's inputs; back-date it so a freshly
    # written fixture does not read as "moved five seconds ago".
    os.utime(path, (touched_at, touched_at))
    return path


def record(label, *, status="running", stream_slug="", updated=None):
    path = os.path.join(TASKS, f"{label}.json")
    with open(path, "w") as fh:
        json.dump({"label": label, "status": status, "stream": stream_slug,
                   "pid": 0, "spawned_at": NOW - 100,
                   "updated_at": updated or NOW, "worktree_path": "",
                   "transcript_path": ""}, fh)
    os.utime(path, (updated or NOW, updated or NOW))
    return path


def wipe(directory):
    for n in os.listdir(directory):
        os.remove(os.path.join(directory, n))


class Reports:
    def __init__(self):
        self.calls = []

    def __call__(self, label, text):
        self.calls.append((label, text))


# ---------------------------------------------------------------------------
print("\n\033[1m1. the flat frontmatter reader refuses rather than "
      "guesses\033[0m")

check("a flat record parses",
      nw._read_flat_frontmatter("---\na: 1\nb: two\n---\n\nbody")
      == {"a": "1", "b": "two"})
check("quotes are stripped",
      nw._read_flat_frontmatter("---\na: 'x: y'\n---\n")["a"], "x: y")
check("a doubled quote unescapes",
      nw._read_flat_frontmatter("---\na: 'it''s'\n---\n")["a"], "it's")
check("a NESTED key makes it refuse the whole file",
      nw._read_flat_frontmatter("---\na: 1\nb:\n  c: 2\n---\n"), None)
check("a list item does too",
      nw._read_flat_frontmatter("---\na:\n  - one\n---\n"), None)
check("no opening fence is not a record",
      nw._read_flat_frontmatter("name: x\n"), None)
check("an unterminated fence is not a record",
      nw._read_flat_frontmatter("---\na: 1\n"), None)

# And the skipped file is counted, not swallowed — the whole reason the
# reader returns None instead of a best guess.
stream("goodone")
with open(os.path.join(STREAMS, "broken.md"), "w") as fh:
    fh.write("---\nname: Broken\nslug: broken\nnested:\n  key: 1\n---\n")
rows, skipped = nw.load_streams()
check("the readable one loads", [r["slug"] for r in rows], ["goodone"])
check("the unreadable one is counted, not reported on", skipped, 1)
check("...and `status` says so out loud",
      "1 file(s) unreadable and NOT watched" in nw.status_report({}, {}), True)
wipe(STREAMS)

# ---------------------------------------------------------------------------
print("\n\033[1m2. movement is computed from the world, never stored\033[0m")

p = stream("alpha", touched_at=NOW - 5 * DAY)
rows, _ = nw.load_streams()
alpha = rows[0]
check("with nothing bound, movement is the last touch",
      abs(nw.movement_for(alpha, [], NOW) - (NOW - 5 * DAY)) < 2, True)
record("lane1", status="finished", stream_slug="alpha", updated=NOW - 60)
recs = nw.load_task_records()
check("a record under the slug, saved an hour ago, IS movement",
      abs(nw.movement_for(alpha, recs, NOW) - (NOW - 60)) < 5, True)
check("a record under someone ELSE's slug is not",
      abs(nw.movement_for({**alpha, "slug": "beta"}, recs, NOW)
          - (NOW - 5 * DAY)) < 2, True)
wipe(TASKS)
wipe(STREAMS)

# ---------------------------------------------------------------------------
print("\n\033[1m3. it fires on a lane finishing, once, and picks the "
      "stalest free stream\033[0m")

stream("remote", name="Remote", touched_at=NOW - 9 * DAY,
       done_when="the phone holds a session for an hour")
stream("website", name="Website", touched_at=NOW - 2 * DAY)
record("remotelane", status="running", stream_slug="")

state = {}
r1 = Reports()
state = nw.run_tick(NOW, TASKS, TASKS, state, {}, report_fn=r1)
check("the watcher's FIRST tick says nothing — a snapshot is not an event",
      r1.calls, [])
check("...but it remembered what was live",
      state["_owned"]["live_labels"], ["remotelane"])

record("remotelane", status="finished", stream_slug="", updated=NOW)
r2 = Reports()
state = nw.run_tick(NOW + 1, TASKS, TASKS, state, {}, report_fn=r2)
owned = [c for c in r2.calls if c[0].startswith("stream:")]
check("the lane finishing fires it", len(owned), 1)
check("...on the STALEST free stream, not the newest",
      owned[0][0], "stream:remote")
check("...naming it", "'Remote'" in owned[0][1], True)
check("...with its done-when", "the phone holds a session for an hour"
      in owned[0][1], True)
check("...saying nothing was queued behind the lane",
      "nothing is queued behind it" in owned[0][1], True)
check("...telling the SESSION to work, not to report",
      "Pick it up now" in owned[0][1], True)
check("...and forbidding a recital", "Don't read the register out"
      in owned[0][1], True)
check("only ONE stream is named, never a list",
      "Website" in owned[0][1], False)

r3 = Reports()
state = nw.run_tick(NOW + 2, TASKS, TASKS, state, {}, report_fn=r3)
check("the next tick is silent — the transition already happened",
      [c for c in r3.calls if c[0].startswith("stream:")], [])

# A burst of lanes finishing together is one occurrence, not five.
record("l1", status="running")
record("l2", status="running")
state = nw.run_tick(NOW + 3, TASKS, TASKS, state, {}, report_fn=Reports())
record("l1", status="finished", updated=NOW)
record("l2", status="finished", updated=NOW)
r4 = Reports()
state = nw.run_tick(NOW + 4, TASKS, TASKS, state, {}, report_fn=r4)
check("two lanes finishing inside the dedup window is one nudge, not two",
      len([c for c in r4.calls if c[0].startswith("stream:")]), 0)
wipe(TASKS)
wipe(STREAMS)

# ---------------------------------------------------------------------------
print("\n\033[1m4. the refusal side — every case it must stay quiet\033[0m")


def fire(streams_setup, *, second_status="finished") -> list:
    """Run a live→terminal transition and return the stream lines."""
    wipe(TASKS)
    wipe(STREAMS)
    streams_setup()
    record("lane", status="running")
    st = nw.run_tick(NOW, TASKS, TASKS, {}, {}, report_fn=Reports())
    record("lane", status=second_status, updated=NOW)
    rep = Reports()
    nw.run_tick(NOW + 1, TASKS, TASKS, st, {}, report_fn=rep)
    return [c for c in rep.calls if c[0].startswith("stream:")]


check("a PARKED stream is never nudged about",
      fire(lambda: stream("parkedone", state="parked")), [])
check("a DONE stream is never nudged about",
      fire(lambda: stream("doneone", state="done")), [])
check("an empty register is silent, not a zero count",
      fire(lambda: None), [])


def with_own_lane():
    stream("busy", name="Busy")
    record("busylane", status="running", stream_slug="busy")


check("a stream that already HAS a lane is not offered as capacity",
      fire(with_own_lane), [])
check("a broken record file is skipped, not nudged about",
      fire(lambda: open(os.path.join(STREAMS, "b.md"), "w").write(
          "---\nslug: b\nnested:\n  k: 1\n---\n")), [])

# The positive control for the block above: with the same harness and a
# plain owned stream, it DOES fire. Without this, every check above would
# pass on a harness that never fires at all.
check("...and the same harness with a plain owned stream does fire",
      len(fire(lambda: stream("control", name="Control"))), 1)

# ---------------------------------------------------------------------------
print("\n\033[1m5. status names the register\033[0m")

wipe(TASKS)
wipe(STREAMS)
stream("remote", name="Remote", touched_at=NOW - 3 * DAY,
       done_when="the phone holds a session")
stream("nodone", name="No Done When", touched_at=NOW - DAY)
stream("parked", state="parked")
text = nw.status_report({}, {})
check("an owned stream is listed with its quiet time and lane count",
      "stream remote: quiet=3d lanes=0" in text, True)
check("a stream with no done-when is flagged as such — an entry nobody "
      "can tell is finished is the backlog's own failure in miniature",
      "stream nodone: quiet=24h lanes=0 (no done-when)" in text, True)
check("a parked stream is not listed", "stream parked:" in text, False)

# ---------------------------------------------------------------------------
print("\n\033[1m6. swapstall F9: a stall with no transition is still "
      "reported, once\033[0m")


def steady(touched_ago, *, state=None, live=False, setup=True):
    wipe(TASKS)
    wipe(STREAMS)
    stream("stalled", name="Stalled", touched_at=NOW - touched_ago)
    if live:
        record("other", status="running", stream_slug="other")
    rows, _ = nw.load_streams()
    recs = nw.load_task_records()
    return nw.evaluate_owned(rows, recs, NOW,
                             {"live_labels": []} if state is None else state)


st, out = steady(30 * 60)
check("nothing live before or after, 30 min of stillness: one line",
      [o[0] for o in out], ["stream:stalled"])
check("...and it is the work order, not a status sentence",
      "Pick it up now" in out[0][1], True)
rows, _ = nw.load_streams()
st2, out2 = nw.evaluate_owned(rows, nw.load_task_records(), NOW + 3600, st)
check("the same stillness is not reported twice", out2, [])
check("5 minutes of stillness is a pause, not a stall",
      steady(5 * 60)[1], [])
check("a register entry nobody has touched in days is not a night stall",
      steady(3 * DAY)[1], [])
check("something live anywhere means the chain is not stalled",
      steady(30 * 60, live=True)[1], [])
check("a watcher's first tick still says nothing",
      steady(30 * 60, state={})[1], [])

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
