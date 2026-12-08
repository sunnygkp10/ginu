#!/usr/bin/env python3
"""workspace-boundaries T16 — C2: "Which repo should this go in?".

Guards:
  - an unbound builder on a productless project is filed BLOCKED with the
    question and its three answers — no process, no worktree — and the
    liveness check never orphans it
  - each answer resolves: an existing folder (linked on the project, D2),
    "new one at <path>" (git init + first commit, then linked), "desk"
    (runs on the desk, nothing remembered)
  - a folder that is not a repo, a relative path and a vault path re-ask
  - the second builder on the same project asks nothing (C4)
  - a project with a product links on the product (`work` lists the new
    repo with its path); naming one of several repos sets the project's
    `repo:`
  - through the socket: `spawn` returns the question and starts nothing;
    `send` answers it
  - a workflow step is refused, not left blocked

Run:  python scripts/test_c2_flow.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import placement_testkit as kit  # noqa: E402  (sets VORI_HOME first)

from vori import placement, taskctl, tasks, workers  # noqa: E402
from vori.extensions import workflow_step_agent  # noqa: E402
from vori.storage import paths  # noqa: E402

for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@t"),
             ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@t")):
    os.environ[k] = v

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def real(p: str) -> str:
    return os.path.realpath(p) if p else ""


def blocked(pool, label: str) -> tasks.TaskRecord:
    return pool.store.load(label)


def main() -> int:
    code = os.path.join(kit.HOME, "code")
    os.makedirs(code)
    kit.CFG.WORKDIR = kit.HOME
    work, pool = kit.setup()
    book = kit.git_repo(os.path.join(code, "book"))
    plain = os.path.join(code, "plain")
    os.makedirs(plain)
    ok, proj = work.project_create(name="branding")
    work.section_write(scope=f"projects/{proj}", file="tasks.md",
                       content="# Tasks\n\n- [ ] One\n- [ ] Two\n- [ ] Three\n- [ ] Four\n")

    print("blocks with the question")
    ok, why = pool.spawn("b1", "write", title="One", role="assistant", project=proj)
    rec = blocked(pool, "b1")
    check("not spawned; the reply carries the question",
          not ok and why.startswith(placement.ASK_WHICH_REPO), why)
    check("record is BLOCKED on it", rec is not None and rec.status == tasks.BLOCKED
          and rec.question == placement.ASK_WHICH_REPO, rec and rec.status)
    check("three answers offered", len(rec.question_options) == 3
          and "desk" in rec.question_options, str(rec.question_options))
    check("no process, no worktree", pool.get("b1") is None and not rec.worktree_path
          and not rec.pid and not rec.spawned_at)
    check("the liveness check does not call it dead", pool._is_dead(rec) is False)
    check("...nor orphans it", pool._reconcile(rec) is False
          and blocked(pool, "b1").status == tasks.BLOCKED)
    check("query shows the options", pool.query("b1").get("options") == rec.question_options,
          str(pool.query("b1")))

    print("answers that re-ask")
    for name, answer, want in (
            ("a folder that is not a repo", plain, "isn't a git repository"),
            ("a relative path", "code/book", "full path"),
            ("the vault", str(paths.vault()), "memory")):
        ok, why = pool.answer_placement("b1", answer)
        rec = blocked(pool, "b1")
        check(f"{name} re-asks", not ok and want in why and rec.status == tasks.BLOCKED
              and rec.question_options, why)
    check("nothing was linked", work.project(proj)["repo"] == "")

    print("answer 1: an existing folder")
    ok, why = pool.answer_placement("b1", book)
    rec = kit.wait_closed(pool, "b1")
    check("runs", ok, why)
    check("cut from that folder", real(rec.repo) == book and rec.store == "repo"
          and rec.store_source == "project", f"{rec.repo} {rec.store_source}")
    check("question cleared", rec.question == "" and rec.question_options == [])
    check("productless project now carries the link (D2)",
          work.project(proj)["repo"] == "book" and real(work.project_repo_path(proj)) == book,
          f"{work.project(proj)['repo']} {work.project_repo_path(proj)}")
    ok, label = pool.spawn("b2", "more", title="Two", role="assistant", project=proj)
    check("the second builder asks nothing (C4)", ok and real(pool.store.load(label).repo) == book,
          label)
    kit.wait_closed(pool, label)

    print("answer 2: new one at <path>")
    ok, fresh = work.project_create(name="fresh idea")
    ok, label = pool.queue_task("n1", "start it", title="t", executor="assistant",
                                place_project=fresh)
    ran, why = pool.run_queued(label)
    check("a queued builder blocks at run time", not ran
          and blocked(pool, label).status == tasks.BLOCKED, why)
    target = os.path.join(code, "fresh-repo")
    ok, why = pool.answer_placement(label, f"new one at {target}")
    rec = kit.wait_closed(pool, label)
    check("runs", ok, why)
    check("a repo was made there, on main, with a commit",
          os.path.isdir(os.path.join(target, ".git")) and rec.base_branch == "main"
          and bool(rec.base_commit), f"{rec.base_branch} {rec.base_commit}")
    check("and the lane was cut from it", real(rec.repo) == real(target), rec.repo)
    check("linked to the project", work.project(fresh)["repo"] == "fresh-repo")
    nonempty = os.path.join(code, "has-files")
    os.makedirs(nonempty)
    open(os.path.join(nonempty, "x"), "w").close()
    ok, label = pool.queue_task("n2", "p", title="t", executor="assistant",
                                place_project=work.project_create(name="other idea")[1])
    pool.run_queued(label)
    ok, why = pool.answer_placement(label, f"new one at {nonempty}")
    check("new one at a folder with files re-asks", not ok and "already has files" in why
          and not os.path.exists(os.path.join(nonempty, ".git")), why)

    print("answer 3: desk")
    ok, why = pool.answer_placement(label, "desk")
    rec = kit.wait_closed(pool, label)
    check("runs on the desk", ok and rec.store == "desk" and rec.store_source == "explicit"
          and real(rec.repo) == real(str(paths.desk())), f"{why} {rec.store}")
    check("nothing remembered", work.project(rec.place_project)["repo"] == "")

    print("a project with a product links on the product")
    ok, prod = work.product_create(name="gadget")
    ok, pp = work.project_create(name="gadget work", product=prod)
    gadget = kit.git_repo(os.path.join(code, "gadget"), "git@github.com:acme/gadget.git")
    ok, label = pool.queue_task("g1", "p", title="t", executor="assistant", place_project=pp)
    pool.run_queued(label)
    ok, why = pool.answer_placement(label, gadget)
    rec = kit.wait_closed(pool, label)
    arts = work.product(prod)["artifacts"]
    check("runs from it", ok and real(rec.repo) == gadget, why)
    check("work lists the new repo artifact with its path",
          any(a["kind"] == "repo" and a["identity"] == "git@github.com:acme/gadget.git"
              and real(a["path"]) == gadget for a in arts), str(arts))
    check("one repo on the product: the project needs no repo:", work.project(pp)["repo"] == "")

    print("several repos: naming one sets the project's repo:")
    second = kit.git_repo(os.path.join(code, "gadget-two"))
    work.artifact_add(product=prod, kind="repo", identity="gadget-two", name="Gadget Two")
    work.map_artifact(prod, "gadget-two", second)
    ok, label = pool.queue_task("g2", "p", title="t", executor="assistant", place_project=pp)
    pool.run_queued(label)
    rec = blocked(pool, label)
    check("asks which", rec.status == tasks.BLOCKED and rec.question.startswith("Which repo for")
          and "Gadget Two" in rec.question_options, f"{rec.question} {rec.question_options}")
    ok, why = pool.answer_placement(label, "Gadget Two")
    rec = kit.wait_closed(pool, label)
    check("runs in the named one", ok and real(rec.repo) == second, why)
    check("and remembers it on the project", work.project(pp)["repo"] == "gadget-two")

    print("the socket: spawn returns the question, send answers it")
    workers.SOCKET_PATH = os.path.join(kit.HOME, "s.sock")
    server = workers.VerbServer(pool)
    server.start()
    try:
        r = taskctl.request({"verb": "spawn", "label": "sock", "prompt": "p",
                             "title": "Three", "role": "assistant", "project": proj,
                             }, path=workers.SOCKET_PATH)
        check("a linked project spawns straight through the socket", r.get("ok") is True
              and pool.get(r.get("label", "")) is not None, str(r))
        if r.get("label"):
            kit.wait_closed(pool, r["label"])
        r = taskctl.request({"verb": "spawn", "label": "sock2", "prompt": "p",
                             "title": "t", "role": "assistant"}, path=workers.SOCKET_PATH)
        check("an unbound one returns the question and starts nothing",
              r.get("ok") is False and r["error"].startswith(placement.ASK_WHICH_REPO)
              and pool.get("sock2") is None, str(r))
        r = taskctl.request({"verb": "send", "label": "sock2", "text": "desk"},
                            path=workers.SOCKET_PATH)
        rec = kit.wait_closed(pool, "sock2")
        check("send answers it", r.get("ok") and rec.store == "desk", str(r))
        r = taskctl.request({"verb": "spawn", "label": "sock3", "prompt": "p",
                             "title": "t", "role": "assistant"}, path=workers.SOCKET_PATH)
        r = taskctl.request({"verb": "send", "label": "sock3", "text": book},
                            path=workers.SOCKET_PATH)
        rec = kit.wait_closed(pool, "sock3")
        check("no project or product: the folder is this task's own --repo",
              r.get("ok") and real(rec.repo) == book and rec.place_repo, str(r))
    finally:
        if hasattr(server, "stop"):
            server.stop()

    print("a workflow step refuses rather than blocking")
    n = len(pool.store.all())
    try:
        workflow_step_agent.run_agent_step(
            {"id": "w", "kind": "agent", "agent": "assistant", "prompt": "p"},
            workflow_slug="wf", run_id="r", pool=pool)
        check("refused", False, "spawned")
    except RuntimeError as e:
        check("refused with the question", str(e) == placement.ASK_WHICH_REPO, str(e))
    check("no blocked card left behind", len(pool.store.all()) == n)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
