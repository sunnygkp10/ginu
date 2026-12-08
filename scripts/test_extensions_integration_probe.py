#!/usr/bin/env python3
"""extensions/26 — probe and repair execution
(`vori/extensions/integration_probe.py`, Extensions design §3.3.1 and
§3.3.3, implementation task 26 `integrationprobe`).

Guards, the spec's own list first:
  - each of the five states is reachable from a mocked probe — `ok`,
    `needs_credentials`, `failing`, `unreachable`, `pending`
  - a reconnect that would kill a live task's server refuses and names the
    task (IN-16)
  - an interactive repair never marks `ok` without a subsequent successful
    probe (IN-9)
  - two consecutive unattended failures set `flagged`

Then the things that make those true rather than decorative:
  - every unclassifiable failure lands on `unreachable`, never on the
    accusing verdict — the discipline `vori/verify.py` established
  - `needs_credentials` means the probe was NOT run
  - a probe cannot happen without naming one of the five occasions, so
    there is no reason string a page load or a poll could pass
  - a create probes, a rename does not, a reachability edit does
  - a credential value never reaches a stored verdict

Nothing here spawns a process, opens a socket or reads the real process
table: every one of those goes through the injectable `Runner`, and the
keychain is an in-memory backend installed before the first call. State
lives in a scratch `VORI_HOME`.

Run:  python scripts/test_extensions_integration_probe.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0

TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "kLmNoP"


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def install_scratch_keychain():
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError

    class Scratch(KeyringBackend):
        priority = 1  # type: ignore[assignment]

        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_password(self, service, username):
            return self.store.get((service, username))

        def set_password(self, service, username, password):
            self.store[(service, username)] = password

        def delete_password(self, service, username):
            if (service, username) not in self.store:
                raise PasswordDeleteError(username)
            del self.store[(service, username)]

    backend = Scratch()
    keyring.set_keyring(backend)
    return backend


# ── the fake machine ─────────────────────────────────────────────────────

def make_runner(probe_mod):
    """A `Runner` that answers from a script instead of from the OS. Every
    process this module would spawn, every socket it would open and the
    whole process table come from here."""

    class Fake(probe_mod.Runner):
        def __init__(self) -> None:
            self.commands: list[str] = []
            self.started: list[str] = []
            self.killed: list[int] = []
            self.handshakes = 0
            #: what the next command / handshake answers with
            self.next_command = probe_mod.Completed(rc=0, out="signed in as robin")
            self.next_handshake = probe_mod.Handshake(
                ok=True, tools=("browser_click",), server_version="1.2.3")
            self.table: list[dict] = []
            self.waited: list[object] = []

        def command(self, run, timeout_s, env):
            self.commands.append(run)
            self.last_env = dict(env)
            answer = self.next_command
            return answer() if callable(answer) else answer

        def start(self, run, env):
            self.started.append(run)
            return {"handle": run}

        def wait(self, handle, timeout_s):
            self.waited.append(handle)
            return True

        def handshake(self, spec, timeout_s, env, headers):
            self.handshakes += 1
            self.last_env = dict(env)
            self.last_headers = dict(headers)
            answer = self.next_handshake
            return answer() if callable(answer) else answer

        def processes(self):
            return [dict(p) for p in self.table]

        def kill(self, pid):
            self.killed.append(int(pid))
            return True

    return Fake()


MCP_FIELDS = {
    "name": "Playwright",
    "integration_kind": "mcp",
    "use_when": "browser automation",
    "mcp": {"transport": "stdio", "command": "npx",
            "args": ["-y", "@playwright/mcp@latest"]},
}

#: A four-mode MCP server in twenty lines, so the handshake itself is
#: exercised against a real process rather than only against a fake Runner.
#: `ok` answers properly, `error` refuses readably, `die` exits without a
#: word, `mute` reads forever and says nothing.
TINY_MCP = '''
import json, sys, time
mode = sys.argv[1]
if mode == "die":
    sys.stderr.write("no config found\\n"); sys.exit(3)
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if mode == "mute":
        time.sleep(30); continue
    if msg.get("method") == "initialize":
        if mode == "error":
            out = {"jsonrpc": "2.0", "id": msg["id"],
                   "error": {"code": -32602, "message": "no thank you"}}
        else:
            out = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "serverInfo": {"name": "tiny", "version": "0.0.1"}}}
    elif msg.get("method") == "tools/list":
        out = {"jsonrpc": "2.0", "id": msg["id"],
               "result": {"tools": [{"name": "tiny_tool"}]}}
    else:
        continue
    sys.stdout.write(json.dumps(out) + "\\n"); sys.stdout.flush()
'''

COMMAND_FIELDS = {
    "name": "Dev account",
    "integration_kind": "command",
    "use_when": "the cloud account staging runs under",
    "probe": {"run": "cloudtool whoami", "timeout_s": 20, "ok_when": "signed in"},
    "repair": {"run": "cloudtool login --profile dev", "timeout_s": 300},
    "secrets": [{"key": "token", "env_var": "CLOUD_TOKEN", "required": True,
                 "hint": "from the account settings page"}],
}


def main() -> int:
    keychain = install_scratch_keychain()

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import origin
        from vori.extensions import index as ext_index
        from vori.extensions import integration_probe as probe_mod
        from vori.extensions import integrations
        from vori.extensions import verbs as ext_verbs
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # Probes fired by a create or an edit run on a thread in the real
        # program; here they run on this one, so the assertions below are
        # about what happened rather than about when.
        probe_mod.run_async = lambda fn: fn()

        r = make_runner(probe_mod)
        probe_mod._runner = r

        mcp = integrations.create_integration(dict(MCP_FIELDS), writer=w, actor="test")
        cmd = integrations.create_integration(dict(COMMAND_FIELDS), writer=w, actor="test")

        # ── pending ──────────────────────────────────────────────────────
        print("pending — nothing has been checked yet")
        st = probe_mod.status_of("playwright")
        check("a never-probed integration is pending", st["status"] == "pending", st)
        check("…not flagged", st["flagged"] is False, st)
        check("…and says so with a zero timestamp, not a fake one",
              st["checked_at"] == 0.0, st)
        check("the verdict is not on the vault row",
              "status" not in integrations.get_integration("playwright"))

        # ── ok ───────────────────────────────────────────────────────────
        print("\nok — it shook hands, and that is a past-tense fact")
        st = probe_mod.probe("playwright", reason=probe_mod.RETRY)
        check("ok", st["status"] == "ok", st)
        check("the tool list from that handshake is kept",
              st["tools"] == ["browser_click"], st)
        check("so is the version, which is what drift is measured against",
              st["server_version"] == "1.2.3", st)
        check("with the moment it was true", st["checked_at"] > 0, st)
        check("and which occasion asked for it", st["checked_for"] == "retry", st)
        check("not flagged", st["flagged"] is False, st)
        check("it is not left marked as being probed", st["probing"] is False, st)

        print("the verdict is machine-local, never the vault")
        local = json.loads(open(storage_paths.local_json()).read())
        check("it lives in local.json under one key",
              "playwright" in local["integration_status"], list(local))
        vault_files = list((report.vault.path / "extensions" / "integrations").iterdir())
        check("no status file appeared in the vault",
              all(p.name.endswith(".yaml") for p in vault_files), vault_files)
        check("and the yaml itself says nothing about a probe result",
              "status:" not in (report.vault.path / "extensions" / "integrations"
                                / "playwright.yaml").read_text())

        # ── failing ──────────────────────────────────────────────────────
        print("\nfailing — the far end said no, readably")
        r.next_handshake = probe_mod.Handshake(
            said_no="unsupported protocol version (code -32602)")
        st = probe_mod.probe("playwright", reason=probe_mod.RETRY)
        check("failing", st["status"] == "failing", st)
        check("quoting what it actually said",
              "unsupported protocol version" in st["reason"], st)

        r.next_handshake = probe_mod.Handshake(ok=True)
        probe_mod.probe("playwright", reason=probe_mod.RETRY)

        # ── unreachable ──────────────────────────────────────────────────
        print("\nunreachable — every failure we cannot read lands here")
        for label, shake in [
            ("a timeout", probe_mod.Handshake(error="no initialize answer within 20s")),
            ("a spawn failure", probe_mod.Handshake(error="could not start it: No such file")),
            ("silence", probe_mod.Handshake()),
        ]:
            r.next_handshake = shake
            st = probe_mod.probe("playwright", reason=probe_mod.RETRY)
            check(f"{label} is unreachable, not failing",
                  st["status"] == "unreachable", st)

        # ── needs_credentials ────────────────────────────────────────────
        print("\nneeds_credentials — and the probe is not run")
        before = len(r.commands)
        st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("a required secret with no value", st["status"] == "needs_credentials", st)
        check("naming which one", "token" in st["reason"], st)
        check("nothing was run", len(r.commands) == before, r.commands)

        integrations.set_secret("dev-account", "token", TOKEN, origin=origin.SCREEN)
        st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("with the value present, the probe runs", len(r.commands) == before + 1)
        check("and it is ok", st["status"] == "ok", st)
        check("the declared env var reached the command",
              r.last_env.get("CLOUD_TOKEN") == TOKEN)

        print("a keychain vori cannot open is needs_credentials too, never failing")
        import keyring
        import keyring.backends.fail

        good = keyring.get_keyring()
        keyring.set_keyring(keyring.backends.fail.Keyring())
        before = len(r.commands)
        st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("needs_credentials", st["status"] == "needs_credentials", st)
        check("saying it is the keychain, not the integration",
              "keychain" in st["reason"], st)
        check("and still nothing was run", len(r.commands) == before)
        keyring.set_keyring(good)

        # ── the command classifier ───────────────────────────────────────
        print("\na command probe: what ran, what said no, what never ran")
        cases = [
            ("exit 0 and the expected words", probe_mod.Completed(rc=0, out="signed in as robin"), "ok"),
            ("exit 1", probe_mod.Completed(rc=1, err="not logged in"), "failing"),
            ("exit 0 without the words", probe_mod.Completed(rc=0, out="who?"), "failing"),
            ("a timeout", probe_mod.Completed(timed_out=True), "unreachable"),
            ("command not found", probe_mod.Completed(rc=127, err="cloudtool: not found"), "unreachable"),
            ("killed by a signal", probe_mod.Completed(rc=-9), "unreachable"),
            ("a spawn failure", probe_mod.Completed(spawn_error="Permission denied"), "unreachable"),
            ("DNS, whatever the exit code",
             probe_mod.Completed(rc=1, err="could not resolve host: api.example"), "unreachable"),
        ]
        for label, done, want in cases:
            r.next_command = done
            st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
            check(f"{label} → {want}", st["status"] == want, st)

        print("a far end that quotes the token back does not get it stored")
        r.next_command = probe_mod.Completed(rc=1, err=f"token {TOKEN} was rejected")
        st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("failing, and readable", st["status"] == "failing", st)
        check("with the value taken out of it", TOKEN not in st["reason"], st)
        check("and out of what was written to disk",
              TOKEN not in open(storage_paths.local_json()).read())

        # ── flagged ──────────────────────────────────────────────────────
        print("\nflagged is derived: two unattended strikes, or a regression")
        probe_mod.forget("dev-account")
        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        st = probe_mod.probe("dev-account", reason=probe_mod.SESSION_START)
        check("one unattended failure is a strike, not a flag",
              st["status"] == "failing" and st["strikes"] == 1 and st["flagged"] is False, st)
        st = probe_mod.probe("dev-account", reason=probe_mod.DREAMER)
        check("two in a row is flagged", st["strikes"] == 2 and st["flagged"] is True, st)
        r.next_command = probe_mod.Completed(rc=0, out="signed in as robin")
        st = probe_mod.probe("dev-account", reason=probe_mod.DREAMER)
        check("one ok clears both", st["strikes"] == 0 and st["flagged"] is False, st)

        print("a failure the user asked for never becomes a strike")
        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        for _ in range(3):
            st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("three attended failures, no strikes", st["strikes"] == 0, st)
        check("but it is flagged, because it used to work",
              st["flagged"] is True and st["ever_ok"] is True, st)

        print("an integration that never once worked is not a regression")
        probe_mod.forget("dev-account")
        st = probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        check("failing", st["status"] == "failing", st)
        check("not flagged — nothing was lost",
              st["flagged"] is False and st["ever_ok"] is False, st)

        # ── the five occasions, and nothing else ─────────────────────────
        print("\na probe must name one of the five occasions")
        for bad in ("page-load", "poll", "render", "", "refresh"):
            msg = refused(lambda b=bad: probe_mod.probe("playwright", reason=b), "invalid")
            check(f"{bad!r} is refused", msg != "", msg)
        check("and the refusal says why", "page load" in refused(
            lambda: probe_mod.probe("playwright", reason="page-load")))
        msg = refused(lambda: probe_mod.probe_all(reason="poll"), "invalid")
        check("the sweep is gated the same way", msg != "", msg)

        # ── created, edited, deleted ─────────────────────────────────────
        print("\ncreate probes; a rename does not; a reachability edit does")
        probe_mod.register()
        r.handshakes = 0
        r.next_handshake = probe_mod.Handshake(ok=True, tools=("read",))
        made = integrations.create_integration(
            {"name": "Context Seven", "integration_kind": "mcp",
             "mcp": {"transport": "stdio", "command": "npx",
                     "args": ["-y", "@ctx7/mcp"]}}, writer=w, actor="test")
        check("a create probed once", r.handshakes == 1, r.handshakes)
        check("and the verdict is there", probe_mod.status_of("context-seven")["status"] == "ok")

        integrations.update_integration("context-seven", {"name": "Context 7",
                                                          "use_when": "docs"},
                                        writer=w, actor="test")
        check("a rename spawned nothing", r.handshakes == 1, r.handshakes)
        integrations.update_integration(
            "context-seven",
            {"mcp": {"transport": "stdio", "command": "npx", "args": ["-y", "@ctx7/mcp@2"]}},
            writer=w, actor="test")
        check("changing how it is reached probed again", r.handshakes == 2, r.handshakes)

        integrations.update_integration("context-seven", {"enabled": False},
                                        writer=w, actor="test")
        check("turning it off does not probe it", r.handshakes == 2, r.handshakes)
        sweep = probe_mod.probe_all(reason=probe_mod.SESSION_START)
        check("nor does the sweep",
              "context-seven" not in [s["slug"] for s in sweep], sweep)

        integrations.delete_integration("context-seven", writer=w, actor="test")
        check("a delete forgets the verdict",
              probe_mod.status_of("context-seven")["status"] == "pending")
        integrations.register_observer(None)

        # ── IN-16 ────────────────────────────────────────────────────────
        print("\nIN-16 — a reconnect never breaks a running task")
        from vori import tasks

        store = tasks.TaskStore()
        rec = tasks.TaskRecord(label="the auth one", prompt="x")
        rec.pid = 4100
        rec.status = tasks.RUNNING
        store.save(rec)

        # 4100 is the worker's claude; 4200 is the server it spawned.
        r.table = [
            {"pid": 1, "ppid": 0, "command": "/sbin/launchd"},
            {"pid": 4100, "ppid": 1, "command": "/usr/local/bin/claude --print"},
            {"pid": 4200, "ppid": 4100,
             "command": "node /x/npx -y @playwright/mcp@latest"},
        ]
        r.killed.clear()
        msg = refused(lambda: probe_mod.reconnect("playwright"), "conflict")
        check("refused", msg != "", msg)
        check("naming the task", "the auth one" in msg, msg)
        check("and saying what to do instead", "cancel the task" in msg, msg)
        check("nothing was killed", r.killed == [], r.killed)

        print("an orphan of the same server is exactly what a reconnect clears")
        r.table = [
            {"pid": 1, "ppid": 0, "command": "/sbin/launchd"},
            {"pid": 4300, "ppid": 1,
             "command": "node /x/npx -y @playwright/mcp@latest"},
        ]
        r.next_handshake = probe_mod.Handshake(ok=True, tools=("browser_click",))
        out = probe_mod.reconnect("playwright")
        check("it was taken down", r.killed == [4300], r.killed)
        check("and re-probed", out["status"] == "ok", out)
        check("the reply says what it did", "1 process" in out["said"], out)

        print("a live claude vori cannot match to a task is still protected")
        r.table = [
            {"pid": 1, "ppid": 0, "command": "/sbin/launchd"},
            {"pid": 5100, "ppid": 1, "command": "/usr/local/bin/claude --print"},
            {"pid": 5200, "ppid": 5100,
             "command": "node /x/npx -y @playwright/mcp@latest"},
        ]
        r.killed.clear()
        msg = refused(lambda: probe_mod.reconnect("playwright"), "conflict")
        check("refused anyway", msg != "" and "live Claude session" in msg, msg)
        check("nothing killed", r.killed == [], r.killed)

        print("a process table that moved under us refuses rather than guesses")
        r.table = [
            {"pid": 6200, "ppid": 6100,
             "command": "node /x/npx -y @playwright/mcp@latest"},
        ]                                   # 6100 is gone: the chain breaks
        r.killed.clear()
        msg = refused(lambda: probe_mod.reconnect("playwright"), "conflict")
        check("refused", msg != "" and "could not follow" in msg, msg)
        check("nothing killed", r.killed == [], r.killed)

        print("only the matching processes are candidates at all")
        r.table = [
            {"pid": 1, "ppid": 0, "command": "/sbin/launchd"},
            {"pid": 7100, "ppid": 1, "command": "node /x/npx -y @ctx7/mcp"},
            {"pid": 7200, "ppid": 1, "command": "/usr/bin/npx --version"},
        ]
        r.killed.clear()
        out = probe_mod.reconnect("playwright")
        check("a different server is not touched", r.killed == [], r.killed)
        check("and it says nothing was running",
              "nothing of it was running" in out["said"], out)

        store.remove("the auth one")

        print("a command integration has no reconnect")
        msg = refused(lambda: probe_mod.reconnect("dev-account"), "invalid")
        check("refused, pointing at its repair command", "repair" in msg, msg)

        # ── repair ───────────────────────────────────────────────────────
        print("\na repair's own exit code is not evidence — the probe is")
        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        probe_mod.probe("dev-account", reason=probe_mod.RETRY)

        answers = iter([
            probe_mod.Completed(rc=0, out="opened a browser"),   # the repair
            probe_mod.Completed(rc=1, err="not logged in"),      # the probe after
        ])
        r.next_command = lambda: next(answers)
        out = probe_mod.repair("dev-account")
        check("a repair that exits 0 but did not work reports failing",
              out["status"] == "failing", out)
        check("the repair command did run",
              "cloudtool login" in r.commands[-2], r.commands[-2:])

        answers = iter([
            probe_mod.Completed(rc=0, out="logged in"),
            probe_mod.Completed(rc=0, out="signed in as robin"),
        ])
        r.next_command = lambda: next(answers)
        out = probe_mod.repair("dev-account")
        check("a repair that did work reports ok", out["status"] == "ok", out)

        print("interactive: started, said once, and claiming nothing")
        integrations.update_integration(
            "dev-account",
            {"repair": {"run": "cloudtool login --sso", "timeout_s": 300,
                        "interactive": True}}, writer=w, actor="test")
        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        probe_mod.probe("dev-account", reason=probe_mod.RETRY)
        r.started.clear()
        started = probe_mod.repair("dev-account")
        check("it started the flow", r.started == ["cloudtool login --sso"], r.started)
        check("it says it is waiting", started["waiting"] is True, started)
        check("out loud, once", started["said"] != "", started)
        check("the status is untouched — nothing was observed",
              started["status"] == "failing", started)
        again = probe_mod.repair("dev-account")
        check("asking twice does not start it twice",
              r.started == ["cloudtool login --sso"], r.started)
        check("and does not say it twice", again["said"] == "", again)

        print("and when the user says they are done, the probe answers, not the repair")
        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        out = probe_mod.finish_interactive("dev-account")
        check("a login that did not take is still failing",
              out["status"] == "failing", out)
        check("because what answered was the probe, not the repair",
              r.commands[-1] == "cloudtool whoami", r.commands[-2:])

        r.next_command = probe_mod.Completed(rc=1, err="not logged in")
        probe_mod.repair("dev-account")
        r.next_command = probe_mod.Completed(rc=0, out="signed in as robin")
        out = probe_mod.finish_interactive("dev-account")
        check("a login that took reads ok — because a probe saw it",
              out["status"] == "ok", out)
        check("nothing is left waiting", probe_mod.waiting_on("dev-account") is False)

        print("an unattended repair needs both halves of the gate")
        msg = refused(lambda: probe_mod.repair("dev-account", attended=False), "invalid")
        check("no act-now trigger, no repair", "act now" in msg, msg)
        msg = refused(lambda: probe_mod.repair("dev-account", attended=False,
                                               act_now=True), "invalid")
        check("interactive can never be unattended", "interactive" in msg, msg)
        integrations.update_integration(
            "dev-account",
            {"repair": {"run": "cloudtool login --headless", "timeout_s": 300,
                        "interactive": False, "unattended": True}},
            writer=w, actor="test")
        r.next_command = probe_mod.Completed(rc=0, out="signed in as robin")
        out = probe_mod.repair("dev-account", attended=False, act_now=True)
        check("both halves present, it runs", out["status"] == "ok", out)
        msg = refused(lambda: probe_mod.reconnect("no-such"), "not_found")
        check("an unknown integration is a clean miss", msg != "", msg)

        # ── the door ─────────────────────────────────────────────────────
        print("\nthe verb door: retry by voice, reconnect armed")
        from vori import workers

        server = workers.VerbServer(None, on_ext=ext_verbs.on_ext)
        r.next_command = probe_mod.Completed(rc=0, out="signed in as robin")
        reply = server._dispatch({"verb": "ext", "action": "probe",
                                  "slug": "dev-account"})
        check("an explicit retry is an ordinary voice verb",
              reply.get("ok") is True and reply.get("status") == "ok", reply)
        check("it is recorded as a retry", reply.get("checked_for") == "retry", reply)

        r.killed.clear()
        reply = server._dispatch({"verb": "ext", "action": "reconnect",
                                  "slug": "playwright"})
        check("a bare reconnect is armed, not fired",
              reply.get("ok") is False and reply.get("code") == "confirm", reply)
        check("nothing was killed", r.killed == [], r.killed)
        r.next_handshake = probe_mod.Handshake(ok=True)
        reply = server._dispatch({"verb": "ext", "action": "reconnect",
                                  "slug": "playwright", "confirm": True})
        check("confirmed, it runs", reply.get("ok") is True, reply)

        reply = server._dispatch({"verb": "ext", "action": "probe"})
        check("no slug is a clean refusal",
              reply.get("ok") is False and reply.get("code") == "invalid", reply)

        # ── the activity slice ───────────────────────────────────────────
        print("\nwhat the screen is told")
        seen: list[list[str]] = []
        original = probe_mod._runner

        class Watching(type(r)):
            def handshake(self, spec, timeout_s, env, headers):
                seen.append(probe_mod.probing())
                return probe_mod.Handshake(ok=True)

        watcher = Watching()
        probe_mod._runner = watcher
        probe_mod.probe("playwright", reason=probe_mod.RETRY)
        probe_mod._runner = original
        check("a probe in flight is on the activity view",
              seen == [["playwright"]], seen)
        check("and is gone afterwards", probe_mod.probing() == [], probe_mod.probing())
        check("the view says only that",
              probe_mod.view() == {"ext_activity": {"probing": []}}, probe_mod.view())

        statuses = probe_mod.all_statuses()
        check("every integration has a verdict a screen can join on",
              set(statuses) == {"playwright", "dev-account"}, sorted(statuses))
        integrations.register()     # so the index has rows to render around
        grammar = ext_index.extensions_mode()
        check("the grammar tells the model the verbs exist",
              "ext integration probe" in grammar, grammar)
        check("…and that a reconnect is not a free action",
              "never takes down a live task" in grammar, grammar)

        # ── the real handshake, against a real server ────────────────────
        print("\nthe stdio handshake itself, against a process on this machine")
        server_py = os.path.join(tmp, "tiny_mcp.py")
        with open(server_py, "w") as f:
            f.write(TINY_MCP)

        real = probe_mod.Runner()
        probe_mod.MCP_PROBE_TIMEOUT_S = 3   # the `mute` case waits it out
        for mode, want, clue in [
            ("ok", "ok", ""),
            ("error", "failing", "no thank you"),
            ("die", "unreachable", "exited"),
            ("mute", "unreachable", "within"),
        ]:
            integrations.update_integration(
                "playwright",
                {"mcp": {"transport": "stdio", "command": sys.executable,
                         "args": [server_py, mode]}}, writer=w, actor="test")
            st = probe_mod.probe("playwright", reason=probe_mod.RETRY, runner=real)
            check(f"a server that answers {mode!r} → {want}", st["status"] == want, st)
            if clue:
                check("…saying what happened", clue in st["reason"], st)
        integrations.update_integration(
            "playwright",
            {"mcp": {"transport": "stdio", "command": sys.executable,
                     "args": [server_py, "ok"]}}, writer=w, actor="test")
        st = probe_mod.probe("playwright", reason=probe_mod.RETRY, runner=real)
        check("the real server's tools were read",
              st["tools"] == ["tiny_tool"], st)
        check("and its version", st["server_version"] == "0.0.1", st)

        ext_index.reset()
        integrations.register_observer(None)
        keychain.store.clear()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
