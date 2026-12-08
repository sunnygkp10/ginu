#!/usr/bin/env python3
"""R7 — a queued task is born on the same stream a spawned one would be.

    python scripts/test_queued_stream.py

`spawn` has resolved `stream`/`stream_source` since session-continuity §C;
`queue_task` never did, so filing a task and running it wrote two different
answers for one fact, and a queued reminder reached the janitor with both
fields empty.

**This cannot be tested for real on this machine and the design says so**
(unified-state §8): `~/.vori/vault/streams/` does not exist, `active_stream()`
returns `""`, and every queued record therefore still gets `stream: ""` —
the same value it had before this change. A faked `work.current()` is the
only proof available, so that is what this is. Everything here is a unit
test against a stub; nothing observes a real stream.

The refusals are the interesting half:

  * no `Work` at all (boot, signed out, a bare `taskctl`) must give `""`,
    not an exception and not a guessed slug;
  * `queue_task` must still have NO `stream` argument. Copying `spawn`'s
    `--stream` branch as well would have been a new door, and §8 says not
    to open one — so the absence of that keyword is a property worth
    pinning, not an omission.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks, work as work_mod, workers          # noqa: E402
from vori.config import CFG                                # noqa: E402
from vori.state import runtime as _state_runtime           # noqa: E402

CFG.INCOGNITO = True

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FakeWork:
    """Only the surface `queue_task` is allowed to touch. Anything else it
    reaches for raises AttributeError and this test fails loudly, which is
    the point — the lifted block must stay the four lines it is."""

    def __init__(self, slug: str) -> None:
        self._slug = slug
        self.asked = 0

    def active_stream(self) -> str:
        self.asked += 1
        return self._slug


def fresh_pool() -> workers.WorkerPool:
    """Built with `work.current()` DELIBERATELY unset: `WorkerPool.__init__`
    runs the boot migrations against a real `Work` when there is one, and
    this test has no business exercising those. The stub is installed
    afterwards, so the only thing that ever sees it is `queue_task`."""
    _state_runtime.reset()
    work_mod.set_current(None)
    return workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))


def main() -> int:
    print("\n\033[1mR7 — stream on queued work\033[0m\n")
    was = work_mod.current()
    try:
        # -- the active stream is inherited at filing time ---------------
        pool = fresh_pool()
        fake = FakeWork("session-continuity")
        work_mod.set_current(fake)
        ok, label = pool.queue_task("streamy", "do it", title="A queued thing",
                                    executor="me")
        check("queue_task succeeds", ok, True)
        rec = pool.store.load(label)
        check("the queued record carries the active stream",
              rec.stream, "session-continuity")
        check("...and says it was inherited, not asked for",
              rec.stream_source, "default")
        check("...having asked exactly once, at construction",
              fake.asked, 1)

        # -- REFUSAL: no Work handle -------------------------------------
        # Boot, signed out, a bare `taskctl` — `work.current()` is None and
        # the door must still open, with an empty stream rather than a
        # crash or a remembered slug from some other session.
        pool2 = fresh_pool()          # leaves work.current() None
        ok, label2 = pool2.queue_task("nowork", "do it", title="No vault",
                                      executor="me")
        check("queue_task still works with no Work at all", ok, True)
        rec2 = pool2.store.load(label2)
        check("REFUSES to invent one: stream is empty", rec2.stream, "")
        check("...and stream_source is still the honest 'default'",
              rec2.stream_source, "default")

        # -- REFUSAL: an empty active stream is not 'explicit' ------------
        # Today's real machine: a Work exists, no streams are filed.
        pool3 = fresh_pool()
        work_mod.set_current(FakeWork(""))
        _, label3 = pool3.queue_task("nostreams", "do it", title="Real shape",
                                     executor="me")
        rec3 = pool3.store.load(label3)
        check("the production shape on this machine is unchanged",
              (rec3.stream, rec3.stream_source), ("", "default"))
        check("...and never claims 'explicit' — nothing was asked for",
              rec3.stream_source != "explicit", True)

        # -- REFUSAL: no new door ----------------------------------------
        # §8: do NOT copy spawn's --stream branch. If someone later adds a
        # `stream=` keyword here, this goes red and they have to come and
        # read the reason rather than discovering it in review.
        pool4 = fresh_pool()
        work_mod.set_current(FakeWork("some-stream"))
        try:
            pool4.queue_task("hasarg", "do it", title="x", executor="me",
                             stream="other-stream")   # type: ignore[call-arg]
            opened = True
        except TypeError:
            opened = False
        check("queue_task has NO stream argument — it is not a door",
              opened, False)
    finally:
        work_mod.set_current(was)

    ok_n = sum(_results)
    print(f"\n  {ok_n}/{len(_results)} passed"
          + ("" if ok_n == len(_results)
             else f" — \033[31m{len(_results) - ok_n} FAILED\033[0m") + "\n")
    return 0 if ok_n == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
