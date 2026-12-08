#!/usr/bin/env python3
"""Session commands off the terminal — the registry, the tiers, both doors.

  - every command the program registers has an explicit tier, and an
    unlisted name is CONSEQUENTIAL rather than quietly free
  - `commands.listing` renders name/description/args/tier from the ONE
    registry the terminal's `/` menu and /help already read
  - `commands.run` dispatches through aliases, captures what the handler
    printed, and survives a handler that raises
  - the permission classifier reads the tier, not the shape of the shell
    line: `taskctl command help` is FREE, `taskctl command swap` ASKS, and
    a consequential session command can never become a standing grant
  - the verb socket carries `command`/`commands` end to end

Run:  python scripts/test_commands.py
"""
from __future__ import annotations

import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def fake_ui():
    """An Interface with only the parts the registry touches.

    Built by hand rather than constructed: a real Interface wants a
    terminal, and every field below is one `commands.py` actually reads —
    so a field this forgets is a field the real path would have needed.
    """
    from vori import ui as ui_mod

    from vori.state.schema import ConversationSlice, MachineChannelSlice

    obj = ui_mod.Interface.__new__(ui_mod.Interface)
    obj.commands, obj._aliases = {}, {}
    obj.lines, obj.emitted = [], 0
    obj.tap, obj.on_conversation, obj.on_machine = [], None, None
    obj.level, obj._suspended = ui_mod.NORMAL, True   # suspended: never prints
    obj._active_stage, obj._just_ruled = None, False
    obj._stage_lock = threading.Lock()
    obj._missed = []
    obj.session_id = ""
    obj.conversation, obj.machine = ConversationSlice(), MachineChannelSlice()
    obj._register_builtins()
    return obj


