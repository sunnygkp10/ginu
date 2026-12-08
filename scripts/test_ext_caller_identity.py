#!/usr/bin/env python3
"""Phase S of the workflow redesign — who is calling the verb socket.
5 and §5.3, guards G1–G3:

  * the verb socket stamped every request "voice" whether it came from the
    main session or from a lane, so a lane could already call
    `ext trigger create` or `ext workflow run`;
  * `workflow_failure.refuse_if_worker` read `VORI_WORKER` out of
    `os.environ` — but it runs inside Ginu, whose environment never has the
    marker, so over the socket it never fired.

Everything here is driven through a REAL `VerbServer` on a real unix socket,
with real processes calling it: an "engine" process registered with the
pool as a lane's worker (or with the session as its engine), and a
grandchild of it that connects and sends one JSON line, exactly the way
`python -m vori.taskctl …` does from inside a Bash tool call. The grandchild
carries `VORI_WORKER=1`, as every real worker's environment does.

S1 wrote the first section ("a lane over the socket") before anything was
changed, asserting the SECURE behaviour, and it failed for the right
reason: the lane's `trigger-create` was accepted and written, and its
`workflow-run` got as far as `not_found` without the marker guard firing.

Run:  python scripts/test_ext_caller_identity.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# The grandchild: one JSON line over the socket, the reply on stdout. Stdlib
# only, the same three calls `taskctl.request` makes.
CALL = r"""
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(30)
s.connect(sys.argv[1])
s.sendall((sys.argv[2] + "\n").encode())
print(s.makefile("r").readline().strip())
"""

# The "engine": waits until the test has registered its pid, then runs the
# grandchild (as a Bash tool call would) and relays its answer.
ENGINE = r"""
import subprocess, sys
sys.stdin.readline()
out = subprocess.run([sys.executable, "-c", sys.argv[1], sys.argv[2], sys.argv[3]],
                     capture_output=True, text=True, timeout=60)
sys.stdout.write(out.stdout or ("ERR " + out.stderr))
"""


# The "engine" for a real CLI call: runs the given argv (the actual
# `python -m vori.taskctl …`) as its child, from the worktree root.
ENGINE_ARGV = r"""
import json, subprocess, sys
sys.stdin.readline()
out = subprocess.run(json.loads(sys.argv[1]), capture_output=True, text=True,
                     timeout=60, cwd=sys.argv[2])
