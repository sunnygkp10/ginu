#!/usr/bin/env python3
"""Work redesign, Phase A (backend)

Real scratch vault, same harness as scripts/test_work.py.

Run:  python scripts/test_work_redesign.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def make_work(tmp: str, board: dict | None = None):
    """A Work over a fresh vault; `board` maps slug -> open board count."""
    os.environ["VORI_HOME"] = tmp
    from vori import work as work_mod
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter
    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
    board = board if board is not None else {}
    work = work_mod.Work(vault=v, writer=w, index=idx,
                         board_open=lambda slug: board.get(slug, 0))
    return work_mod, work, v, board


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        work_mod, work, v, board = make_work(tmp)

        print("A1 summary")
        s = work_mod._summary
        check("heading-first: skips headings, takes first prose line",
              s("# Title\n\n## Sub\n\nMove the retry queue off cron.\nMore.") == "Move the retry queue off cron.")
        check("markdown stripped (bold, code, links, bullets)",
              s("- **Move** the `retry` [queue](http://x) now") == "Move the retry queue now", s("- **Move** the `retry` [queue](http://x) now"))
        check("empty brief → ''", s("") == "" and s("\n\n  \n") == "" and s("# only a heading\n") == "")
        long = "word " * 80
        out = s(long)
        check("long line cut at ≤140 chars with an ellipsis", len(out) <= 140 and out.endswith("…"), str(len(out)))
        check("exactly 140 is not cut", s("a" * 140) == "a" * 140)
        ok, slug = work.project_create(name="Retry", problem="# Brief\n\nMove the **retry** queue.")
        p = work.project(slug)
        check("Work.project() carries summary", p["summary"] == "Move the retry queue.", str(p.get("summary")))
        check("work.list rows carry summary",
              work.projects()[0]["summary"] == "Move the retry queue.")
        ok, slug2 = work.project_create(name="Bare")
        check("a project created with no brief (placeholder body) has summary ''", work.project(slug2)["summary"] == "")

        print("A2 accepted marker + stage_accept")
        from vori.state.registry import HandlerError, Registry
        from vori.storage.schema import parse_frontmatter
        ST = work_mod.stage_path

        def meta_of(slug):
            return parse_frontmatter(v.read(work_mod.project_path(slug)))[0]

        # legacy project: no key → "the next file exists" still means accepted
        ok, leg = work.project_create(name="Legacy", problem="old")
        work.section_write(scope=f"projects/{leg}", file="research.md", content="# R\n- a\n")
        work.section_write(scope=f"projects/{leg}", file="requirements.md", content="# Q\n- b\n")
        st = work.stage_state(leg)
        check("legacy: research accepted because requirements exists",
              st["research"]["state"] == "accepted" and st["requirements"]["state"] == "drafted")
        check("legacy: no accepted_stages key written by merely reading",
              "accepted_stages" not in meta_of(leg))

        # a skipped-stage project: research + design, no requirements
        ok, sk = work.project_create(name="Skipper", problem="x")
        work.section_write(scope=f"projects/{sk}", file="research.md", content="# R\n- a\n")
        work.section_write(scope=f"projects/{sk}", file="design.md", content="# D\n")
        ok, why = work.stage_accept(project=sk, stage="design")
        check("stage_accept lands", ok, why)
        check("marker written to the note", meta_of(sk).get("accepted_stages") == ["design"],
              str(meta_of(sk)))
        st = work.stage_state(sk)
        check("skipped stage: design accepted with no tasks file after it", st["design"]["state"] == "accepted")
        check("…and research is NOT accepted just because a later file exists",
              st["research"]["state"] == "drafted", st["research"]["state"])
        ok, why = work.stage_accept(project=sk, stage="research")
        check("accept a second stage keeps both, in canonical order",
              meta_of(sk)["accepted_stages"] == ["research", "design"])
        ok, why = work.stage_accept(project=sk, stage="design", accepted=False)
        check("accepted=false removes just that mark",
              meta_of(sk)["accepted_stages"] == ["research"] and work.stage_state(sk)["design"]["state"] == "drafted")

        # legacy project gets seeded, so the first mark never flips a neighbour
        ok, why = work.stage_accept(project=leg, stage="requirements")
        check("legacy seeded: accepting requirements keeps research accepted",
              meta_of(leg)["accepted_stages"] == ["research", "requirements"], str(meta_of(leg)))
        ok, why = work.stage_accept(project=leg, stage="requirements", accepted=False)
        check("legacy reopen: removes only the one, research stays accepted",
              work.stage_state(leg)["research"]["state"] == "accepted"
              and work.stage_state(leg)["requirements"]["state"] == "drafted")

        # refusals
        ok, why = work.stage_accept(project=sk, stage="tasks")
        check("refuses a missing file", not ok and "no tasks file" in why, why)
        ok, why = work.stage_accept(project=sk, stage="nonsense")
        check("refuses a made-up stage", not ok, why)
        ok, why = work.stage_accept(project="no-such", stage="research")
        check("refuses a missing project", not ok, why)
        work.project_status(slug=sk, status="complete")
        ok, why = work.stage_accept(project=sk, stage="research", accepted=False)
        check("refuses on a closed project", not ok and "complete" in why, why)
        work.project_status(slug=sk, status="active")

        # the door: lease conflict, follow-up hook, types
        followed = []
        lease = {"agent": ""}
        reg = Registry()
        work_mod.register(reg, work, review_agent=lambda: lease["agent"],
                          stage_accepted=lambda p, s: followed.append((p, s)))
        lease["agent"] = f"vori:projects/{sk}/design.md"
        try:
            reg.run_command("stage_accept", {"project": sk, "stage": "design"})
            check("lease open on the file → conflict", False)
        except HandlerError as e:
            check("lease open on the file → conflict", e.code == "conflict", e.message)
        check("…and nothing was marked or followed up",
              "design" not in meta_of(sk)["accepted_stages"] and followed == [])
        lease["agent"] = f"vori:projects/{sk}/research.md"
        r = reg.run_command("stage_accept", {"project": sk, "stage": "design"})
        check("a lease on a DIFFERENT file does not block", r["result"] == ST(sk, "design"))
        check("the follow-up hook ran once for the accept", followed == [(sk, "design")])
        reg.run_command("stage_accept", {"project": sk, "stage": "design", "accepted": False})
        check("reopen does not run follow-ups", followed == [(sk, "design")])
        try:
            reg.run_command("stage_accept", {"project": sk, "stage": "tasks"})
            check("door refuses a missing file", False)
        except HandlerError as e:
            check("door refuses a missing file", e.code == "not_found", e.code)

        # tasks accepted → board cards, through the SAME session method the
        # review-accept path now calls
        from vori import outbound as outbound_mod
        from vori.session import VoiceSession as Session
        ok, tp = work.project_create(name="Tasky", problem="t")
        work.section_write(scope=f"projects/{tp}", file="tasks.md",
                           content="## Tasks\n\n- [ ] first thing\n- [x] done thing\n- [ ] second thing\n")

        class _Store:
            def all(self):
                return []

        class _Pool:
            store = _Store()
            queued = []

            def queue_task(self, label, prompt, **kw):
                self.queued.append((label, kw))
                return 1, "queued"

        sess = Session.__new__(Session)
        sess._work = work
        sess._pool = _Pool()
        sess._outbound = outbound_mod.OutboundQueue()
        synced = []
        sess._state_projects_sync = lambda: synced.append(1)
        ok, why = work.stage_accept(project=tp, stage="tasks")
        Session._work_stage_accepted(sess, tp, "tasks")
        titles = [kw["title"] for _l, kw in sess._pool.queued]
        check("accepting tasks files one card per OPEN line, bound by id",
              titles == ["first thing", "second thing"]
              and all(kw["task_line_id"] and kw["project"] == tp for _l, kw in sess._pool.queued),
              str(sess._pool.queued))
        check("the slice is re-synced once after the cards exist", synced == [1])
        check("tasks stage reads accepted via the marker", work.stage_state(tp)["tasks"]["state"] == "accepted")
        sess._pool.queued.clear()
        work.project_status(slug=tp, status="cancelled")
        Session._work_stage_accepted(sess, tp, "tasks")
        check("a closed project's queue is not repopulated", sess._pool.queued == [])
        work.project_status(slug=tp, status="active")
        Session._work_stage_accepted(sess, sk, "research")
        check("a non-tasks stage files nothing and announces no 'next stage'",
              sess._pool.queued == [])

        print("A3 stage_create / stage_delete")
        import subprocess
        ok, cp = work.project_create(name="Creator", problem="c")
        for stg in work_mod.STAGES:
            ok, why = work.stage_create(project=cp, stage=stg)
            check(f"stage_create {stg} lands and returns the path", ok and why == ST(cp, stg), why)
        check("research starter has its heading", "## Findings" in v.read(ST(cp, "research")))
        check("requirements starter has its heading", "## Requirements" in v.read(ST(cp, "requirements")))
        check("design starter carries Assumptions (section_write forces it)",
              "## Assumptions" in v.read(ST(cp, "design")))
        tbody = v.read(ST(cp, "tasks"))
        check("tasks starter has a heading and no boxes",
              "## Tasks" in tbody and "- [" not in tbody)
        check("…so the list has zero rows", work.project(cp)["tasks"]["rows"] == [])
        ok, why = work.stage_create(project=cp, stage="research")
        check("refuses when the file exists (never overwrites)", not ok and "already has" in why, why)
        check("…and the existing file is untouched", "## Findings" in v.read(ST(cp, "research")))
        ok, why = work.stage_create(project=cp, stage="bogus")
        check("refuses a made-up stage", not ok, why)
        ok, cl = work.project_create(name="Closed one", problem="c")
        work.project_status(slug=cl, status="complete")
        ok, why = work.stage_create(project=cl, stage="research")
        check("refuses on a closed project", not ok and "complete" in why and not v.exists(ST(cl, "research")), why)

        def head_files():
            return subprocess.run(["git", "-C", str(v.path), "show", "--name-only", "--pretty=format:%s", "HEAD"],
                                  capture_output=True, text=True).stdout.split("\n")

        n0 = subprocess.run(["git", "-C", str(v.path), "rev-list", "--count", "HEAD"],
                            capture_output=True, text=True).stdout.strip()
        ok, why = work.stage_accept(project=cp, stage="research")
        ok, why = work.stage_delete(project=cp, stage="research")
        check("stage_delete removes the file", ok and not v.exists(ST(cp, "research")), why)
        check("…and drops its accepted mark", "research" not in (meta_of(cp).get("accepted_stages") or []),
              str(meta_of(cp)))
        files = head_files()
        check("…file removal and mark drop are ONE commit",
              ST(cp, "research") in files and work_mod.project_path(cp) in files, str(files))
        ok, why = work.stage_delete(project=cp, stage="research")
        check("deleting a missing file is refused", not ok and "no research file" in why, why)
        ok, why = work.stage_delete(project=cp, stage="research")
        board[cp] = 2
        ok, why = work.stage_delete(project=cp, stage="tasks")
        check("tasks refused while the board has open cards", not ok and "2 open task" in why and v.exists(ST(cp, "tasks")), why)
        board[cp] = 0
        ok, why = work.stage_delete(project=cp, stage="tasks")
        check("tasks deletable once the board is empty", ok and not v.exists(ST(cp, "tasks")), why)
        check("deleted stages read not-started again",
              work.stage_state(cp)["research"]["state"] == "not-started")
        check("legacy project without a marker deletes fine too",
              work.stage_delete(project=leg, stage="requirements")[0]
              and not v.exists(ST(leg, "requirements")))
        # the door
        reg2 = Registry()
        lease2 = {"agent": ""}
        work_mod.register(reg2, work, review_agent=lambda: lease2["agent"])
        r = reg2.run_command("stage_create", {"project": cp, "stage": "research"})
        check("door: stage_create returns the path", r["result"] == ST(cp, "research"))
        for args, code in (({"project": cp, "stage": "research"}, "conflict"),
                           ({"project": cp, "stage": "nope"}, "invalid"),
                           ({"project": "ghost", "stage": "research"}, "not_found")):
            try:
                reg2.run_command("stage_create", args)
                check(f"door: stage_create {args['stage']} on {args['project']} → {code}", False)
            except HandlerError as e:
                check(f"door: stage_create {args['stage']} on {args['project']} → {code}", e.code == code, f"{e.code}: {e.message}")
        lease2["agent"] = f"vori:{ST(cp, 'research')}"
        try:
            reg2.run_command("stage_delete", {"project": cp, "stage": "research"})
            check("door: stage_delete refuses a file under review lease", False)
        except HandlerError as e:
            check("door: stage_delete refuses a file under review lease", e.code == "conflict" and v.exists(ST(cp, "research")))
        lease2["agent"] = ""
        r = reg2.run_command("stage_delete", {"project": cp, "stage": "research"})
        check("door: stage_delete works", r["result"] == ST(cp, "research") and not v.exists(ST(cp, "research")))

        print("A4 task_line_delete (by line id) + voice verb")
        from vori.storage.schema import content_hash as chash
        ok, dp = work.project_create(name="Deleter", problem="d")
        tasks_src = ("## Build\n\n- [ ] same title\n  note under first\n"
                     "- [x] done one\n- [ ] same title\n\n## Ship\n\n- [ ] last\n")
        work.section_write(scope=f"projects/{dp}", file="tasks.md", content=tasks_src)
        work.stamp_task_lines(dp)
        rows = work.project(dp)["tasks"]["rows"]
        ids = [r["task_line_id"] for r in rows]
        check("four stamped rows, two sharing a title", len(ids) == 4 and len(set(ids)) == 4
              and rows[0]["title"] == rows[2]["title"])
        status = {}
        removed_cards = []
        work.board_status = lambda slug, title, lid: status.get(lid, "")
        work.board_remove = lambda lid: (removed_cards.append(lid) or (True, ""))
        before = v.read(ST(dp, "tasks"))
        ok, got = work.task_line_delete(project=dp, task_line_id=ids[2])
        after = v.read(ST(dp, "tasks"))
        left = work.project(dp)["tasks"]["rows"]
        check("deleting the SECOND of two same-title rows removes that one only",
              ok and [r["task_line_id"] for r in left] == [ids[0], ids[1], ids[3]], str(got))
        check("the first same-title row and its note survive",
              "note under first" in after and after.count("same title") == 1)
        check("one commit touching only tasks.md",
              subprocess.run(["git", "-C", str(v.path), "show", "--name-only", "--pretty=format:", "HEAD"],
                             capture_output=True, text=True).stdout.split() == [ST(dp, "tasks")])
        check("no double blank line left behind", "\n\n\n" not in after, repr(after))
        check("payload: removed text, line, new hash, previous content",
              ids[2] in got["removed"] and got["line_from"] == rows[2]["line_from"]
              and got["content_hash"] == chash(after) and got["previous_content"] == before)
        ok, why = work.section_write(scope=f"projects/{dp}", file="tasks.md",
                                     content=got["previous_content"], expected_hash=got["content_hash"])
        check("Undo through section_write restores the exact bytes", ok and v.read(ST(dp, "tasks")) == before, why)
        # undo is refused if the file moved on
        ok, got2 = work.task_line_delete(project=dp, task_line_id=ids[2])
        work.section_write(scope=f"projects/{dp}", file="tasks.md", content=v.read(ST(dp, "tasks")) + "\n- [ ] added\n")
        ok, why = work.section_write(scope=f"projects/{dp}", file="tasks.md",
                                     content=got2["previous_content"], expected_hash=got2["content_hash"])
        check("…and an undo after a later edit is refused, not clobbered", not ok and why.startswith("conflict"), why)
        work.section_write(scope=f"projects/{dp}", file="tasks.md", content=before)

        ok, why = work.task_line_delete(project=dp, task_line_id="ffffffffffff")
        check("a stale / unknown line id refuses", not ok and "no task with id" in why, str(why))
        ok, why = work.task_line_delete(project=dp, task_line_id="")
        check("a blank id refuses (never by title)", not ok and "never by title" in why, str(why))
        ok, why = work.task_line_delete(project="ghost", task_line_id=ids[0])
        check("an unknown project refuses", not ok, str(why))
        ok, why = work.task_line_delete(project=cp, task_line_id=ids[0])
        check("a project whose tasks file is gone refuses", not ok, str(why))
        for st_ in ("running", "spawned", "blocked"):
            status[ids[0]] = st_
            t0 = v.read(ST(dp, "tasks"))
            ok, why = work.task_line_delete(project=dp, task_line_id=ids[0])
            check(f"refused while the board card is {st_}",
                  not ok and st_ in why and v.read(ST(dp, "tasks")) == t0 and removed_cards == [], str(why))
        status[ids[0]] = "queued"
        ok, got = work.task_line_delete(project=dp, task_line_id=ids[0])
        check("a queued card is removed through the pool call, by id",
              ok and removed_cards == [ids[0]] and got["board_removed"] is True, str(got))
        check("a done row can be deleted (no card involved)",
              work.task_line_delete(project=dp, task_line_id=ids[1])[0] and removed_cards == [ids[0]])
        work.board_remove = lambda lid: (False, "card is live")
        status[ids[3]] = "queued"
        ok, got = work.task_line_delete(project=dp, task_line_id=ids[3])
        check("a card that will not go is reported, not hidden",
              ok and got["board_removed"] is False and got["board_error"] == "card is live", str(got))
        # a project with no board wiring at all (the default) still works
        ok, dp2 = work.project_create(name="Plain", problem="p")
        work.section_write(scope=f"projects/{dp2}", file="tasks.md", content="- [ ] solo\n")
        work.stamp_task_lines(dp2)
        work.board_status = lambda *_a: ""
        lid = work.project(dp2)["tasks"]["rows"][0]["task_line_id"]
        ok, got = work.task_line_delete(project=dp2, task_line_id=lid)
        check("deleting the only row leaves an empty file", ok and v.read(ST(dp2, "tasks")).strip() == "", repr(v.read(ST(dp2, "tasks"))))

        # the door
        reg3 = Registry()
        work_mod.register(reg3, work)
        check("the door names it task_line_delete, never the board's task_delete",
              "task_line_delete" in reg3.commands and "task_delete" not in reg3.commands)
        r = reg3.run_command("task_line_delete", {"project": dp, "task_line_id": ids[2]})
        check("door returns the undo payload", ids[2] in r["removed"] and "content_hash" in r)
        for args, code in (({"project": dp, "task_line_id": "ffffffffffff"}, "not_found"),
                           ({"project": dp, "task_line_id": ""}, "invalid")):
            try:
                reg3.run_command("task_line_delete", args)
                check(f"door → {code}", False)
            except HandlerError as e:
                check(f"door → {code}", e.code == code, f"{e.code}: {e.message}")
        work.section_write(scope=f"projects/{dp}", file="tasks.md", content=before)
        status[ids[3]] = "running"
        work.board_status = lambda slug, title, lid: status.get(lid, "")
        try:
            reg3.run_command("task_line_delete", {"project": dp, "task_line_id": ids[3]})
            check("door: running row → conflict", False)
        except HandlerError as e:
            check("door: running row → conflict", e.code == "conflict", e.code)

        # voice verb, on a bare session shell
        work.board_status = lambda *_a: ""
        sess2 = Session.__new__(Session)
        sess2._work = work
        work.section_write(scope=f"projects/{dp}", file="tasks.md", content=before)
        res = Session._work_verb(sess2, {"action": "task-delete", "project": dp, "task_line_id": ids[3]})
        check("voice verb task-delete removes the row by id",
              res.get("ok") is True and ids[3] not in v.read(ST(dp, "tasks")), str(res))
        res = Session._work_verb(sess2, {"action": "task-delete", "project": dp, "task_line_id": "nope"})
        check("voice verb refuses a stale id with an error", res.get("ok") is False and "error" in res, str(res))

        # session side of the board removal: by id, pool's own refusal
        class _Rec:
            def __init__(self, label, lid, st):
                self.label, self.task_line_id, self.status = label, lid, st

        class _Pool2:
            def __init__(self, recs):
                self.recs, self.deleted = recs, []
                self.store = type("S", (), {"all": lambda _s: self.recs})()

            def delete_task(self, label):
                rec = next(r for r in self.recs if r.label == label)
                if rec.status == "running":
                    return False, f"{label} is running — cancel it first, then delete"
                self.deleted.append(label)
                return True, f"deleted {label}"

        sess3 = Session.__new__(Session)
        sess3._pool = _Pool2([_Rec("a", "id-a", "queued"), _Rec("b", "id-b", "running"),
                              _Rec("c1", "id-c", "queued"), _Rec("c2", "id-c", "queued")])
        check("session: queued card removed through the pool's delete_task",
              Session._board_remove_for_line(sess3, "id-a") == (True, "deleted a") and sess3._pool.deleted == ["a"])
        sess3._board_idx = None
        check("session: a running card is refused by the pool's own rule",
              Session._board_remove_for_line(sess3, "id-b")[0] is False)
        sess3._board_idx = None
        check("session: two cards on one id refuse rather than guess",
              Session._board_remove_for_line(sess3, "id-c")[0] is False and sess3._pool.deleted == ["a"])
        sess3._board_idx = None
        check("session: no card for the id is fine (nothing to remove)",
              Session._board_remove_for_line(sess3, "id-zzz") == (True, ""))

        print("A5 work.learned")
        from vori.memory import notes as mem_notes

        def learn(scope, kind, title, body, stamp, status="active"):
            n = mem_notes.new_note(scope=scope, kind=kind, title=title, body=body,
                                   actor="user", now=stamp)
            n.meta.status = status
            work._write([(n.path, n.render())], actor="user", reason="test", summary="t")
            return n

        ok, lp = work.project_create(name="Learner", problem="l")
        sc = f"projects/{lp}"
        d1 = learn(sc, "decision", "Use the queue", "# Why\n\nCron double-fires **retries**.", "2026-10-01T10:00:00Z")
        c1 = learn(sc, "convention", "Name tasks with verbs", "Start each task line with a verb.", "2026-11-01T10:00:00Z")
        learn(sc, "fact", "Some fact", "Not a decision.", "2026-11-05T10:00:00Z")
        learn(sc, "decision", "Old choice", "Replaced.", "2026-09-01T10:00:00Z", status="superseded")
        learn("conventions", "convention", "Global one", "Elsewhere.", "2026-11-06T10:00:00Z")
        ok, other = work.project_create(name="Other learner", problem="o")
        learn(f"projects/{other}", "decision", "Other decision", "Not mine.", "2026-11-07T10:00:00Z")
        rows = work.learned(sc)
        check("decisions and conventions at the scope only (no facts, no other scope, no superseded)",
              [r["title"] for r in rows] == ["Name tasks with verbs", "Use the queue"], str(rows))
        check("newest confirmed first", rows[0]["id"] == c1.meta.id and rows[1]["id"] == d1.meta.id)
        check("row shape: id, kind, title, summary, confirmed_at",
              set(rows[0]) == {"id", "kind", "title", "summary", "confirmed_at"}
              and rows[0]["kind"] == "convention" and rows[1]["kind"] == "decision"
              and rows[0]["confirmed_at"].startswith("2026-11-01"), str(rows[0]))
        check("summary is the first non-heading body line, markdown stripped",
              rows[1]["summary"] == "Cron double-fires retries.", rows[1]["summary"])
        check("limit caps the list", len(work.learned(sc, limit=1)) == 1 and work.learned(sc, limit=1)[0]["id"] == c1.meta.id)
        check("limit 0 is empty, not everything", work.learned(sc, limit=0) == [])
        check("a scope with nothing recorded is an empty list", work.learned(f"projects/{dp}") == [])
        check("the list agrees with the decision/convention counts the slice shows (superseded not counted)",
              {k: work.project(lp)["learned"][k] for k in ("decisions", "conventions")} == {"decisions": 1, "conventions": 1}, str(work.project(lp)["learned"]))
        try:
            work.learned("conventions")
            check("a non-work scope is refused", False)
        except ValueError:
            check("a non-work scope is refused", True)
        reg4 = Registry()
        work_mod.register(reg4, work)
        got = reg4.run_query("work.learned", {"scope": sc})
        check("query work.learned answers the list; limit defaults to 20", [r["title"] for r in got][0] == "Name tasks with verbs")
        for bad in ({"scope": "../etc"}, {"scope": "about-me"}, {"scope": "projects/"}):
            try:
                reg4.run_query("work.learned", bad)
                check(f"query refuses scope {bad['scope']!r}", False)
            except HandlerError as e:
                check(f"query refuses scope {bad['scope']!r}", e.code == "invalid", e.code)
        # a product scope works the same way
        learn("products/billing", "decision", "Ship weekly", "Every Friday.", "2026-11-02T10:00:00Z")
        check("a product scope lists too", [r["title"] for r in work.learned("products/billing")] == ["Ship weekly"])

        print("A6 task_run_request (Run goes through Ginu)")
        sd = work_mod._stated_dependencies
        check("dependency phrases: 'depends on', 'after', 'requires' are read off the row",
              sd("- [ ] ship it ^aaaaaaaaaaaa\n  Depends on T4. Needs the new schema; run after T4 merges.\n")
              == ["Depends on T4", "Needs the new schema", "after T4 merges"], str(sd("- [ ] ship it ^aaaaaaaaaaaa\n  Depends on T4. Needs the new schema; run after T4 merges.\n")))
        check("none stated → []", sd("- [ ] plain task ^aaaaaaaaaaaa\n  just do it\n") == [])
        check("a dependency in the checkbox line itself counts (id stripped)",
              sd("- [ ] migrate (blocked by T2) ^aaaaaaaaaaaa") == ["blocked by T2)"], str(sd("- [ ] migrate (blocked by T2) ^aaaaaaaaaaaa")))

        ok, rp = work.project_create(name="Runner", problem="r")
        work.section_write(scope=f"projects/{rp}", file="tasks.md", content=(
            "## Build\n\n- [ ] T3 write the schema\n- [ ] T4 migrate data\n  Depends on T3. Needs the staging copy.\n"
            "- [x] T1 spike\n- [ ] T5 plain one\n"))
        work.stamp_task_lines(rp)
        rrows = work.project(rp)["tasks"]["rows"]
        rid = {r["title"].split()[0]: r["task_line_id"] for r in rrows}
        work.board_status = lambda slug, title, lid: {"queued": "queued"}.get("queued") if lid == rid["T4"] else ""
        ok, got = work.task_run_request(project=rp, task_line_id=rid["T4"])
        note = got["note"] if ok else ""
        check("the note is bracketed and names the project", ok and note.startswith("[") and note.endswith("]") and "Runner" in note and rp in note, str(got))
        check("…the task line (title and id)", "T4 migrate data" in note and rid["T4"] in note)
        check("…its stated dependencies", "Depends on T3" in note and "Needs the staging copy" in note
              and got["dependencies"] == ["Depends on T3", "Needs the staging copy"], str(got.get("dependencies")))
        check("…the open tasks above it, so Ginu can see the order", "T3 write the schema" in note and "T1 spike" not in note)
        check("…its board state", "board: queued" in note)
        check("…and tells Ginu to decide: run, queue or park, one line, 'run it anyway'",
              "run it (or queue it behind the current one)" in note and "park it" in note
              and "run it anyway" in note and "nothing has been started" in note)
        ok, got5 = work.task_run_request(project=rp, task_line_id=rid["T5"])
        check("no stated dependency reads 'none stated', no board card says so",
              ok and "Stated dependencies: none stated" in got5["note"] and "not on the board yet" in got5["note"])
        check("refuses a done row", work.task_run_request(project=rp, task_line_id=rid["T1"])[0] is False)
        ok, why = work.task_run_request(project=rp, task_line_id="ffffffffffff")
        check("refuses a stale id", not ok and "no task with id" in why, str(why))
        ok, why = work.task_run_request(project=rp, task_line_id="")
        check("refuses a blank id (never by title)", not ok and "never by title" in why, str(why))
        work.board_status = lambda slug, title, lid: "running"
        ok, why = work.task_run_request(project=rp, task_line_id=rid["T4"])
        check("refuses a row already running on the board", not ok and "already running" in why, str(why))
        work.board_status = lambda *_a: ""
        work.project_status(slug=rp, status="complete")
        ok, why = work.task_run_request(project=rp, task_line_id=rid["T4"])
        check("refuses on a closed project", not ok and "complete" in why, str(why))
        work.project_status(slug=rp, status="active")

        # the door: delivers to the conversation, spawns nothing
        sent = []
        reg5 = Registry()
        work_mod.register(reg5, work, deliver_note=lambda t: (sent.append(t) or (True, "sent")))
        r = reg5.run_command("task_run_request", {"project": rp, "task_line_id": rid["T4"]})
        check("act replies the status the UI can show: sent_to_ginu",
              r["status"] == "sent_to_ginu" and r["title"].startswith("T4") and r["dependencies"], str(r))
        check("…and the note reached the conversation exactly once", len(sent) == 1 and "T4 migrate data" in sent[0])
        r = reg5.run_command("task_run_request", {"project": rp, "task_line_id": rid["T4"]})
        check("a double click inside the window is not sent twice", r["status"] == "already_sent" and len(sent) == 1)
        r = reg5.run_command("task_run_request", {"project": rp, "task_line_id": rid["T3"]})
        check("a different task is its own request", r["status"] == "sent_to_ginu" and len(sent) == 2)
        for args, code in (({"project": rp, "task_line_id": "ffffffffffff"}, "not_found"),
                           ({"project": rp, "task_line_id": rid["T1"]}, "invalid"),
                           ({"project": "ghost", "task_line_id": rid["T4"]}, "not_found")):
            try:
                reg5.run_command("task_run_request", args)
                check(f"door refusal → {code}", False)
            except HandlerError as e:
                check(f"door refusal → {code}", e.code == code, f"{e.code}: {e.message}")
        check("a refused request sends nothing", len(sent) == 2)
        reg6 = Registry()
        work_mod.register(reg6, work)
        try:
            reg6.run_command("task_run_request", {"project": rp, "task_line_id": rid["T4"]})
            check("unwired conversation → unavailable, never a silent success", False)
        except HandlerError as e:
            check("unwired conversation → unavailable, never a silent success", e.code == "unavailable", e.code)
        reg7 = Registry()
        work_mod.register(reg7, work, deliver_note=lambda t: (False, "Ginu is not running"))
        try:
            reg7.run_command("task_run_request", {"project": rp, "task_line_id": rid["T5"]})
            check("a delivery that fails is an error, and is not remembered as sent", False)
        except HandlerError as e:
            check("a delivery that fails is an error, and is not remembered as sent", e.code == "unavailable" and "not running" in e.message)
        check("registering it did not touch the board's spawn act", "task_run" not in reg5.commands)

        # the session's delivery: the attach-note door, no preempt, no worker
        sess4 = Session.__new__(Session)
        typed = []
        sess4._on_typed_line = lambda text, preempt=True, **kw: typed.append((text, preempt))
        sess4.bridge = None
        check("session: no bridge → refuses (no silent drop)",
              Session._deliver_work_note(sess4, "[x]")[0] is False and typed == [])
        sess4.bridge = object()
        check("session: delivered as a typed line that does NOT preempt a running reply",
              Session._deliver_work_note(sess4, "[x]") == (True, "sent") and typed == [("[x]", False)])

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
