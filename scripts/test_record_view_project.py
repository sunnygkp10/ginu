#!/usr/bin/env python3
"""The wire carries a RESOLVED project, not the means to resolve one.

    python scripts/test_record_view_project.py

`vori-web` has no `tasks.md` and must not acquire one, so the browser used
to work the project out for itself — `projectOf()` re-parsed the free-text
`source: "project:<slug>"` tag and answered `''` for 15 of the 102 bound
archived records without ever saying so. `_record_view` is the one wire
boundary every browser-visible record passes through, so §1.2c puts the
resolution there and gives the client the answer.

Named `project_slug`, never `project`: reusing the retired name would make
every future reader ambiguous between the dead stored field and the live
derived one.

The refusals are the substance. `""` here is not a fallback to something
wider — it IS the refusal, the same answer decision 0035 requires of an id
that resolves to nothing. And `_record_view` runs during boot seeding,
before the vault exists, and again over 440+ records for the archive and
history acts: it may not raise, ever, for any reason.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks, work as work_mod, workers            # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FakeWork:
    """`by_id` is the resolver's whole answer; anything not in it comes
    back `""`, which is what the real `project_of_line` does for a deleted
    project, a hand-deleted line, a typo'd id, and an id found in two
    projects' files."""

    def __init__(self, by_id: dict[str, str], boom: bool = False) -> None:
        self.by_id = by_id
        self.boom = boom
        self.asked: list[str] = []

    def project_of_line(self, task_line_id: str) -> str:
        self.asked.append(task_line_id)
        if self.boom:
            raise RuntimeError("the vault is not up yet")
        if not task_line_id:
            return ""
        return self.by_id.get(task_line_id, "")


def view(rec: tasks.TaskRecord) -> dict:
    return workers._record_view(rec, [])


def main() -> int:
    print("\n\033[1mproject_slug reaches the wire\033[0m\n")
    was = work_mod.current()
    try:
        bound = tasks.TaskRecord(label="bound", title="Bound",
                                 task_line_id="aaaaaaaaaaaa")
        # Loaded with every OTHER answer the old code would have taken —
        # a stored project, a stream, a `project:` source tag, a title —
        # so that a `project_slug` of "" can only mean the resolver
        # refused, not that there was nothing else to reach for.
        dangling = tasks.TaskRecord(label="dangling", title="Dangling",
                                    task_line_id="ffffffffffff",
                                    stream="mobile-view",
                                    source="project:mobile-view")
        loose = tasks.TaskRecord(label="loose", title="Loose",
                                 task_line_id="")

        work_mod.set_current(FakeWork({"aaaaaaaaaaaa": "unified-state"}))
        d = view(bound)
        check("a resolvable binding arrives resolved",
              d["project_slug"], "unified-state")
        check("...under the new name, never the retired one",
              "project_slug" in d, True)

        # REFUSAL: an id that names nothing. Something WAS bound and did
        # not resolve — a deleted project, a hand-deleted line, a typo, an
        # id in two projects' files. Never a title, never `source`, never
        # `stream`, and there is no stored `project` any more to reach for
        # either — TaskRecord.project is gone entirely (Phase 6) (0035).
        d = view(dangling)
        check("REFUSES an id that resolves to nothing",
              d["project_slug"], "")
        check("...even with a stream and a project: source tag both "
              "saying 'mobile-view'",
              (d["stream"], d["source"], d["project_slug"]),
              ("mobile-view", "project:mobile-view", ""))

        # A record with NO id is a different thing and must read the same
        # to the client: nothing was ever bound, so nothing is broken.
        d = view(loose)
        check("no id at all also reads as no project",
              d["project_slug"], "")

        # The key is ALWAYS present, even empty — `r.project_slug ?? ''`
        # in the browser wants a field, not a sometimes-field.
        check("the key is present on every record, never omitted",
              all("project_slug" in view(r)
                  for r in (bound, dangling, loose)), True)

        # REFUSAL: no Work at all — boot seeding, a signed-out session.
        work_mod.set_current(None)
        d = view(bound)
        check("no Work handle gives '' rather than an error",
              d["project_slug"], "")

        # REFUSAL: a Work that throws. This runs during boot seeding
        # before the vault is up, and over 440+ records for the archive
        # and history acts; one bad record must not take the push down.
        work_mod.set_current(FakeWork({}, boom=True))
        try:
            d = view(bound)
            raised = False
        except Exception as e:
            raised, d = True, {}
            print(f"        raised: {e!r}")
        check("a resolver that raises does not take the push down",
              raised, False)
        check("...and the record still carries the refusal",
              d.get("project_slug"), "")

        # It asks about the ID, and only the id.
        fake = FakeWork({"aaaaaaaaaaaa": "unified-state"})
        work_mod.set_current(fake)
        view(bound)
        check("the lookup is on task_line_id alone",
              fake.asked, ["aaaaaaaaaaaa"])

        # The rest of the view is untouched.
        rec = tasks.TaskRecord(label="full", title="Full", prompt="p" * 500,
                               result="r" * 500, task_line_id="aaaaaaaaaaaa")
        d = view(rec)
        check("prompt is still renamed and trimmed to task",
              (len(d["task"]), "prompt" in d), (400, False))
        check("result is still trimmed", len(d["result"]), 400)
        check("tail is still carried", d["tail"], [])
        check("the record's own fields are still all there",
              (d["label"], d["task_line_id"]), ("full", "aaaaaaaaaaaa"))
    finally:
        work_mod.set_current(was)

    ok_n = sum(_results)
    print(f"\n  {ok_n}/{len(_results)} passed"
          + ("" if ok_n == len(_results)
             else f" — \033[31m{len(_results) - ok_n} FAILED\033[0m") + "\n")
    return 0 if ok_n == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