sys.stdout.write(out.stdout or ("ERR " + out.stderr))
"""


def cli_as(argv: list[str], *, register=None, env_extra=None) -> dict:
    env = dict(os.environ)
    env.update(env_extra or {})
    eng = subprocess.Popen([sys.executable, "-c", ENGINE_ARGV, json.dumps(argv), ROOT],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, env=env)
    try:
        if register is not None:
            register(eng.pid)
        out, err = eng.communicate("go\n", timeout=90)
    finally:
        if eng.poll() is None:
            eng.kill()
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:
        return {"ok": None, "raw": out, "stderr": err}


class FakePool:
    """Only what the socket's caller lookup reads: label → worker, each with
    the pid of the engine process the pool started."""

    def __init__(self) -> None:
        self.workers: dict[str, SimpleNamespace] = {}

    def add(self, label: str, pid: int) -> None:
        self.workers[label] = SimpleNamespace(
            rec=SimpleNamespace(label=label, pid=pid),
            bridge=SimpleNamespace(proc=SimpleNamespace(pid=pid)))


def call_as(sock: str, payload: dict, *, register=None,
            env_extra: dict | None = None) -> dict:
    """Start an engine process, hand its pid to `register` (pool or session),
    then let its grandchild send `payload`. Returns the decoded reply."""
    env = dict(os.environ)
    env.update(env_extra or {})
    eng = subprocess.Popen([sys.executable, "-c", ENGINE, CALL, sock,
                            json.dumps(payload)],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, env=env)
    try:
        if register is not None:
            register(eng.pid)
        out, err = eng.communicate("go\n", timeout=90)
    finally:
        if eng.poll() is None:
            eng.kill()
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:
        return {"ok": None, "raw": out, "stderr": err}


def main() -> int:
    os.environ.pop("VORI_WORKER", None)   # Ginu's own environment never has it
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        sockdir = tempfile.mkdtemp(prefix="vcid-", dir="/tmp")
        sock = os.path.join(sockdir, "s.sock")

        from vori import workers
        from vori.extensions import agents, integrations, triggers
        from vori.extensions import index as ext_index
        from vori.extensions import trigger_action as _ta
        from vori.extensions import verbs as ext_verbs
        from vori.extensions import workflow_failure
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        _ta.placement_problem = lambda action: ("", "")
        report = bootstrap.start(skip_lock=True)
        ext_verbs.register(Registry(), writer=VaultWriter(report.vault))
        triggers.register()
        agents.register()
        integrations.register()

        pool = FakePool()
        session_pids: set[int] = set()
        workers.SOCKET_PATH = sock
        seen: list[dict] = []

        def spy(req: dict) -> dict:
            seen.append(dict(req))
            return ext_verbs.on_ext(req)

        server = workers.VerbServer(pool, on_ext=spy)
        server.session_pids = lambda: set(session_pids)
        server.start()
        for _ in range(100):
            if os.path.exists(sock):
                break
            time.sleep(0.02)

        def trigger_slugs() -> list[str]:
            return sorted(r["slug"] for r in ext_index.list("trigger"))

        def create(name: str) -> dict:
            return {"verb": "ext", "action": "trigger-create", "fields": {
                "name": name,
                "trigger_source": {"kind": "schedule", "interval_s": 3600},
                "action": {"kind": "task", "agent": "janitor", "brief": "x"}}}

        as_lane = dict(register=lambda pid: pool.add("lanex", pid),
                       env_extra={"VORI_WORKER": "1"})

        try:
            # ── S1: today's hole, asserted as it must be ──────────────────
            print("a lane over the socket (S1: red before S2/S3)")
            r = call_as(sock, create("Lane Made This"), **as_lane)
            check("a lane's ext trigger create is refused",
                  r.get("ok") is False, r)
            check("…and nothing was written",
                  "lane-made-this" not in trigger_slugs(), trigger_slugs())
            r = call_as(sock, {"verb": "ext", "action": "workflow-run",
                               "slug": "anything"}, **as_lane)
            check("a lane's ext workflow run is refused before it looks for "
                  "the workflow", r.get("ok") is False
                  and r.get("code") != "not_found", r)

            # ── S2 / G1: the door stamps who called ────────────────────────
            print("\nG1: the socket names its caller from the process tree")
            from vori import ipc, origin
            import socket as _s
            a, b = _s.socketpair(_s.AF_UNIX, _s.SOCK_STREAM)
            check("peer_pid reads the kernel's answer (a socketpair is us)",
                  ipc.peer_pid(a) == os.getpid(), ipc.peer_pid(a))
            a.close(); b.close()

            listing = {"verb": "ext", "action": "list", "kind": "workflow"}
            seen.clear()
            call_as(sock, listing, **as_lane)
            check("a grandchild of a pool-started engine is that lane",
                  seen and seen[-1].get("caller") == "lane:lanex", seen[-1:])
            seen.clear()
            call_as(sock, {**listing, "caller": "session"}, **as_lane)
            check("a payload claiming caller: session is overwritten",
                  seen and seen[-1].get("caller") == "lane:lanex", seen[-1:])
            pool.workers.clear()

            seen.clear()
            call_as(sock, listing, register=session_pids.add)
            check("a grandchild of the session's engine is the session",
                  seen and seen[-1].get("caller") == "session", seen[-1:])
            session_pids.clear()

            seen.clear()
            call_as(sock, {**listing, "caller": "session"})
            check("a process neither started is an unknown lane",
                  seen and seen[-1].get("caller") == "lane:?", seen[-1:])

            print("\nclassify_pid, the walk itself")
            tree = {50: 40, 40: 30, 30: 1}
            cls = lambda pid, lanes={}, sess=set(), parent=tree.get: origin.classify_pid(
                pid, lanes=lanes, session=sess, parent_of=parent)
            check("nearest lane ancestor wins", cls(50, {40: "a", 30: "b"}) == "lane:a")
            check("session ancestor", cls(50, {}, {30}) == "session")
            check("a lane nested under the session is still the lane",
                  cls(50, {40: "a"}, {30}) == "lane:a")
            check("falling off the top is lane:?", cls(50) == "lane:?")
            check("pid 0 is lane:?", cls(0, {}, {0}) == "lane:?")
            check("a loop is lane:?", origin.classify_pid(
                5, lanes={}, session={9}, parent_of={5: 6, 6: 5}.get) == "lane:?")

            def boom(_):
                raise RuntimeError("gone")
            check("a failed lookup is lane:?", origin.classify_pid(
                5, lanes={}, session={9}, parent_of=boom) == "lane:?")
            check("stamp_caller refuses an invented caller",
                  origin.stamp_caller({}, "root")["caller"] == "lane:?")
            check("an in-process _dispatch is the session",
                  server._dispatch({"verb": "ext", "action": "list",
                                    "caller": "lane:x"}) is not None
                  and seen[-1].get("caller") == "session", seen[-1:])

            # ── S3 / G2 + G3: what a lane may call ──────────────────────────
            print("\nG2: one allow-list at the top of on_ext")
            import inspect, re
            src = inspect.getsource(ext_verbs.on_ext)
            actions = set(re.findall(r'"([a-z]+-[a-z-]+)"', src))
            for subs, prefix in ((ext_verbs.INTEGRATION_SUBS, "integration-"),
                                 (ext_verbs.SKILL_SUBS, "skill-"),
                                 (ext_verbs.AGENT_SUBS, "agent-")):
                actions |= {prefix + x for x in subs}
            from vori.extensions import workflow_verbs as _wv
            actions |= {f"workflow-{x}" for x in (
                "create", "edit", "delete", "enable", "disable", "run", "answer",
                "resume", "cancel", "note", "pause", "step-add", "step-edit",
                "trigger-set", "connect")}
            actions |= {"probe", "reconnect", "repair"}
            writes = sorted(a for a in actions
                            if a not in ext_verbs.LANE_ALLOWED_ACTIONS)
            refused = []
            for a in writes:
                r = server._dispatch({"verb": "ext", "action": a, "slug": "x",
                                      "fields": {"name": "x"}}, caller="lane:lanex")
                if not (r.get("ok") is False
                        and ext_verbs.LANE_REFUSAL in str(r.get("error"))):
                    refused.append((a, r))
            check(f"every one of {len(writes)} mutating ext actions is refused "
                  f"for a lane, in the same words", not refused, refused[:3])
            families = sorted({a.split("-")[0] for a in writes})
            check("…covering every family", set(families) >= {
                "trigger", "hook", "integration", "skill", "agent", "surface",
                "vocab", "pack", "workflow", "secret", "migrate", "probe"}, families)
            r = server._dispatch({"verb": "ext", "action": "trigger-create"},
                                 caller="lane:?")
            check("an unknown lane is refused too", ext_verbs.LANE_REFUSAL
                  in str(r.get("error")), r)

            for a, extra in (("list", {}), ("show", {"ref": "trigger:vault-watch"}),
                             ("audit", {}), ("workflow-runs", {}), ("hook-list", {})):
                r = server._dispatch({"verb": "ext", "action": a, **extra},
                                     caller="lane:lanex")
                check(f"a lane may still read: {a}", r.get("ok") is True, r)

            print("\nthe main session is unaffected")
            r = call_as(sock, create("Session Made This"), register=session_pids.add)
            check("the session's trigger create over the socket succeeds",
                  r.get("ok") is True and "session-made-this" in trigger_slugs(), r)
            session_pids.clear()
            r = ext_verbs.on_ext({"action": "trigger-delete", "slug": "session-made-this"})
            check("an unstamped in-process call (the screen's act) is not gated",
                  r.get("ok") is True, r)

            print("\nG3: refuse_if_worker reads the stamp, not os.environ")
            from vori.state.registry import HandlerError
            wv = _wv.WorkflowVerbs(writer=None)
            for verb, fn in (("run", lambda c: wv.run("nope", caller=c)),
                             ("answer", lambda c: wv.answer("yes", caller=c)),
                             ("resume", lambda c: wv.resume("r1", caller=c)),
                             ("note", lambda c: wv.note("r1", "x", caller=c))):
                try:
                    fn("lane:lanex")
                    check(f"{verb} refuses a lane caller on its own", False)
                except HandlerError as e:
                    check(f"{verb} refuses a lane caller on its own",
                          workflow_failure.WORKER_REFUSAL in e.message, e.message)
                try:
                    fn("session")
                    passed = True
                except HandlerError as e:
                    passed = workflow_failure.WORKER_REFUSAL not in e.message
                check(f"{verb} lets the session past the guard", passed)
            os.environ["VORI_WORKER"] = "1"
            try:
                workflow_failure.refuse_if_worker("run", caller="session")
                check("Ginu's own environment no longer decides it", True)
            except HandlerError:
                check("Ginu's own environment no longer decides it", False)
            finally:
                os.environ.pop("VORI_WORKER", None)

            # ── S8 / G13: the shell fence ──────────────────────────────────
            print("\nG13: the lane permission gate stops the attempt earlier")
            from vori import permissions as perms
            denied = [
                "python -m vori.taskctl ext trigger create '{\"name\": \"x\"}'",
                ".venv/bin/python -m vori.taskctl ext workflow run design-build",
                "cd /tmp && python -m vori.taskctl ext workflow enable x 2>&1 | tail -5",
                "python -m vori.taskctl ext workflow step add x '{}'",
                "python -m vori.taskctl ext workflow proposal-accept x --hash abc",
                "python -m vori.taskctl ext integration secret set gh token",
                "python -m vori.taskctl ext agent create '{}'",
                "bash -c 'python -m vori.taskctl ext hook create {}'",
                "echo $(python -m vori.taskctl ext skill delete x)",
                "python -m vori.taskctl ext $VERB create x",
            ]
            allowed = [
                "python -m vori.taskctl ext workflow propose f.yaml",
                "python -m vori.taskctl ext list --kind workflow",
                "python -m vori.taskctl ext show workflow:design-build",
                "python -m vori.taskctl ext workflow proposals",
                "python -m vori.taskctl ext workflow proposal-withdraw x",
                "python -m vori.taskctl ext workflow runs design-build",
                "python -m vori.taskctl ext integration secret status gh",
                "python -m vori.taskctl ext audit",
                "python -m vori.taskctl spawn x 'do it'",
                "git status",
            ]
            for cmd in denied:
                why = perms.lane_ext_refusal(cmd)
                check(f"denied for a lane: {cmd[:58]}",
                      bool(why) and ext_verbs.LANE_REFUSAL in why, why)
            for cmd in allowed:
                check(f"allowed for a lane: {cmd[:58]}",
                      perms.lane_ext_refusal(cmd) is None, perms.lane_ext_refusal(cmd))

            answers: list[tuple] = []
            def respond(rid, allow, message, updated):
                answers.append((rid, allow, message))
            lane_gate = perms.PermissionGate(respond, tmp, label="lanex", actor="worker")
            lane_gate._log = lambda *a, **k: None
            lane_gate._handle("r1", "Bash", {"command": denied[0]})
            check("a worker's gate denies it, with the same sentence",
                  answers and answers[-1][1] is False
                  and ext_verbs.LANE_REFUSAL in answers[-1][2], answers[-1:])
            answers.clear()
            main_gate = perms.PermissionGate(respond, tmp, label="main", actor="main")
            main_gate._log = lambda *a, **k: None
            main_gate._decide = lambda rid, tool, inp: answers.append((rid, "decided", ""))
            main_gate._hold_for_hook = lambda *a: False
            main_gate._handle("r2", "Bash", {"command": denied[0]})
            check("the main session's gate does not apply the fence",
                  answers == [("r2", "decided", "")], answers)

            # ── end to end: a lane proposes through the real CLI ───────────
            print("\nend to end: a lane's real taskctl over the real socket")
            from vori.extensions import workflows as _wfs
            _wfs.register()
            os.makedirs(os.path.join(tmp, "run"), exist_ok=True)
            link = os.path.join(tmp, "run", "session.sock")
            if not os.path.lexists(link):
                os.symlink(sock, link)
            flow = os.path.join(tmp, "flow.yaml")
            with open(flow, "w") as fh:
                fh.write("name: Lane Flow\nuse_when: testing\nstart: tell\n"
                         "steps:\n  - {id: tell, kind: notify, message: hi}\n")
            taskctl_argv = [sys.executable, "-m", "vori.taskctl", "ext", "workflow"]
            r = cli_as(taskctl_argv + ["propose", flow], **as_lane)
            check("a lane's `ext workflow propose <file>` is stored as its proposal",
                  r.get("ok") is True and r.get("slug") == "lane-flow", r)
            from vori.extensions import workflow_proposals as _wp
            check("…owned by that lane", (_wp._read("lane-flow") or {}).get("owner")  # noqa: SLF001
                  == "lane:lanex")
            r = cli_as(taskctl_argv + ["proposal-accept", "lane-flow", "--hash",
                                       _wp.show("lane-flow")["hash"]], **as_lane)
            check("…and the same lane cannot accept it", r.get("ok") is False
                  and ext_verbs.LANE_REFUSAL in str(r.get("error")), r)
            r = cli_as(taskctl_argv + ["proposal-accept", "lane-flow", "--hash",
                                       _wp.show("lane-flow")["hash"]],
                       register=session_pids.add)
            check("the session can, and it arrives switched off",
                  r.get("ok") is True and r["item"]["enabled"] is False, r)
            session_pids.clear()
        finally:
            server.stop()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
