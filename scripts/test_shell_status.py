"""Shell redesign phase 1 — the status fields, restart, close_idle, clean-up
and groups, against REAL tmux on a private `-L` socket.

    python scripts/test_shell_status.py
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import commands  # noqa: E402
from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
from tmux_testkit import private_socket, release  # noqa: E402

SOCK = private_socket()

from vori.state import runtime  # noqa: E402
from vori.shell import manager as mgr_mod  # noqa: E402
from vori.shell import registry as reg_mod  # noqa: E402
from vori.shell import tmux  # noqa: E402
from vori.shell.manager import ShellManager, scan_bell  # noqa: E402
from vori.shell import verbs as shell_verbs  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402

FAILS: list[str] = []
CHECKS = [0]
_SLUGS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    CHECKS[0] += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"   \033[2m{detail}\033[0m" if detail else ""))
    if not ok:
        FAILS.append(what)


def section(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m")


class FakeClient:
    def __init__(self):
        self.n = 0

    def try_send_bytes(self, payload: bytes) -> bool:
        self.n += 1
        return True


def wait_for(pred, timeout: float = 6.0, step: float = 0.05) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def make_shell(reg, cwd: str = "/tmp"):
    slug = f"stat{uuid.uuid4().hex[:8]}"
    _SLUGS.append(slug)
    tmux.new_session(slug, cols=80, rows=24, cwd=cwd)
    rec = reg.add_shell(name=slug, tmux_session=tmux.session_name(slug), cwd=cwd)
    return slug, rec


def type_line(slug: str, line: str) -> None:
    tmux.send_keys(slug, line)


def row_of(rt, sid: str):
    snap, _v = rt.snapshot("shells")
    return next((r for r in snap["shells"] if r["id"] == sid), None)


def refused(fn) -> str:
    """The HandlerError code a verb answered with, or '' if it went through."""
    try:
        fn()
    except HandlerError as e:
        return getattr(e, "code", "?")
    return ""


def settle(mgr) -> None:
    mgr.refresh(reconcile=True)
    mgr.sync()


def main() -> int:  # noqa: C901
    print("\n\033[1mshell status — real tmux, private socket\033[0m")
    pre = tmux.preflight()
    if not pre.ok:
        print(f"\n  tmux unavailable: {pre.hint}\n")
        return 1
    runtime.reset()
    rt = runtime.get()
    tmp = tempfile.mkdtemp(prefix="shellstat-")
    reg = reg_mod.Registry(path=os.path.join(tmp, "shells.json"))
    mgr = ShellManager(registry=reg, complain=lambda m: print(f"    \033[2m{m}\033[0m"))
    mgr.sync()
    verbs = Registry()
    shell_verbs.register(verbs, mgr)

    def run(verb, **params):
        return verbs.run_command(verb, params)

    def create(cwd):
        sid = run("shell.create", cwd=cwd)["id"]
        rec = reg.get_shell(sid)
        _SLUGS.append(tmux.slug_of(rec.tmux_session))
        return rec

    def stop(rec, line="exit 2"):
        type_line(tmux.slug_of(rec.tmux_session), line)
        return wait_for(lambda: (settle(mgr), row_of(rt, rec.id)["state"])[1] == "stopped")

    try:
        # ---- T1.1 ----------------------------------------------------------
        section("T1.1 — the slice carries state, busy, exit_code, attention, path")
        slug, rec = make_shell(reg, cwd="/tmp")
        settle(mgr)
        wait_for(lambda: (settle(mgr), not row_of(rt, rec.id)["busy"])[1])
        row = row_of(rt, rec.id)
        check(row and row["state"] == "running" and row["status"] == "running",
              "an idle shell is running", str(row and row["state"]))
        check(row and row["busy"] is False and row["exit_code"] is None
              and row["attention"] is False, "idle: not busy, no exit code, no attention")
        check(row and os.path.realpath(row["path"]) == os.path.realpath("/tmp"),
              "path is the live cwd", str(row and row["path"]))

        type_line(slug, "sleep 30")
        check(wait_for(lambda: (settle(mgr), row_of(rt, rec.id)["busy"])[1]),
              "a running command makes it busy")
        check(row_of(rt, rec.id)["cmd"] == "sleep", "and cmd names it",
              row_of(rt, rec.id)["cmd"])
        subprocess.run(tmux._argv("send-keys", "-t", tmux.session_name(slug), "C-c"))

        type_line(slug, "cd /usr")
        check(wait_for(lambda: (settle(mgr), os.path.realpath(row_of(rt, rec.id)["path"]))[1]
                       == os.path.realpath("/usr")), "path follows a cd")

        type_line(slug, "printf '\\007'")
        check(wait_for(lambda: (settle(mgr), row_of(rt, rec.id)["attention"])[1]),
              "a bell in a detached shell raises attention (tmux's flag)")

        type_line(slug, "exit 3")
        check(wait_for(lambda: (settle(mgr), row_of(rt, rec.id)["state"])[1] == "stopped"),
              "an exited shell is stopped, not lost")
        row = row_of(rt, rec.id)
        check(row["exit_code"] == 3 and row["status"] == "dead" and not row["busy"],
              "with its exit code, status dead, not busy", str((row["exit_code"], row["status"])))
        check("cd /usr" in tmux.capture(slug) or "exit 3" in tmux.capture(slug),
              "and its output is still there")

        slug2, rec2 = make_shell(reg)
        settle(mgr)
        tmux.kill(slug2)
        settle(mgr)
        row = row_of(rt, rec2.id)
        check(row["state"] == "lost" and row["status"] == "dead",
              "a vanished session is lost", str(row["state"]))
        check(reg.get_shell(rec2.id).died_at > 0, "died_at is stamped")

        old = reg_mod._shell_from_dict({"id": "x", "name": "x", "tmux_session": "vori-x",
                                        "cwd": "/", "status": "dead"})
        check(old.state == "lost", "a pre-state record that was dead loads as lost")

        section("T1.1 — the stream scan (the spike: tmux never flags an attached pane)")
        check(scan_bell(b"hi\x07")[0] is True, "a plain BEL rings")
        check(scan_bell(b"\x1b]0;title\x07")[0] is False, "an OSC terminator BEL does not")
        r1, st = scan_bell(b"\x1b]0;ti")
        r2, st = scan_bell(b"tle\x07x\x07", st)
        check(not r1 and r2, "an OSC split across reads still hides its terminator; a later BEL rings")
        check(scan_bell(b"\x1b]0;t\x1b\\\x07")[0] is True, "ST-terminated OSC, then a BEL, rings")

        section("T1.1 — a bell in an ATTACHED shell (tmux itself never flags this)")
        slug3, rec3 = make_shell(reg)
        settle(mgr)
        c = FakeClient()
        ok, why = mgr.attach(c, rec3.id, 80, 24)
        check(ok, "attached", str(why))
        check(wait_for(lambda: mgr.is_attached(c, rec3.id)), "attachment is up")
        type_line(slug3, "printf '\\007'")
        check(wait_for(lambda: (mgr.sync(), row_of(rt, rec3.id)["attention"])[1]),
              "the pump's BEL scan raises attention while attached")
        sess = next(x for x in tmux.list_sessions() if x.slug == slug3)
        check(sess.bell is False, "although tmux's own flag stays 0 — the scan is what saw it")
        mgr.detach(c, rec3.id)
        wait_for(lambda: not mgr.is_attached(c, rec3.id))
        c2 = FakeClient()
        mgr.attach(c2, rec3.id, 80, 24)
        check(wait_for(lambda: (mgr.sync(), not row_of(rt, rec3.id)["attention"])[1]),
              "a fresh attach (looking at it) clears it")
        mgr.detach(c2, rec3.id)

        # ---- T1.2 ----------------------------------------------------------
        section("T1.2 — shell.restart keeps the id, and the output")
        work = os.path.realpath(tempfile.mkdtemp(prefix="shellrestart-"))
        sub = os.path.join(work, "sub")
        os.makedirs(sub)
        rec = create(work)
        rslug = tmux.slug_of(rec.tmux_session)
        type_line(rslug, "echo BEFORE_RESTART_MARK")
        type_line(rslug, f"cd {sub}")
        wait_for(lambda: "BEFORE_RESTART_MARK" in tmux.capture(rslug))
        wait_for(lambda: (settle(mgr), os.path.realpath(row_of(rt, rec.id)["path"]))[1] == sub)
        check(stop(rec), "the shell stops")
        check(refused(lambda: run("shell.restart", id="nope")) == "not_found",
              "an id that resolves to nothing is refused, not matched by name")
        before = [(r.id, r.tmux_session) for r in reg.list_shells()]
        ret = run("shell.restart", id=rec.id)
        check(ret == {"id": rec.id}, "restart answers with the same id")
        settle(mgr)
        row = row_of(rt, rec.id)
        check(row["state"] == "running" and row["exit_code"] is None,
              "it is running again, exit code cleared", str(row["state"]))
        check([(r.id, r.tmux_session) for r in reg.list_shells()] == before,
              "same records, same tmux sessions — nothing was created or recorded anew")
        check("BEFORE_RESTART_MARK" in tmux.capture(rslug, history_only=False)
              or "BEFORE_RESTART_MARK" in tmux.capture(rslug, history_only=True),
              "the output from before the restart is kept")
        check(wait_for(lambda: (settle(mgr), os.path.realpath(row_of(rt, rec.id)["path"]))[1] == sub),
              "and it restarts in the folder it stopped in", str(row_of(rt, rec.id)["path"]))
        check(refused(lambda: run("shell.restart", id=rec.id)) == "invalid",
              "restarting a running shell is refused")

        section("T1.2 — a lost shell is reopened under the same record")
        type_line(rslug, "cd /usr")
        wait_for(lambda: (settle(mgr), os.path.realpath(row_of(rt, rec.id)["path"]))[1]
                 == os.path.realpath("/usr"))
        tmux.kill(rslug)
        settle(mgr)
        check(row_of(rt, rec.id)["state"] == "lost", "the session is gone: lost")
        before = [(r.id, r.tmux_session) for r in reg.list_shells()]
        run("shell.restart", id=rec.id)
        settle(mgr)
        row = row_of(rt, rec.id)
        check(row["id"] == rec.id and row["name"] == rec.name and row["state"] == "running",
              "reopened with the same id and name", str(row["state"]))
        check(wait_for(lambda: (settle(mgr), os.path.realpath(row_of(rt, rec.id)["path"]))[1]
                       == os.path.realpath("/usr")), "in the folder it was last in")
        check([(r.id, r.tmux_session) for r in reg.list_shells()] == before,
              "no record was added or replaced")

        # ---- T1.3 ----------------------------------------------------------
        section("T1.3 — shell.close_idle ends only what is not running something")
        rec = create("/tmp")
        cslug = tmux.slug_of(rec.tmux_session)
        wait_for(lambda: (settle(mgr), not row_of(rt, rec.id)["busy"])[1])
        type_line(cslug, "sleep 30")
        wait_for(lambda: (settle(mgr), row_of(rt, rec.id)["busy"])[1])
        check(not commands.act_is_consequential("shell.close_idle")
              and commands.act_is_consequential("shell.close"),
              "close_idle is free; the busy path still needs shell.close's confirm")
        err = {}
        try:
            run("shell.close_idle", id=rec.id)
        except HandlerError as e:
            err = {"code": e.code, "message": e.message}
        check(err.get("code") == "conflict" and err.get("message") == "busy: sleep",
              "with sleep running it refuses, naming the command", str(err))
        check(tmux.has_session(cslug) and reg.get_shell(rec.id) is not None,
              "and the shell and its record are untouched")
        check(refused(lambda: run("shell.close_idle", id="nope")) == "not_found",
              "an unknown id is refused")
        subprocess.run(tmux._argv("send-keys", "-t", tmux.session_name(cslug), "C-c"))
        wait_for(lambda: (settle(mgr), not row_of(rt, rec.id)["busy"])[1])
        check(run("shell.close_idle", id=rec.id) == {"id": rec.id}, "at the prompt it ends the shell")
        check(not tmux.has_session(cslug) and reg.get_shell(rec.id) is None
              and wait_for(lambda: (mgr.sync(), row_of(rt, rec.id) is None)[1]), "session, record and row are gone")
        rec = create("/tmp")
        check(stop(rec, "exit 1"), "a second shell stops")
        run("shell.close_idle", id=rec.id)
        check(reg.get_shell(rec.id) is None and not tmux.has_session(tmux.slug_of(rec.tmux_session)),
              "a stopped shell is ended without asking")

        # ---- T1.4 ----------------------------------------------------------
        section("T1.4 — a stopped shell nobody has shown for 10 minutes is ended (D5)")
        skew = [0.0]
        mgr._now = lambda: time.time() + skew[0]

        def gone(rec) -> bool:
            return (reg.get_shell(rec.id) is None
                    and not tmux.has_session(tmux.slug_of(rec.tmux_session)))

        idle = create("/tmp")
        busy = create("/tmp")
        wait_for(lambda: (settle(mgr), not row_of(rt, busy.id)["busy"])[1])
        type_line(tmux.slug_of(busy.tmux_session), "sleep 120")
        wait_for(lambda: (settle(mgr), row_of(rt, busy.id)["busy"])[1])
        unseen = create("/tmp")
        seen = create("/tmp")
        held = create("/tmp")
        lost = create("/tmp")
        for r in (unseen, seen, held):
            check(stop(r), "a shell stops")
        tmux.kill(tmux.slug_of(lost.tmux_session))
        settle(mgr)

        # `seen` was on screen: attach, then close the pane.
        cs = FakeClient()
        mgr.attach(cs, seen.id, 80, 24)
        wait_for(lambda: mgr.is_attached(cs, seen.id))
        mgr.detach(cs, seen.id)
        wait_for(lambda: not mgr.is_attached(cs, seen.id))
        mgr.sync()
        shown_at = reg.get_shell(seen.id).last_shown_at
        check(shown_at > time.time() - 30, "closing the pane stamps last_shown_at", str(shown_at))
        # `held` is still on screen.
        ch = FakeClient()
        mgr.attach(ch, held.id, 80, 24)
        wait_for(lambda: mgr.is_attached(ch, held.id))

        skew[0] = 599.0 - (time.time() - reg.get_shell(unseen.id).died_at)
        settle(mgr)
        check(not gone(unseen), "just inside the window: nothing is ended")
        # Midway between `unseen`'s deadline and `seen`'s (shown later).
        died, shown = reg.get_shell(unseen.id).died_at, reg.get_shell(seen.id).last_shown_at
        check(shown > died, "(seen was shown after unseen stopped)")
        skew[0] = (died + shown) / 2 + 600.0 - time.time()
        settle(mgr)
        check(gone(unseen), "10 minutes after it stopped, unseen: ended (session and record)")
        check(row_of(rt, unseen.id) is None, "and its row leaves the slice")
        check(not gone(seen), "a stopped shell SHOWN within the window is not ended")
        check(not gone(held), "nor one that is on screen right now")
        check(reg.get_shell(held.id).state == "stopped", "(it is stopped, and stays so)")
        check(not gone(idle) and not gone(busy),
              "a running shell is never ended — idle or busy")
        check(tmux.has_session(tmux.slug_of(busy.tmux_session)), "the busy one still runs")
        skew[0] += 100000.0
        settle(mgr)
        check(not gone(idle) and not gone(busy) and not gone(held),
              "even a day later: running and on-screen shells are untouched")
        check(reg.get_shell(lost.id) is not None and reg.get_shell(lost.id).state == "lost",
              "a lost shell is kept until reopened or dismissed, however long")
        check(gone(seen), "but once its own window has passed the formerly-shown one is ended")
        skew[0] = 0.0
        mgr.detach(ch, held.id)
        wait_for(lambda: not mgr.is_attached(ch, held.id))

        section("T1.4 — shell.dismiss_lost, ids resolved at the door")
        running = create("/tmp")
        lost2 = create("/tmp")
        tmux.kill(tmux.slug_of(lost2.tmux_session))
        settle(mgr)
        n_before = len(reg.list_shells())
        check(refused(lambda: run("shell.dismiss_lost", ids=[])) == "invalid",
              "no ids: refused")
        check(refused(lambda: run("shell.dismiss_lost", ids=[lost.id, "nope"])) == "not_found",
              "one unknown id refuses the whole call")
        check(refused(lambda: run("shell.dismiss_lost", ids=[lost.id, running.id])) == "invalid",
              "a running shell among them refuses the whole call")
        check(len(reg.list_shells()) == n_before and reg.get_shell(lost.id) is not None,
              "and nothing was dismissed by the refused calls")
        check(refused(lambda: run("shell.dismiss_lost", ids=[held.id])) == "invalid",
              "a stopped shell is not lost, so it cannot be dismissed")
        out = run("shell.dismiss_lost", ids=[lost.id, lost2.id])
        check(sorted(out["ids"]) == sorted([lost.id, lost2.id])
              and reg.get_shell(lost.id) is None and reg.get_shell(lost2.id) is None,
              "lost shells are dismissed")
        check(reg.get_shell(running.id) is not None
              and tmux.has_session(tmux.slug_of(running.tmux_session)),
              "and the running one is untouched")

        # ---- T1.6 ----------------------------------------------------------
        section("T1.6 — shell.group_rename / shell.group_remove")
        g1 = run("shell.group_create", name="work")["id"]
        g2 = run("shell.group_create", name="play")["id"]
        member = create("/tmp")
        other = create("/tmp")
        run("shell.group", id=member.id, group=g1)
        run("shell.group", id=other.id, group=g2)
        check(run("shell.group_rename", id=g1, name="  Office ") == {"id": g1, "name": "Office"},
              "rename answers with the id and the trimmed name")
        check(reg.get_group(g1).name == "Office" and reg.get_shell(member.id).group == g1,
              "the group is renamed and its member still points at it by id")
        check(refused(lambda: run("shell.group_rename", id="Office", name="x")) == "not_found",
              "a group's NAME is not an id: refused, not matched")
        check(refused(lambda: run("shell.group_rename", id="nope", name="x")) == "not_found",
              "an unknown id is refused")
        check(refused(lambda: run("shell.group_rename", id=g1, name="   ")) == "invalid",
              "an empty name is refused")
        check(refused(lambda: run("shell.group_rename", id=g1, name="PLAY")) == "conflict",
              "a name another group holds is refused, case aside")
        check(reg.get_group(g1).name == "Office", "and the refused rename changed nothing")

        check(refused(lambda: run("shell.group_remove", id="Office")) == "not_found",
              "removing by name is refused")
        check(refused(lambda: run("shell.group_remove", id="nope")) == "not_found",
              "removing an unknown id is refused")
        check(reg.get_group(g1) is not None and reg.get_group(g2) is not None
              and reg.get_shell(member.id).group == g1, "and nothing was removed by the refusals")
        run("shell.group_remove", id=g1)
        check(reg.get_group(g1) is None, "the group is gone")
        check(reg.get_shell(member.id) is not None and reg.get_shell(member.id).group == "",
              "its shell is ungrouped, not orphaned on a dead id")
        settle(mgr)
        check(tmux.has_session(tmux.slug_of(member.tmux_session))
              and row_of(rt, member.id)["state"] == "running",
              "and the shell is still running — removing a group never ends one")
        check(reg.get_group(g2) is not None and reg.get_shell(other.id).group == g2,
              "another group and its member are untouched")
    finally:
        try:
            mgr.shutdown()
        except Exception:
            pass
        for s in _SLUGS:
            try:
                tmux.kill(s)
            except Exception:
                pass
        release(SOCK)
        CFG.STATE_STORE = False
        runtime.reset()

    n = CHECKS[0]
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    for f in FAILS:
        print(f"    \033[31m✗\033[0m {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