def main() -> int:
    from vori import commands, permissions

    print("the tier table")
    from vori.session import VoiceSession

    # Every name the program registers, read off the two registration
    # sites rather than a list kept here — a command added to either one
    # and not classified fails THIS test, which is the only thing that
    # makes "unlisted means consequential" a decision instead of an
    # oversight.
    ui_obj = fake_ui()
    registered = set(ui_obj.commands)
    src = pathlib.Path(__file__).resolve().parent.parent / "vori" / "session.py"
    import re
    registered |= set(re.findall(r'self\.ui\.register\(\s*\n?\s*"([a-z]+)"',
                                 src.read_text()))
    check("the session and the interface between them register commands",
          len(registered) >= 20, f"{len(registered)}")
    unclassified = sorted(registered - set(commands.TIERS))
    check("every registered command is classified explicitly",
          not unclassified, f"missing: {unclassified}")
    check("an unlisted command is consequential, not free",
          commands.tier_of("some-command-invented-tomorrow")
          == commands.CONSEQUENTIAL)
    check("/swap is consequential", commands.tier_of("swap") == commands.CONSEQUENTIAL)
    check("/help is harmless", commands.tier_of("help") == commands.HARMLESS)
    check("VoiceSession is importable (the registration site the table tracks)",
          hasattr(VoiceSession, "_register_commands"))

    print("\nthe listing")
    ui_obj.register("swap", lambda arg: ui_obj.event("command", f"   swap: {arg or 'status'}"),
                    what="rebuild the conversation from a written handover",
                    group="settings")
    rows = commands.listing(ui_obj)
    by_name = {r["name"]: r for r in rows}
    check("each listed command carries how long to wait for it",
          all(isinstance(r.get("timeout_s"), float) for r in rows)
          and by_name["help"]["timeout_s"] == commands.DEFAULT_TIMEOUT_S)
    check("the listing carries every registered command",
          set(by_name) == set(ui_obj.commands))
    check("descriptions come from the registry, not a second copy",
          by_name["help"]["what"] == "every command and key")
    check("the argument shape travels with it",
          by_name["verbose"]["args"] == "[level]")
    check("aliases travel with it", by_name["quit"]["aliases"] == ["exit"])
    check("the tier is on the record", by_name["swap"]["tier"] == "consequential")
    check("registration order is preserved (the order /help prints)",
          [r["name"] for r in rows][:2] == ["voice", "text"])

    print("\nrunning one")
    out = commands.run(ui_obj, "swap", "now")
    check("a command runs and reports ok", out["ok"] is True)
    check("its output comes back to a caller with no screen",
          out["output"] == ["   swap: now"], repr(out.get("output")))
    check("the tier rides the result", out["tier"] == "consequential")
    check("a leading slash is tolerated", commands.run(ui_obj, "/swap")["ok"])
    check("aliases dispatch", commands.resolve(ui_obj, "exit") == "quit")
    bad = commands.run(ui_obj, "nope")
    check("an unknown name is an honest error, never a silent no-op",
          bad["ok"] is False and "no such command" in bad["error"])

    def boom(_arg):
        ui_obj.event("command", "   halfway")
        raise RuntimeError("handler blew up")
    ui_obj.register("boom", boom, what="explodes")
    out = commands.run(ui_obj, "boom")
    check("a raising handler is reported, not swallowed",
          out["ok"] is False and "handler blew up" in out["error"])
    check("and whatever it managed to print still comes back",
          out["output"] == ["   halfway"])

    # The window is a counter, not an index: `lines` is trimmed at 2000,
    # and an index into it would silently slide on a long session.
    ui_obj.lines[:] = [("command", "x")] * 2000
    out = commands.run(ui_obj, "swap", "after a trim")
    check("output capture survives the line trim",
          out["output"] == ["   swap: after a trim"], repr(out.get("output")))

    print("\nthe permission classifier")
    def tier(line):
        return permissions.classify("Bash", {"command": line}, "/tmp")

    d = tier("python -m vori.taskctl command help")
    check("a harmless command runs free", d.tier == permissions.FREE)
    d = tier("python -m vori.taskctl commands")
    check("the listing itself is free", d.tier == permissions.FREE)
    d = tier("python -m vori.taskctl command swap")
    check("a consequential command parks at the gate", d.tier == permissions.ASK)
    check("and says which command, in words the user can answer",
          d.obj == "run the session command /swap")
    check("its class is not grantable — no standing yes for /swap",
          d.action_class not in permissions.GRANTABLE)
    check("nor a per-tool grant", not permissions.can_always_allow(d))
    d = tier("python -m vori.taskctl command not-a-real-command")
    check("an unclassified name asks rather than running", d.tier == permissions.ASK)
    d = tier("python -m vori.taskctl command help && git push origin main")
    check("the strongest segment still wins in a compound line",
          d.tier == permissions.ASK and d.action_class == "push")
    d = tier("python -m vori.taskctl list")
    check("other taskctl verbs are untouched by this rule",
          d.action_class == "shell")
    check("a bare `taskctl` on PATH is read the same way",
          tier("taskctl command swap").tier == permissions.ASK)

    print("\nthe browser's door")
    from vori.state import runtime as state_runtime
    from vori.state.relay import Relay
    from vori.state.server import StateServer
    from vori.config import CFG

    CFG.STATE_STORE = True
    state_runtime.reset()
    rt = state_runtime.get()
    srv = StateServer(rt, Relay(rt), port=0)
    sess = VoiceSession.__new__(VoiceSession)
    sess.ui = ui_obj
    sess._registry = None
    VoiceSession._state_wire_commands(sess, srv)
    check("the registry is built even with no vault — a session whose "
          "memory failed still wants /permission", sess._registry is not None)
    served = sess._registry.run_query("session.commands", {})
    check("session.commands answers over the query registry",
          any(c["name"] == "swap" for c in served["commands"]))
    check("…with the tier the assistant is held to",
          {c["name"]: c["tier"] for c in served["commands"]}["help"] == "harmless")

    # the verb hook the assistant's socket lands on
    check("`commands` over the verb hook lists them",
          any(c["name"] == "swap" for c in
              VoiceSession._command_verb(sess, {"action": "list"})["commands"]))
    ran = VoiceSession._command_verb(
        sess, {"action": "run", "name": "swap", "arg": "via the verb"})
    check("`command` over the verb hook runs one",
          ran["ok"] and ran["output"] == ["   swap: via the verb"], repr(ran))
    check("with no name it asks which, rather than guessing",
          VoiceSession._command_verb(sess, {"action": "run"})["ok"] is False)
    srv.stop()

    print("\nthe verb socket")
    import json
    import socket
    import tempfile
    from vori import taskctl
    from vori import workers

    ran = []

    class _Pool:
        pass

    with tempfile.TemporaryDirectory() as tmp:
        sock_path = str(pathlib.Path(tmp) / "session.sock")
        old = workers.SOCKET_PATH
        workers.SOCKET_PATH = sock_path
        try:
            srv = workers.VerbServer(_Pool())
            srv.on_command = lambda req: (
                ran.append(req),
                {"ok": True, "commands": commands.listing(ui_obj)}
                if req.get("action") == "list"
                else commands.run(ui_obj, req.get("name", ""), req.get("arg", "")))[-1]
            srv.start()
            reply = taskctl.request({"verb": "commands"}, path=sock_path)
            check("`taskctl commands` returns the listing over the socket",
                  reply["ok"] and any(c["name"] == "swap" for c in reply["commands"]))
            reply = taskctl.request(
                {"verb": "command", "name": "swap", "arg": "over the wire"},
                path=sock_path)
            check("`taskctl command` runs one and returns its output",
                  reply["ok"] and reply["output"] == ["   swap: over the wire"],
                  json.dumps(reply))
            check("the action is set by the verb, never by the caller",
                  ran[0]["action"] == "list" and ran[1]["action"] == "run")

            srv.on_command = None
            reply = taskctl.request({"verb": "command", "name": "swap"},
                                    path=sock_path)
            check("with no registry it says so instead of pretending",
                  reply["ok"] is False and "registry" in reply["error"])
            srv.stop()
        finally:
            workers.SOCKET_PATH = old

    print("\nper-verb budgets")
    # One blanket 15s for every verb reported a TimeoutError on a
    # `/remeasure` that SUCCEEDED, 75s after the client gave up.
    check("a verb that declares nothing keeps the default budget",
          commands.timeout_of("help") == commands.DEFAULT_TIMEOUT_S)
    check("/remeasure declares one big enough for the hardware it drives",
          commands.timeout_of("/remeasure") > commands.DEFAULT_TIMEOUT_S,
          repr(commands.timeout_of("remeasure")))
    check("an unknown command still gets an answer, not a KeyError",
          commands.timeout_of("not-a-real-command") == commands.DEFAULT_TIMEOUT_S)
    check("request() takes the budget from the verb on the wire",
          taskctl.budget({"verb": "command", "name": "remeasure"})
          == commands.timeout_of("remeasure")
          and taskctl.budget({"verb": "list"}) == commands.DEFAULT_TIMEOUT_S)

    # And the budget is what the socket is actually given. A verb that
    # declares 0.3s against a handler that takes a second: the client must
    # give up at ITS number, not at the default.
    import contextlib
    import io
    import time as _time

    commands.TIMEOUTS["sleeper"] = 0.3
    try:
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = str(pathlib.Path(tmp) / "slow.sock")
            old = workers.SOCKET_PATH
            workers.SOCKET_PATH = sock_path
            try:
                srv = workers.VerbServer(_Pool())
                srv.on_command = lambda req: (_time.sleep(1.0), {"ok": True})[-1]
                srv.start()
                started = _time.monotonic()
                timed_out = False
                try:
                    taskctl.request({"verb": "command", "name": "sleeper"},
                                    path=sock_path)
                except (socket.timeout, TimeoutError):
                    timed_out = True
                waited = _time.monotonic() - started
                check("the socket is given the verb's own budget",
                      timed_out and 0.2 < waited < 0.9, f"waited {waited:.2f}s")
                srv.stop()
            finally:
                workers.SOCKET_PATH = old
    finally:
        commands.TIMEOUTS.pop("sleeper", None)

    # ...and a caller that does time out is told the work is still running,
    # rather than being handed a traceback to read as a failure.
    real_request = taskctl.request

    def _times_out(payload, **kw):
        raise TimeoutError("timed out")

    taskctl.request = _times_out
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = taskctl.main(["command", "remeasure"])
    finally:
        taskctl.request = real_request
    said = json.loads(out.getvalue() or "{}")
    check("a timeout says the session is still working on it",
          rc == 1 and said.get("ok") is False and said.get("still_running")
          and "does not cancel it" in said.get("error", ""),
          out.getvalue())

    # the argv half: what `command` puts on the wire
    sent = []
    real_request = taskctl.request
    taskctl.request = lambda payload, **kw: (sent.append(payload), {"ok": True})[-1]
    try:
        taskctl.main(["command", "/remote", "open", "two", "hours"])
    finally:
        taskctl.request = real_request
    check("the argument is joined back into one string, as a slash command takes",
          sent and sent[0] == {"verb": "command", "name": "remote",
                               "arg": "open two hours"}, repr(sent))

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
