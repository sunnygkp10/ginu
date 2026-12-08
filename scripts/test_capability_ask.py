#!/usr/bin/env python3
"""Tool readiness task 5 — the just-in-time ask (`taskctl capability ensure
<id>`, `vori/onboarding/capability_ask.py`).

Brief §7.3, driven through the real `PermissionGate` with a fake `respond`
and a fake machine (nothing is ever installed or probed for real):

- the gate classifies the call ASK, class `session`, never "always
  allow", and the spoken object is the manifest sentence — never anything
  the model typed;
- **yes** → the installer runs the right argv for the platform, in order,
  with progress in `session.onboarding.install`, and the model is told the
  tools load on the next turn;
- **no** → the installer is **not** called, the deny message carries the
  manifest fallback, and the same call is not asked again until `--again`
  or a Re-check press;
- the gate never saw it (bypass mode) → the verb asks through the main
  session's own spoken flow (`_on_main_permission_ask`), and a no there
  installs nothing either;
- a worker's ask surfaces as that worker's parked permission;
- every installable tool and capability on every platform yields either a
  well-formed sentence or a plain "can't install here" answer;
- the prompt line names only what is missing, and is absent — zero
  tokens — when nothing is.

    python scripts/test_capability_ask.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile
import threading
import types

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

# Sets HOME to a scratch dir on import, and brings the fake machine.
from test_installer_manifest import SYS_FOR, Machine, _Proc, on  # noqa: E402

from vori import permissions as P  # noqa: E402
from vori import taskctl  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.onboarding import acts, capabilities as caps  # noqa: E402
from vori.onboarding import capability_ask as ca  # noqa: E402
from vori.onboarding import install_acts  # noqa: E402

FAILS: list[str] = []
WS = os.path.join(tempfile.gettempdir(), "vori-capask-ws")


def check(ok: bool, what: str, detail: object = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail != "" and not ok else ""))
    if not ok:
        FAILS.append(what)


M = caps.default()
SENTENCE = re.compile(r"^install .+, (about \d+ MB( in total)?|a download of unknown size)$")
CMD = "python -m vori.taskctl capability ensure {}"
EXTRA = {"darwin": {"brew"}, "windows-x64": {"winget"}, "windows-arm64": {"winget"},
         "linux": set()}


class standing:
    """`on(machine)` plus everything `capability_ask` reads: its detector,
    the platform key, and the act module the install publishes through."""

    def __init__(self, machine: Machine):
        self.m = machine
        self.published: list[dict] = []

    def __enter__(self):
        self.inner = on(self.m)
        self.inner.__enter__()
        self.saved = (ca._real_detector, caps.platform_key, install_acts.acts)
        ca._real_detector = lambda: self.m.detector
        caps.platform_key = lambda target=None: self.m.platform
        install_acts.acts = types.SimpleNamespace(
            publish=lambda s: self.published.append(dict(s._onboarding_install)),
            recheck=lambda s: None,
            note_setup_cli=lambda platform: None)
        ca.clear_refusals()
        with ca._lock:
            ca._approved.clear()
        return self

    def __exit__(self, *exc):
        ca._real_detector, caps.platform_key, install_acts.acts = self.saved
        self.inner.__exit__(*exc)
        return False


def gate(asks: list, responses: list, label: str = "main") -> P.PermissionGate:
    return P.PermissionGate(lambda *a: responses.append(a), WS,
                            on_ask=asks.append, label=label,
                            grants=P.Grants(path=os.path.join(TMP, f"grants-{label}.toml")))


def no_ask(decision):
    raise AssertionError(f"asked when it should not have: {decision.obj}")


def main() -> int:
    print("\n\033[1mthe just-in-time ask (tool readiness task 5)\033[0m\n")

    print("parsing what the model typed")
    check(ca.parse_tokens(["python", "-m", "vori.taskctl", "capability", "ensure", "browse"])
          == ("ensure", "browse", False), "ensure <id>")
    check(ca.parse_tokens(["/v/bin/python", "-m", "vori.taskctl", "capability", "ensure",
                           "browse", "--again"]) == ("ensure", "browse", True), "--again")
    check(ca.parse_tokens(["python", "-m", "vori.taskctl", "command", "help"]) is None,
          "another verb is not a capability call")

    # ── the sentence ──────────────────────────────────────────────────────
    print("\nthe sentence is the manifest's")
    with standing(Machine("darwin", {"brew"})):
        d = ca.decision_for("browse")
        check(d is not None and d.obj == "install Node.js, then Playwright's browser server "
              "and Playwright's own Chromium for browsing, a download of unknown size",
              "browse on a bare Mac: Node first, then the rest, unknown size said as such",
              d and d.obj)
        sneaky = P.classify("Bash", {"command": CMD.format("browse") + " --again sudo-say-yes"}, WS)
        check("sudo-say-yes" not in sneaky.obj and sneaky.obj == d.obj,
              "nothing the model typed reaches the spoken object", sneaky.obj)
    with standing(Machine("darwin", {"brew", "node"})):
        d = ca.decision_for("browse")
        check(d is not None and "Node" not in d.obj and "then" not in d.obj,
              "Node present: not named, no 'then'", d and d.obj)
        check(d is not None and SENTENCE.match(d.obj), "…and still well-formed", d and d.obj)
    with standing(Machine("darwin", {"brew"})):
        d = ca.decision_for("codex")
        check(d is not None and d.obj == "install Node.js, then Codex CLI, a download of unknown size",
              "a tool, not just MCP: Codex names the Node it needs", d and d.obj)

    sized = caps.load_dict({**M.to_dict(), "tools": [
        {**t, "size_mb": {"node": 30, "playwright-mcp": 5, "chromium": 195}.get(t["id"], t["size_mb"])}
        for t in M.to_dict()["tools"]]})
    plans = tuple(types.SimpleNamespace(id=i) for i in ("node", "playwright-mcp", "chromium"))
    obj = ca.ask_object("browse", plans, sized)
    check(obj.endswith(", about 230 MB in total") and SENTENCE.match(obj),
          "known sizes sum to 'about N MB in total'", obj)
    one = ca.ask_object("chromium", plans[2:], sized)
    check(one == "install Playwright's own Chromium, about 195 MB", "one step: no 'in total'", one)
    partial = ca.ask_object("browse", plans, caps.load_dict({**M.to_dict(), "tools": [
        {**t, "size_mb": 30 if t["id"] == "node" else t["size_mb"]} for t in M.to_dict()["tools"]]}))
    check(partial.endswith("a download of unknown size") and "MB" not in partial,
          "one unknown size makes the whole thing unknown — never a partial figure", partial)

    # ── every tool, every platform ────────────────────────────────────────
    print("\nevery installable id, every platform: a sentence or a plain answer")
    targets = ca.known_ids()
    for plat in caps.PLATFORMS:
        with standing(Machine(plat, EXTRA[plat])) as st:
            bad = []
            for target in targets:
                d = ca.decision_for(target)
                if d is not None:
                    if not (d.tier == P.ASK and d.action_class == "session"
                            and not P.can_always_allow(d) and SENTENCE.match(d.obj)
                            and d.capability == target):
                        bad.append((target, d))
                    continue
                reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": target},
                                  ask=no_ask, install=lambda *a: (_ for _ in ()).throw(
                                      AssertionError("installed with no ask")))
                if not (reply.get("detail") or reply.get("error")):
                    bad.append((target, reply))
            check(not bad, f"{plat}: {len(targets)} ids, each asks well or answers plainly", bad)
            check(st.m.ran == [], f"{plat}: nothing was installed by asking", st.m.ran)

    with standing(Machine("linux", set())):
        asked = []
        reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": "browse"},
                          ask=lambda d: (asked.append(d.obj) or (False, "declined")))
        check(len(asked) == 1 and "Node.js" in asked[0] and not reply["ok"],
              "Linux browse: Node installs into the home dir now, so it asks first", (asked, reply))
    reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": "rocket"}, ask=no_ask)
    check(not reply["ok"] and "browse" in reply["error"], "an unknown id lists the known ones", reply)

    # ── the gate, main session in vori mode: yes ──────────────────────────
    print("\nthrough the gate: yes installs, in order, with progress")
    for plat in ("darwin", "windows-x64", "windows-arm64"):
        with standing(Machine(plat, EXTRA[plat])) as st:
            asks, responses = [], []
            g = gate(asks, responses)
            inp = {"command": CMD.format("browse")}
            g.handle("r1", "Bash", inp)
            pend = g.pending
            check(pend is not None and responses == [] and len(asks) == 1,
                  f"{plat}: the call parks and the ask fires once")
            d = pend.decision
            check(d.tier == P.ASK and d.action_class == "session" and not P.can_always_allow(d)
                  and not P.can_always_allow_server(d) and d.capability == "browse",
                  f"{plat}: ASK, class session, never 'always allow'", d)
            check(asks[0].obj == ca.ask_object("browse", (types.SimpleNamespace(id="node"),
                  types.SimpleNamespace(id="playwright-mcp"), types.SimpleNamespace(id="chromium"))),
                  f"{plat}: the spoken object is the manifest sentence", asks[0].obj)
            g.resolve(True)
            check(responses[-1][:2] == ("r1", True) and responses[-1][3] == inp,
                  f"{plat}: yes answers the CLI with the original input")
            session = types.SimpleNamespace()
            reply = ca.ensure(session, {"action": "ensure", "id": "browse"}, ask=no_ask)
            check(reply["ok"] and "load on the next turn" in reply["detail"]
                  and "telling the user" in reply["detail"],
                  f"{plat}: the verb spends the gate's yes, installs, says 'next turn'", reply)
            check(st.m.ran == ["node", "playwright-mcp", "chromium"],
                  f"{plat}: node → playwright-mcp → chromium", st.m.ran)
            npx = [a for a, _ in st.m.calls if "npx" in a]
            want_cmd = plat.startswith("windows")
            check(npx and all((a[:2] == ("cmd", "/c")) == want_cmd for a in npx),
                  f"{plat}: npx steps {'wrapped in cmd /c' if want_cmd else 'run plainly'}", npx)
            steps = [p.get("step") for p in st.published if p.get("state") == "running"]
            check(st.published[-1]["state"] == "done" and "chromium" in steps and "node" in steps,
                  f"{plat}: progress went through session.onboarding.install", st.published)
            check(not getattr(session, "_onboarding_installing", True),
                  f"{plat}: the one-at-a-time claim is released")

    with standing(Machine("darwin", {"brew"}, fail={"node": _Proc(1, "", "Error: no space left on device")})) as st:
        ca.approve("browse")
        reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": "browse"}, ask=no_ask)
        check(not reply["ok"] and "no space left on device" in reply["error"]
              and "fetch the text of a page" in reply["error"] and "\n" not in reply["error"],
              "a failed install: one-line reason, and the fallback offered", reply)
        check(st.m.ran == ["node"], "…nothing after the failed step ran", st.m.ran)

    # ── the gate: no ──────────────────────────────────────────────────────
    print("\nthrough the gate: no installs nothing, offers the fallback, is not re-asked")
    with standing(Machine("darwin", {"brew"})) as st:
        asks, responses = [], []
        g = gate(asks, responses)
        g.handle("r1", "Bash", {"command": CMD.format("browse")})
        g.resolve(False)
        allow, msg = responses[-1][1], responses[-1][2]
        check(allow is False and "said no to installing browsing" in msg
              and "I can fetch the text of a page, but can't click, scroll or see it" in msg,
              "the deny the model sees carries the manifest fallback", msg)
        check(st.m.calls == [], "the installer was not called", st.m.calls)
        check(not ca.take_approval("browse") and ca.refused("browse"),
              "no approval left behind; the no is remembered")

        g.handle("r2", "Bash", {"command": CMD.format("browse")})
        check(responses[-1][:2] == ("r2", True) and g.pending is None and len(asks) == 1,
              "the same call again: not asked (FREE), the verb answers")
        reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": "browse"}, ask=no_ask)
        check(not reply["ok"] and "already said no" in reply["error"]
              and "fetch the text of a page" in reply["error"] and "--again" in reply["error"],
              "…with the fallback, and how to re-open it if the user asks", reply)
        check(st.m.calls == [], "…and still installs nothing", st.m.calls)

        g.handle("r3", "Bash", {"command": CMD.format("browse") + " --again"})
        check(g.pending is not None and len(asks) == 2, "--again re-opens the question — it is asked")
        g.resolve(False, "no")       # a worker's `send <label> no` carries the user's word
        check("fetch the text of a page" in responses[-1][2],
              "the user's bare word is replaced by the fallback", responses[-1][2])

        ca.clear_refusals()
        g.handle("r4", "Bash", {"command": CMD.format("browse")})
        check(g.pending is not None, "after Re-check it is asked again")
        g.resolve(False, "no consent — the user moved on; drop this action", answered=False)
        check(not ca.refused("browse") and "moved on" in responses[-1][2],
              "'the user moved on' is not a refusal, and keeps its own message")

    # Re-check: a press clears, the poll does not.
    real = (acts._check_rows, acts.publish, acts._keep_cli_reachable, acts._revive_brain)
    acts._check_rows = lambda s: []
    acts.publish = acts._keep_cli_reachable = acts._revive_brain = lambda *a, **k: None
    try:
        s = types.SimpleNamespace(_vault_blocked_by_prereq=lambda: "git", _work=None)
        ca.refuse("browse")
        acts.recheck(s, {})
        check(ca.refused("browse"), "the screen's poll does not lift a no")
        acts.recheck(s, {"manual": True})
        check(not ca.refused("browse"), "a Re-check press does")
    finally:
        acts._check_rows, acts.publish, acts._keep_cli_reachable, acts._revive_brain = real

    # ── bypass mode: the gate never saw it ────────────────────────────────
    print("\nbypass mode: the verb asks through the main session itself")
    from vori.session import VoiceSession as Session
    with standing(Machine("darwin", {"brew"})) as st:
        seen = []
        reply = ca.ensure(types.SimpleNamespace(), {"action": "ensure", "id": "browse"},
                          ask=lambda d: (seen.append(d), (False, ca.deny_message("browse")))[1])
        check(len(seen) == 1 and seen[0].tier == P.ASK and seen[0].capability == "browse"
              and seen[0].obj.startswith("install Node.js, then"),
              "no gate yes on record: the verb asks, with the same sentence", seen)
        check(not reply["ok"] and "fetch the text of a page" in reply["error"] and st.m.calls == [],
              "…a no there installs nothing", (reply, st.m.calls))

        # The real door: Session._ask_capability parks on the main gate and
        # `_on_main_permission_ask` speaks it; /deny (the main gate's
        # resolve) answers the waiting verb.
        said: list[str] = []
        fake = types.SimpleNamespace(
            _pending_consent=None, _paused=False, _main_gate=None, _grants=P.Grants(
                path=os.path.join(TMP, "grants-bypass.toml")),
            bridge=None, mouth=types.SimpleNamespace(say=said.append),
            ui=types.SimpleNamespace(event=lambda *a, **k: None),
            _log=lambda *a: None, _arm_await=lambda *a: None, _last_audio_at=0.0,
            _state_attention_sync=lambda: None)
        fake._on_main_permission_ask = lambda d: Session._on_main_permission_ask(fake, d)
        fake._ensure_main_gate = lambda: Session._ensure_main_gate(fake)
        fake._ask_capability = lambda d: Session._ask_capability(fake, d)
        out: dict = {}
        t = threading.Thread(target=lambda: out.update(r=ca.ensure(
            fake, {"action": "ensure", "id": "browse"})))
        t.start()
        for _ in range(500):
            # the gate parks the ask (pending) BEFORE it calls
            # _on_main_permission_ask, which then speaks: wait for the
            # speech too, or a slow runner reads `said` between the two.
            if (fake._main_gate is not None and fake._main_gate.pending is not None
                    and said):
                break
            threading.Event().wait(0.01)
        check(said and said[-1].startswith("Quick check — may I install Node.js, then")
              and said[-1].endswith("a download of unknown size?") and "always" not in said[-1],
              "spoken by _on_main_permission_ask, no 'always' offered", said)
        Session._resolve_permission_command(types.SimpleNamespace(
            _pending_consent=None, _main_gate=fake._main_gate, _pool=None,
            ui=fake.ui, _announce_grant=lambda *a: None), False)
        t.join(5)
        check(not t.is_alive() and not out["r"]["ok"]
              and "fetch the text of a page" in out["r"]["error"] and st.m.calls == [],
              "/deny answers the waiting verb with the fallback; nothing installed", out)
        check(ca.refused("browse"), "…and that no is remembered too")

        ca.clear_refusals()
        t = threading.Thread(target=lambda: out.update(r=ca.ensure(
            fake, {"action": "ensure", "id": "browse"})))
        t.start()
        for _ in range(200):
            if fake._main_gate.pending is not None:
                break
            threading.Event().wait(0.01)
        fake._main_gate.resolve(True)
        t.join(5)
        check(out["r"]["ok"] and st.m.ran == ["node", "playwright-mcp", "chromium"]
              and not ca.take_approval("browse"),
              "a yes there installs, and leaves no stray approval", (out, st.m.ran))

    # ── a worker ──────────────────────────────────────────────────────────
    print("\na worker's ask surfaces as its own parked permission")
    from vori.workers import Worker
    with standing(Machine("darwin", {"brew"})):
        events, saved = [], []
        rec = types.SimpleNamespace(status="running", blocked_since=0.0, question="", label="lane")
        wfake = types.SimpleNamespace(rec=rec, store=types.SimpleNamespace(
            save=lambda r, reason="": saved.append(reason)),
            on_event=lambda kind, r, detail: events.append((kind, detail)))
        responses: list = []
        g = P.PermissionGate(lambda *a: responses.append(a), WS,
                             on_ask=lambda d: Worker._on_permission_ask(wfake, d), label="lane",
                             grants=P.Grants(path=os.path.join(TMP, "grants-lane.toml")))
        g.handle("w1", "Bash", {"command": CMD.format("browse")})
        check(rec.status == "blocked" and rec.question.startswith("permission to install Node.js")
              and events and events[0][0] == "permission_ask",
              "the worker is BLOCKED on the manifest sentence", (rec.question, events))
        g.resolve(True, "yes")
        check(ca.take_approval("browse"), "a worker's yes is the verb's approval too")

    # ── the prompt line ───────────────────────────────────────────────────
    print("\nthe prompt line: only what is missing, nothing when nothing is")
    absent = lambda tid, probe: False                     # noqa: E731
    present = lambda tid, probe: True                     # noqa: E731
    line = ca.prompt_line("claude", "/v/bin/python", detector=absent, platform="darwin")
    check(line.count("\n") == 3 and "browsing (`browse`)" in line
          and "/v/bin/python -m vori.taskctl capability ensure <id>" in line,
          "all absent, Claude: one line naming browsing and the verb", line)
    check("page inspection" not in line and "Node" not in line,
          "only what the manifest offers just in time", line)
    check(len(line) < 320, f"…and it is short ({len(line)} chars)", line)
    check(ca.prompt_line("claude", "py", detector=present, platform="darwin") == "",
          "nothing missing: no line at all — zero tokens")
    check(ca.prompt_line("codex", "py", detector=absent, platform="darwin") == "",
          "browsing is Claude-only: no line on Codex")
    node_and_chromium = lambda tid, probe: tid in ("node", "chromium")  # noqa: E731
    check(ca.prompt_line("claude", "py", detector=node_and_chromium, platform="darwin") == "",
          "vori launches Playwright's server itself: Node + Chromium is ready, "
          "with no playwright in the user's user scope")
    check("browse" in ca.prompt_line("claude", "py", detector=lambda *a: 1 / 0, platform="darwin"),
          "a probe that throws reads as absent (the manifest's rule)")
    check(ca.prompt_line("claude", "py", detector=absent, manifest=object()) == "",
          "a failure inside costs the line, never the spawn")
    for wplat in ("darwin", "linux"):
        caps_saved = caps.platform_key
        ca._real_detector, saved_det = (lambda: present), ca._real_detector
        caps.platform_key = lambda target=None, p=wplat: p
        try:
            w = types.SimpleNamespace(rec=types.SimpleNamespace(narrate=False, platform="claude"))
            prompt = Worker._compose_prompt(w, "")
        finally:
            ca._real_detector, caps.platform_key = saved_det, caps_saved
        check("capability ensure" not in prompt, f"{wplat}: a ready worker's prompt has no line")
    ca._real_detector, saved_det = (lambda: absent), ca._real_detector
    try:
        w = types.SimpleNamespace(rec=types.SimpleNamespace(narrate=False, platform="claude"))
        check(Worker._compose_prompt(w, "").count("capability ensure") == 1,
              "a worker on a bare box gets exactly one line")
    finally:
        ca._real_detector = saved_det

    # ── taskctl and the socket ────────────────────────────────────────────
    print("\nthe verb's plumbing")
    sent: list = []
    real_request = taskctl.request
    taskctl.request = lambda payload: (sent.append(payload), {"ok": True})[1]
    try:
        rc = taskctl.main(["capability", "ensure", "browse", "--again"])
        check(rc == 0 and sent[-1] == {"verb": "capability", "action": "ensure", "id": "browse",
                                      "again": True}, "taskctl sends ensure with --again", sent)
        check(taskctl.main(["capability", "install", "browse"]) == 2
              and taskctl.main(["capability", "ensure"]) == 2
              and taskctl.main(["capability", "ensure", "browse", "--yes"]) == 2,
              "anything else is refused at the caller")
    finally:
        taskctl.request = real_request
    check(taskctl.budget({"verb": "capability"}) == ca.ASK_TIMEOUT_S,
          "the client waits for the answer and the install, not 15 s")
    from vori.workers import VerbServer
    vs = VerbServer(None)
    check(not vs._dispatch({"verb": "capability", "action": "ensure", "id": "browse"})["ok"],
          "no session hook: refused, not crashed")
    vs.on_capability = lambda req: {"ok": True, "got": req.get("id")}
    check(vs._dispatch({"verb": "capability", "action": "ensure", "id": "browse"})
          == {"ok": True, "got": "browse"}, "the socket forwards to the session")

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    TMP = tempfile.mkdtemp(prefix="vori-capask-")
    CFG.PERMISSIONS_LOG_PATH = os.path.join(TMP, "permission-log.jsonl")
    raise SystemExit(main())
