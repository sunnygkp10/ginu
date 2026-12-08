"""state/41–46 — leases, the hook, and the review manager, end to end.

    python scripts/test_review_layer.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import tasklog, tasks  # noqa: E402

# TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
# on every status change — route it to scratch for the whole run so this
# doesn't leave fake rows in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
from vori.review import ReviewManager  # noqa: E402
from vori.state import lease_hook, runtime  # noqa: E402
from vori.state.leases import DENY_REASON, LeaseTable  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

FAILS: list[str] = []
HOOK = os.path.abspath(lease_hook.__file__)


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def run_hook(path: str, port: str, lease: str = "") -> str:
    env = dict(os.environ, VORI_LEASE_PORT=port)
    if lease:
        env["VORI_LEASE_ID"] = lease
    r = subprocess.run(
        [sys.executable, HOOK], input=json.dumps(
            {"tool_name": "Edit", "tool_input": {"file_path": path}}),
        capture_output=True, text=True, env=env, timeout=10)
    return r.stdout.strip()


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args],
                          capture_output=True, text=True, timeout=15)


class FakePool:
    def __init__(self, store):
        self.store = store

    def get(self, label):
        return None


def main() -> int:
    print("\n\033[1mthe review layer (state/41–46)\033[0m\n")
    runtime.reset()
    rt = runtime.get()

    # -- the table ------------------------------------------------------------
    expired = []
    table = LeaseTable(on_expire=lambda sid, paths: expired.append(sid),
                       timeout_s=0.3)
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
        target = f.name
    lease = table.acquire("rev_1", [target])
    ok, why = table.check(target)
    check(not ok and why == DENY_REASON,
          "a stranger is refused with the readable sentence")
    ok, _ = table.check(target, lease)
    check(ok, "the holder passes")
    ok, _ = table.check("/tmp/unrelated.txt")
    check(ok, "an unleased path passes")
    time.sleep(0.5)
    table.sweep()
    check(expired == ["rev_1"] and table.check(target)[0],
          "an idle lease expires out loud and unlocks")

    # -- the hook against the live endpoint -----------------------------------
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        srv = StateServer(rt, relay, port=0, web_root=web)
        real_table = LeaseTable()
        srv.lease_table = real_table
        lease2 = real_table.acquire("rev_2", [target])
        out = run_hook(target, str(srv.port))
        verdict = json.loads(out) if out else {}
        check(verdict.get("hookSpecificOutput", {}).get("permissionDecision")
              == "deny",
              "the hook denies a leased file over localhost")
        check(verdict.get("hookSpecificOutput", {})
              .get("permissionDecisionReason") == DENY_REASON,
              "…with the exact readable reason")
        check(run_hook(target, str(srv.port), lease=lease2) == "",
              "the holder's own subprocess passes (env-injected lease id)")
        check(run_hook(target, "1") == "",
              "vori unreachable → the hook fails open")
        srv.stop()
    relay.stop()
    os.unlink(target)

    # -- the manager over a real worktree -------------------------------------
    notes = []
    announced = []
    with tempfile.TemporaryDirectory() as repo:
        git(repo, "init", "-q")
        git(repo, "config", "user.email", "t@t")
        git(repo, "config", "user.name", "t")
        with open(os.path.join(repo, "auth.py"), "w") as f:
            f.write("def accept():\n    return gate()\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "--short", "HEAD").stdout.strip()
        # the worker's changes: edit a tracked file, add a new doc
        with open(os.path.join(repo, "auth.py"), "w") as f:
            f.write("def accept():\n    verify()\n    return gate()\n")
        with open(os.path.join(repo, "notes.md"), "w") as f:
            f.write("# why\nbecause the gate was off\n")

        with tempfile.TemporaryDirectory() as td:
            store = tasks.TaskStore(root=td)
            store.save(tasks.TaskRecord(
                label="auth-refactor", status=tasks.FINISHED,
                worktree_path=repo, base_commit=base))
            running = tasks.TaskRecord(label="busy", status=tasks.RUNNING,
                                       worktree_path=repo, base_commit=base)
            store.save(running)

            rv = ReviewManager(FakePool(store),
                               announce=announced.append,
                               notify_agent=lambda l, t, h=None, o=None: notes.append((l, t)))

            ok, why, _ = rv.open_for_agent("busy")
            check(not ok and "still moving" in why,
                  "only completed work is reviewable")

            ok, rid, view = rv.open_for_agent("auth-refactor")
            kinds = {f["path"]: f["kind"] for f in view["files"]}
            check(ok and kinds.get("auth.py") == "diff"
                  and kinds.get("notes.md") == "document",
                  "versioned file renders as diff, fresh doc as document")
            blocked, reason = rv.table.check(os.path.join(repo, "auth.py"))
            check(not blocked, "entry took the lease on the reviewed file")

            ok, _, payload = rv.file_payload("auth.py")
            check(ok and payload["kind"] == "diff"
                  and "+    verify()" in payload["text"],
                  "the diff shows the worker's change")

            before = len(announced)
            ok, msg = rv.select("auth.py", 2, 2)
            check(ok and "auth.py:2–2" in msg
                  and rv.view()["selection"]["path"] == "auth.py",
                  "selection anchors by path+lines, never copied text")
            check(len(announced) == before,
                  "padcomments §3.2: a bare selection pushes no outbound note")
            check("pointing: auth.py:2–2" in rv.marker(),
                  "…the anchor rides the turn marker instead")

            ok, msg = rv.rewrite("auth.py", 2, 2, "    verify(strict=True)")
            content = open(os.path.join(repo, "auth.py")).read()
            check(ok and "verify(strict=True)" in content,
                  "the rewrite lands on exactly the anchored span")

            # drift: touch the file behind the review's back
            with open(os.path.join(repo, "auth.py"), "a") as f:
                f.write("# sneaky\n")
            ok, why = rv.rewrite("auth.py", 1, 1, "def accept():")
            check(not ok and "refusing rather than clobbering" in why,
                  "a file changed underneath refuses rather than clobbers")

            ok, msg = rv.accept("the strict flag matters — keep it on")
            check(ok and notes and notes[0][0] == "auth-refactor"
                  and "strict flag" in notes[0][1],
                  "accept feeds the lesson into the producing agent")
            check(rv.table.check(os.path.join(repo, "auth.py"))[0],
                  "…and the lease is gone")

            # abandon restores the review's own edits
            ok, rid2, _ = rv.open_for_agent("auth-refactor")
            rv.rewrite("notes.md", 2, 2, "because reasons")
            ok, msg = rv.abandon()
            check(ok and "because the gate was off"
                  in open(os.path.join(repo, "notes.md")).read(),
                  "abandon undoes the review's own rewrites")

            # data-loss regression: abandon must not write what
            # it did not change
            before_auth = open(os.path.join(repo, "auth.py")).read()
            before_notes = open(os.path.join(repo, "notes.md")).read()
            before_mtime = os.path.getmtime(os.path.join(repo, "auth.py"))
            ok, rid3, _ = rv.open_for_agent("auth-refactor")
            ok, msg = rv.abandon()
            check(ok and "no edits" in msg,
                  "abandoning a review that made no edits says so, plainly")
            check(open(os.path.join(repo, "auth.py")).read() == before_auth
                  and open(os.path.join(repo, "notes.md")).read() == before_notes,
                  "…and touches neither file")
            check(os.path.getmtime(os.path.join(repo, "auth.py")) == before_mtime,
                  "…not even a rewrite of identical bytes")

            # a file the review DID rewrite, but which then changed again
            # underneath it (a planner landing new content, say): abandon
            # must refuse that file exactly as rewrite() already does,
            # never clobber the newer content with the review's snapshot
            ok, rid4, _ = rv.open_for_agent("auth-refactor")
            rv.rewrite("notes.md", 1, 1, "# why (reviewed)")
            with open(os.path.join(repo, "notes.md"), "w") as f:
                f.write("# a planner committed new content underneath\n")
            ok, msg = rv.abandon()
            check(ok and "changed underneath" in msg,
                  "abandon refuses a file that drifted after its own rewrite")
            check("a planner committed new content underneath"
                  in open(os.path.join(repo, "notes.md")).read(),
                  "…and leaves the drifted content standing rather than "
                  "reverting it")

    # -- the accept-time drift guard (same writeup, defence in depth) --------
    with tempfile.TemporaryDirectory() as home:
        os.environ["VORI_HOME"] = home
        from vori.config import CFG as _cfg
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.schema import content_hash
        from vori.storage.writer import VaultWriter
        from vori import work as work_mod

        _cfg.VAULT = True
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        vw = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        wk = work_mod.Work(vault=v, writer=vw, index=idx)
        ok, slug = wk.project_create(name="demo")
        rel = work_mod.stage_path(slug, "requirements")
        ok, _ = wk.section_write(scope=f"projects/{slug}", file="requirements.md",
                                 content="R1\nR2\n")
        check(ok, "scratch vault project set up for the accept-drift test")

        good_hash = content_hash(wk.vault.read(rel))
        ok, detail = wk.commit_file(rel, expect=good_hash)
        check(ok, "commit_file accepts when disk matches the review's hash")

        # the review's last-known-good hash is now stale on purpose — as if
        # something (another accept, a worker, the abandon bug) wrote the
        # file after the review last touched it
        stale_hash = content_hash(wk.vault.read(rel))
        head_before = v.head()
        with open(os.path.join(str(v.path), rel), "w") as f:
            f.write("R1\nR2\nR3 planted underneath the review\n")
        ok, detail = wk.commit_file(rel, expect=stale_hash)
        check(not ok and "expected" in detail and "found" in detail,
              "accepting a stale render refuses rather than committing blind")
        check(v.head() == head_before, "…and HEAD does not move")
    os.environ.pop("VORI_HOME", None)

    # -- reviewdefer: the third door, and its durability ----------------------
    from vori import review_queue
    review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")

    with tempfile.TemporaryDirectory() as repo2:
        git(repo2, "init", "-q")
        git(repo2, "config", "user.email", "t@t")
        git(repo2, "config", "user.name", "t")
        with open(os.path.join(repo2, "f.py"), "w") as f:
            f.write("x = 1\n")
        git(repo2, "add", ".")
        git(repo2, "commit", "-qm", "base")
        base2 = git(repo2, "rev-parse", "--short", "HEAD").stdout.strip()
        with open(os.path.join(repo2, "f.py"), "w") as f:
            f.write("x = 2\n")

        with tempfile.TemporaryDirectory() as td2:
            store2 = tasks.TaskStore(root=td2)
            store2.save(tasks.TaskRecord(
                label="deferred-one", title="the deferred one",
                status=tasks.FINISHED, worktree_path=repo2, base_commit=base2))

            runtime.reset()
            rt2 = runtime.get()
            notes2 = []
            rv2 = ReviewManager(FakePool(store2),
                                announce=lambda *_: None,
                                notify_agent=lambda l, t, h=None, o=None: notes2.append((l, t)))

            ok, rid, _ = rv2.open_for_agent("deferred-one")
            check(ok, "reviewdefer: opens normally before deferring")
            locked_path = os.path.join(repo2, "f.py")
            stranger_ok, why = rv2.table.check(locked_path)
            check(not stranger_ok and why == DENY_REASON,
                  "reviewdefer: the file is leased while the review is open")

            ok, msg = rv2.defer()
            check(ok and "parked" in msg, "reviewdefer: defer succeeds and says so")
            check(rv2.view() == {}, "reviewdefer: the surface is closed after defer")
            unlocked_ok, _ = rv2.table.check(locked_path)
            check(unlocked_ok, "reviewdefer: defer releases the file lock")
            check(notes2 == [],
                  "reviewdefer: the producing agent hears nothing on defer")

            items = review_queue.list_items()
            check(len(items) == 1 and items[0]["label"] == "deferred-one"
                  and items[0]["kind"] == "review-pending"
                  and items[0]["display"] == "the deferred one",
                  "reviewdefer: the parked review is durable on disk")
            snap, _ = rt2.snapshot("review")
            check(len(snap.get("pending", [])) == 1,
                  "reviewdefer: …and published on the review slice for the chip")

            # a restart: a brand-new manager, same disk under it
            runtime.reset()
            rt3 = runtime.get()
            rv3 = ReviewManager(FakePool(store2), announce=lambda *_: None,
                                notify_agent=lambda *_: None)
            snap2, _ = rt3.snapshot("review")
            check(len(snap2.get("pending", [])) == 1
                  and snap2["pending"][0]["label"] == "deferred-one",
                  "reviewdefer: a parked review survives a restart, re-seeded "
                  "from disk with no session memory of ever parking it")

            # reopen-from-chip: the very same door it was opened through
            ok, rid2, _ = rv3.open_for_agent("deferred-one")
            check(ok, "reviewdefer: reopening a parked review works")
            check(review_queue.list_items() == [],
                  "reviewdefer: reopening clears the durable entry")
            snap3, _ = rt3.snapshot("review")
            check(snap3.get("pending", []) == [],
                  "reviewdefer: …and the chip (the published pending list) is gone")

            ok, msg = rv3.accept("fine as is")
            check(ok, "reviewdefer: accept still works after a reopen")
            check(review_queue.list_items() == [],
                  "reviewdefer: accept leaves nothing parked behind")

    # -- the dangling chip: review-deferral-stuck.md §7A, reproduced exactly --
    #
    # Live proof on disk was a parked review ("channels") whose target had
    # been archived out of the live registry and whose worktree had been
    # reaped (worktree_path == ""). Two independent dead shapes, both must
    # self-clear rather than leave a chip nothing can ever reopen.
    with tempfile.TemporaryDirectory() as td4:
        store4 = tasks.TaskStore(root=td4)
        # "gone-entirely": parked, but never (or no longer) in the live
        # registry at all — the archived-record case.
        review_queue.put("gone-entirely", label="gone-entirely",
                         display="gone entirely",
                         target={"type": "task", "label": "gone-entirely"})
        # "worktree-reaped": still a live record, but the janitor already
        # took its worktree back — the "double dead" case §2 calls out.
        store4.save(tasks.TaskRecord(label="worktree-reaped",
                                     status=tasks.FINISHED,
                                     worktree_path=""))
        review_queue.put("worktree-reaped", label="worktree-reaped",
                         display="worktree reaped",
                         target={"type": "task", "label": "worktree-reaped"})
        # a genuinely live parked review, alongside the two dead ones, to
        # prove reconciliation is selective rather than a blunt wipe
        store4.save(tasks.TaskRecord(label="still-good", status=tasks.FINISHED,
                                     worktree_path=td4))
        review_queue.put("still-good", label="still-good", display="still good",
                         target={"type": "task", "label": "still-good"})
        check(len(review_queue.list_items()) == 3,
              "dangling-chip: all three park durably before any reconciliation")

        # boot: a brand-new ReviewManager (§7A.2's "on boot") must self-heal
        # the disk file on construction, the same seeding pass that
        # publishes a survivor's chip after a restart
        runtime.reset()
        rt4 = runtime.get()
        rv4 = ReviewManager(FakePool(store4), announce=lambda *_: None,
                            notify_agent=lambda *_: None)
        remaining = {i["key"] for i in review_queue.list_items()}
        check(remaining == {"still-good"},
              "dangling-chip: boot reconciliation drops both dead entries "
              "and keeps the live one")
        snap4, _ = rt4.snapshot("review")
        check({i["key"] for i in snap4.get("pending", [])} == {"still-good"},
              "dangling-chip: …and republishes the slice so the dead chips "
              "disappear from the browser without a restart")

        # the janitor sweep's hook (§7A.2's "in the janitor sweep"): re-park
        # a dead one behind reconcile_pending's back, then prove the hook
        # the Janitor calls on every pass clears it too
        review_queue.put("gone-again", label="gone-again", display="gone again",
                         target={"type": "task", "label": "gone-again"})
        rv4.reconcile_pending()
        check("gone-again" not in {i["key"] for i in review_queue.list_items()},
              "dangling-chip: the janitor's reconcile_pending hook clears a "
              "dead entry mid-session, not just at boot")

        # clicking a chip that is already dead (§7A.3): the failed reopen
        # must remove the chip rather than leave it clickable forever. Park
        # it directly (bypassing reconcile) to prove open_for_agent itself
        # — not just the next publish — is what clears it.
        review_queue.put("click-me-dead", label="click-me-dead",
                         display="click me dead",
                         target={"type": "task", "label": "click-me-dead"})
        ok, why, _ = rv4.open_for_agent("click-me-dead")
        check(not ok and "no agent" in why,
              "dangling-chip: clicking a chip with no record answers, "
              "same as always")
        check("click-me-dead" not in {i["key"] for i in review_queue.list_items()},
              "dangling-chip: …and the click itself removes the dead chip")

    # -- reviewstuck: the chip ages out, and the × removes it -----------------
    # A parked review must be removable, by age and by hand. A parked review
    # had NO expiry at all (`deferred_at` was written on every park and read
    # by nobody), and there was no way to bin one by hand.
    review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")
    runtime.reset()
    rt5 = runtime.get()

    with tempfile.TemporaryDirectory() as repo5:
        git(repo5, "init", "-q")
        git(repo5, "config", "user.email", "t@t")
        git(repo5, "config", "user.name", "t")
        with open(os.path.join(repo5, "g.py"), "w") as f:
            f.write("y = 1\n")
        git(repo5, "add", ".")
        git(repo5, "commit", "-qm", "base")
        base5 = git(repo5, "rev-parse", "--short", "HEAD").stdout.strip()
        with open(os.path.join(repo5, "g.py"), "w") as f:
            f.write("y = 2\n")

        with tempfile.TemporaryDirectory() as td5:
            store5 = tasks.TaskStore(root=td5)
            for label in ("fresh-one", "stale-one", "forget-me", "keep-me"):
                store5.save(tasks.TaskRecord(label=label, status=tasks.FINISHED,
                                             worktree_path=repo5,
                                             base_commit=base5))
            spoken5: list[str] = []
            rv5 = ReviewManager(FakePool(store5), announce=spoken5.append,
                                notify_agent=lambda *_: None)

            def backdate(key: str, hours: float) -> None:
                items = review_queue._load()
                items[key]["deferred_at"] = time.time() - hours * 3600
                review_queue._save(items)

            for label in ("stale-one", "fresh-one"):
                rv5.open_for_agent(label)
                rv5.defer()
            backdate("stale-one", 25)

            # expire() itself: past the TTL goes, inside it stays, and an
            # entry with no stamp at all is malformed rather than ancient —
            # treating a missing key as 0.0 would bin it on sight
            review_queue.put("unstamped", label="unstamped", display="unstamped",
                             target={"type": "task", "label": "unstamped"})
            items = review_queue._load()
            del items["unstamped"]["deferred_at"]
            review_queue._save(items)

            gone = review_queue.expire()
            check([e["key"] for e in gone] == ["stale-one"],
                  "reviewstuck: expire() drops the entry past TTL and only that one")
            left = {i["key"] for i in review_queue.list_items()}
            check(left == {"fresh-one", "unstamped"},
                  "reviewstuck: …an entry inside the window stays, and an entry "
                  "with no `deferred_at` is left alone rather than read as ancient")
            review_queue.pop("unstamped")

            # the TTL is wired into the publish, not merely callable: nothing
            # calls expire() but `_live_pending`, which runs on every publish
            # and at boot — so a stale chip clears the next time anything
            # touches the review slice, and nothing is missed while vori is shut
            rv5.open_for_agent("fresh-one")
            rv5.defer()
            backdate("fresh-one", 30)
            check(len(rt5.snapshot("review")[0].get("pending", [])) == 1,
                  "reviewstuck: the stale chip is still published before the publish that ages it")
            rv5.reconcile_pending()
            check(review_queue.list_items() == [],
                  "reviewstuck: the next publish ages the stale chip out of the durable file")
            check(rt5.snapshot("review")[0].get("pending", []) == [],
                  "reviewstuck: …and out of the slice the heading renders from, "
                  "so the heading stops claiming what is not on screen")
            check(spoken5 == [],
                  "reviewstuck: a park aging out is silent — no announcement for "
                  "a chip nobody was looking at")

            # the × : one parked review, one removal, the rest untouched
            for label in ("forget-me", "keep-me"):
                rv5.open_for_agent(label)
                rv5.defer()
            ok, msg = rv5.forget("forget-me")
            check(ok and "forget-me" in msg and "scratchpad" in msg,
                  "reviewstuck: forget() removes the one it names and says which")
            check({i["key"] for i in review_queue.list_items()} == {"keep-me"},
                  "reviewstuck: …and takes exactly one chip, not the row")
            check({i["key"] for i in rt5.snapshot("review")[0]["pending"]}
                  == {"keep-me"},
                  "reviewstuck: …with the published chip row agreeing")
            ok, why = rv5.forget("never-parked")
            check(not ok and "isn't parked" in why,
                  "reviewstuck: forgetting something that isn't parked refuses in words")

            # the load-bearing half: a heading that clears while a lock stays
            # held would be a worse bug than the one we started with. forget()
            # can only ever touch a PARKED entry — an open review is not in
            # the queue — so it cannot be a back door out of a lease.
            locked5 = os.path.join(repo5, "g.py")
            ok, rid5, _ = rv5.open_for_agent("keep-me")
            check(not rv5.table.check(locked5)[0],
                  "reviewstuck: the reopened review holds the lease again")
            ok, why = rv5.forget("keep-me")
            check(not ok,
                  "reviewstuck: forgetting the key of an OPEN review is refused")
            check(not rv5.table.check(locked5)[0] and rv5.view() != {},
                  "reviewstuck: …so the refusal leaves the lease held and the "
                  "review open, rather than clearing the heading over a locked file")

            # and the same claim from the other side: R9 expiry of an OPEN
            # review releases its lease before the surface closes, so an
            # expired review can never leave a lock behind either
            rv5.table._timeout_s = 0.2
            time.sleep(0.3)
            rv5.table.sweep()
            check(rv5.view() == {},
                  "reviewstuck: an open review past R9 closes its surface")
            check(rv5.table.check(locked5)[0]
                  and rv5.table.visible() == {},
                  "reviewstuck: …and releases the file lock on the way out")
            check(any("timed out" in s for s in spoken5),
                  "reviewstuck: …saying so out loud, which defer never does")
            # put R9 back before anything else opens — a 0.2s idle window on
            # the manager's own table would expire the next review mid-test
            rv5.table._timeout_s = 30 * 60

            # defer → forget with no lease ever taken back: the parked chip
            # costs exactly the chip
            rv5.open_for_agent("keep-me")
            rv5.defer()
            check(rv5.table.visible() == {},
                  "reviewstuck: defer leaves nothing held")
            ok, _ = rv5.forget("keep-me")
            check(ok and review_queue.list_items() == []
                  and rv5.table.visible() == {},
                  "reviewstuck: binning a parked chip releases nothing because "
                  "there is nothing left to release")

    CFG.STATE_STORE = False
    runtime.reset()
    n = 60
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
