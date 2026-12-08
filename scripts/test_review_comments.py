"""padcomments commit 1 — inline review comments, backend.

    python scripts/test_review_comments.py

Asserts the refusal side as well as the happy path: what must NOT reach the
outbound queue, what must NOT survive a decision, what must NOT be re-pinned.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))         # this worktree's vori, not the main checkout's

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
HOME = tempfile.mkdtemp()
os.environ["VORI_HOME"] = HOME

import vori  # noqa: E402
from vori import review_comments, review_queue, tasklog, tasks  # noqa: E402
from vori.prompts import mode_marker  # noqa: E402
from vori.review import ReviewManager  # noqa: E402
from vori.state import runtime  # noqa: E402

assert os.path.dirname(os.path.abspath(vori.__file__)) == str(ROOT / "vori"), \
    f"imported {vori.__file__}, not this worktree"

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'✓' if ok else '✗'} {what}")
    if not ok:
        FAILS.append(what)


def git(root, *a):
    return subprocess.run(["git", "-C", root, *a], capture_output=True,
                          text=True, timeout=15)


class FakePool:
    def __init__(self, store):
        self.store = store

    def get(self, label):
        return None


DOC = "".join(f"line {i} of the doc\n" for i in range(1, 21))


def make_rv(store, out):
    return ReviewManager(FakePool(store), announce=out.append,
                         notify_agent=lambda *a, **k: None)


def comments_file(label):
    return os.path.exists(review_comments._path(label))


def main() -> int:
    runtime.reset()
    with tempfile.TemporaryDirectory() as repo, \
            tempfile.TemporaryDirectory() as td:
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        open(os.path.join(repo, "seed"), "w").write("x")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
        doc = os.path.join(repo, "doc.md")
        open(doc, "w").write(DOC)
        store = tasks.TaskStore(root=td)
        for label in ("t1", "t2", "t3", "t4"):
            store.save(tasks.TaskRecord(label=label, status=tasks.FINISHED,
                                        worktree_path=repo, base_commit=base))
        out: list[str] = []
        rv = make_rv(store, out)

        # -- refusals with no review open --------------------------------
        ok, why, cid = rv.comment_add("doc.md", 1, 1, "comment", "x", "q")
        check(not ok and "no review" in why and cid == "",
              "comment_add with no open review refuses")
        check(not rv.comment_mode_set("hold")[0] and not rv.comments_done()[0],
              "mode/done with no open review refuse")

        # -- first pushes exactly one; later ones in unset push nothing ---
        rv.open_for_agent("t1")
        ok, why, _ = rv.comment_add("elsewhere.md", 1, 1, "comment", "x", "q")
        check(not ok and "not part of this review" in why,
              "comment_add with a path outside the review refuses")
        check(not rv.comment_add("doc.md", 3, 2, "comment", "x", "q")[0]
              and not rv.comment_add("doc.md", 1, 1, "comment", "  ", "q")[0]
              and not rv.comment_add("doc.md", 1, 1, "shout", "x", "q")[0],
              "bad range, empty comment text and unknown kind refuse")
        check(out == [] and rv.view()["selection"] == {},
              "refused adds pushed nothing")
        ok, _, c1 = rv.comment_add("doc.md", 3, 4, "comment", "why?",
                                   "line 3 of the doc")
        check(ok and c1 == "cm_1" and len(out) == 1
              and "Ask them once" in out[0] and "doc.md lines 3–4" in out[0],
              "first comment pushes exactly one note: the ask")
        rv.comment_add("doc.md", 6, 6, "comment", "and this", "line 6 of the doc")
        rv.comment_add("doc.md", 8, 9, "flag", "", "line 8 of the doc")
        check(len(out) == 1, "second and third (unset) push nothing")
        out.clear()
        ok, _ = rv.comment_mode_set("hold")
        rv.comment_add("doc.md", 10, 10, "comment", "held", "line 10 of the doc")
        check(ok and out == [], "hold: a comment pushes nothing")
        m = rv.marker()
        check(m == "review: 3 comments, 1 flag held",
              f"marker carries counts, held ({m!r})")
        ids = [c["id"] for c in rv.comments_list()]
        check(ids == ["cm_1", "cm_2", "cm_4", "cm_3"],
              "list is document order, flags after comments")

        ok, _ = rv.comment_mode_set("live")
        rv.comment_add("doc.md", 12, 12, "comment", "now live", "line 12 of the doc")
        check(len(out) == 1 and "cm_5" in out[0] and "now live" in out[0]
              and "answer it" in out[0],
              "live: each comment pushes its own note with the user's text")
        check(not rv.comment_mode_set("sideways")[0], "bad mode refuses")
        rv.comment_mode_set("hold")
        out.clear()

        # -- edit / delete / done / focus / discussed ----------------------
        check(rv.comment_edit("cm_2", "edited")[0]
              and rv.comments_list()[1]["text"] == "edited"
              and not rv.comment_edit("cm_99", "x")[0]
              and not rv.comment_edit("cm_2", " ")[0],
              "edit works; unknown id and blank text refuse")
        ok, _ = rv.comments_done()
        check(ok and len(out) == 1 and "finished commenting" in out[0]
              and "4 comments, 1 flag" in out[0], "done pushes the one note")
        ok, msg = rv.comment_focus("cm_1")
        sel = rv.view()["selection"]
        check(ok and sel["path"] == "doc.md" and sel["start_line"] == 3
              and "pointing:" not in rv.marker(),
              "focus moves the selection without claiming the user is pointing")
        rv.select("doc.md", 5, 7)
        check("pointing: doc.md:5–7" in rv.marker(), "the user's selection is pointing")
        rv.select("", 0, 0)
        check("pointing" not in rv.marker(), "clearing the selection clears it")
        check(rv.comment_discussed("cm_1")[0]
              and "cm_1" not in [c["id"] for c in rv.comments_list()],
              "discussed drops it from the open list")
        check(rv.comment_delete("cm_5")[0] and not rv.comment_delete("cm_5")[0],
              "delete removes; deleting again refuses")
        check(comments_file("t1"), "comments are on disk")

        # -- rewrite shifts and tags ------------------------------------
        rv.comment_delete("cm_4")
        # remaining: cm_1 (3-4, discussed), cm_2 (6), cm_3 flag (8-9)
        rv.rewrite("doc.md", 5, 6, "one new line")     # 2 lines -> 1: delta -1
        byid = {c["id"]: c for c in rv.view()["comments"]}
        check(byid["cm_1"]["start"] == 3 and not byid["cm_1"]["edited"],
              "rewrite leaves a comment above untouched")
        check(byid["cm_2"]["edited"] and byid["cm_2"]["start"] == 6,
              "rewrite tags an overlapping comment, doesn't move it")
        check(byid["cm_3"]["start"] == 7 and byid["cm_3"]["end"] == 8,
              "rewrite shifts a comment wholly below by the delta")
        saved = review_comments.load("t1")
        check({c["id"]: c["start"] for c in saved["comments"]}["cm_3"] == 7,
              "…and the shift is persisted")

        # -- timeout keeps; accept deletes -------------------------------
        sid = rv.view()["id"]
        rv._expired(sid, [])
        check(rv.view() == {} and comments_file("t1"),
              "the idle timeout keeps the file")
        out.clear()
        ok, rid, view = rv.open_for_agent("t1")
        check(ok and len(view) and rv.comments_list(),
              "reopen restores the comments")
        rv.comment_add("doc.md", 15, 15, "comment", "post-restore", "line 15 of the doc")
        check(out == [], "reopened review with restored comments does not re-ask")
        check(rv.view()["comments"][-1]["id"] == "cm_6",
              "ids are never reused (cm_5 was deleted)")
        check(rv.marker().endswith("held") or "held" in rv.marker(),
              "restored review starts in hold")
        ok, _ = rv.accept("fine")
        check(ok and not comments_file("t1"), "accept deletes the file")

        # -- abandon deletes ---------------------------------------------
        rv.open_for_agent("t2")
        rv.comment_add("doc.md", 2, 2, "comment", "a", "line 2 of the doc")
        check(comments_file("t2"), "t2 has comments on disk")
        rv.abandon()
        check(not comments_file("t2"), "abandon deletes the file")

        # -- defer keeps; reopen restores; chip x removes ------------------
        rv.open_for_agent("t3")
        rv.comment_add("doc.md", 2, 2, "comment", "keep me", "line 2 of the doc")
        rv.defer()
        check(comments_file("t3"), "defer keeps the file")
        runtime.reset()
        rv2 = make_rv(store, out)       # "restart"
        check(comments_file("t3"), "a restart keeps the file")
        out.clear()
        rv2.open_for_agent("t3")
        check([c["text"] for c in rv2.comments_list()] == ["keep me"]
              and out == [], "restart + reopen: comments back, no re-ask")
        rv2.defer()
        ok, _ = rv2.forget("t3")
        check(ok and not comments_file("t3"), "chip x removes the comments")

        # -- TTL ---------------------------------------------------------
        rv2.open_for_agent("t4")
        rv2.comment_add("doc.md", 2, 2, "comment", "old", "line 2 of the doc")
        rv2.defer()
        data = json.load(open(review_comments._path("t4")))
        data["saved_at"] -= 25 * 3600
        json.dump(data, open(review_comments._path("t4"), "w"))
        rv2.reconcile_pending()
        check(not comments_file("t4"), "a file past 24h is swept with the chip TTL")
        data["saved_at"] -= 0
        json.dump(data, open(review_comments._path("t4"), "w"))
        check(review_comments.load("t4") is None and not comments_file("t4"),
              "load refuses an expired file and deletes it")

        # -- drift: unanchored, never silently re-pinned ----------------
        rv2.open_for_agent("t4")
        rv2.comment_add("doc.md", 4, 4, "comment", "drift", "line 4 of the doc")
        rv2.comment_add("doc.md", 10, 10, "comment", "gone", "line 10 of the doc")
        rv2.comment_add("doc.md", 15, 15, "comment", "same", "line 15 of the doc")
        rv2.defer()
        lines = DOC.splitlines()
        lines.insert(0, "inserted above")                # line 4 -> 5 (nearby)
        lines[10 + 1 - 1] = "line 10 was rewritten"      # index 10 = old line 10 shifted to 11
        open(doc, "w").write("\n".join(lines) + "\n")
        rv2.open_for_agent("t4")
        by = {c["text"]: c for c in rv2.view()["comments"]}
        check(by["drift"]["anchored"] and by["drift"]["moved"]
              and by["drift"]["start"] == 5,
              "a nearby unique hit is re-pinned and tagged moved, not silent")
        check(not by["gone"]["anchored"] and by["gone"]["start"] == 10,
              "a drifted quote with no hit is unanchored and keeps its lines")
        ok, msg = rv2.comment_focus(by["gone"]["id"])
        check(ok and "unanchored" in msg and rv2.view()["selection"] == {},
              "focusing an unanchored comment scrolls nowhere")
        rv2.abandon()

    # -- marker composition ---------------------------------------------
    mk = mode_marker("voice", review="review: 2 comments held · pointing: a.md:1–2")
    check("review: 2 comments held · pointing: a.md:1–2" in mk
          and "review" not in mode_marker("voice"),
          "mode_marker carries the review facets only when given")

    # -- prompt and verb surface ----------------------------------------
    from vori import prompts, workers
    text = "".join(v for v in vars(prompts).values() if isinstance(v, str))
    sec = text[text.index("## Reviewing finished work"):]
    sec = sec[:sec.index('"""') if '"""' in sec else len(sec)]
    check("pointing: <file>:N–M" in sec and "the user is pointing at" not in sec
          and "review comments hold" in sec and "discussed" in sec,
          "prompt describes the silent pointing field and the comment walk")

    runtime.reset()
    print(f"\n  {'FAILED: ' + str(FAILS) if FAILS else 'all passed'}\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
