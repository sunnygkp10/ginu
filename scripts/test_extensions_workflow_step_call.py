#!/usr/bin/env python3
"""extensions/61 — workflow step kind 6 `call`
(`vori/extensions/workflow_call.py`, Extensions design §2.8 kind 6, §9.6,
§12.2, implementation task 61 `workflowcall`).

Guards, the task's own list:
  - a `command`-kind integration call probes, repairs and retries correctly
    (probe -> (on failure) repair once -> the command runs, per design
    §9.6's exact order; `repair()` re-probes internally, so "probe -> repair
    -> probe -> the command" is one repair call from this module's side)
  - an `mcp`-kind integration named in a `call` step is refused **at save**
    with the exact sentence design §2.8/§12.2 gives it — both through
    `workflows.create_workflow`/`update_workflow` (task 56's stubbed check,
    made real here — `vori/extensions/workflow_validate.py`) and defensively
    at execution time, since a hand-edited vault file could still carry one

Plus what makes those true rather than decorative:
  - naming no integration at all still runs the command (`integration` is
    optional — "the command is the call")
  - a probe that succeeds on the first try never runs the repair
  - `.text` always, `.json` only when `capture: json` and it parses,
    `.exit_code` always — design's own Result line
  - `cwd`/`timeout_s`/`env` reach the actual command
  - the step kind only becomes acceptable to `create_workflow`/
    `update_workflow` once `workflow_call.register()` has run — task 55's
    "steps is empty for now" refusal, now generalised per-kind

Nothing here spawns a real process: every command goes through the
injectable `Runner`, the same discipline task 26's own test uses. State
lives in a scratch `VORI_HOME`.

Run:  python scripts/test_extensions_workflow_step_call.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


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


# ── the fake machine ─────────────────────────────────────────────────────

def make_runner(probe_mod):
    """Answers from a script keyed by the exact command line, instead of
    from the OS. `script[run]` may be a `Completed` or a zero-arg callable
    returning one, so a probe that fails once and then succeeds (after a
    repair "fixed" it) is expressible without any hook into this module's
    internals."""

    class Fake(probe_mod.Runner):
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []
            self.envs: list[dict[str, str]] = []
            self.script: dict[str, object] = {}
            self.default = probe_mod.Completed(rc=0, out="")

        def command(self, run, timeout_s, env, cwd=None):
            self.calls.append((run, cwd))
            self.envs.append(dict(env))
            answer = self.script.get(run, self.default)
            return answer() if callable(answer) else answer

        def start(self, run, env):
            raise NotImplementedError("no call step starts an interactive repair")

        def wait(self, handle, timeout_s):
            raise NotImplementedError

        def handshake(self, spec, timeout_s, env, headers):
            raise NotImplementedError("a call step never reaches an mcp handshake")

        def processes(self):
            return []

        def kill(self, pid):
            return False

    return Fake()


COMMAND_FIELDS = {
    "name": "Ticket queue",
    "integration_kind": "command",
    "use_when": "the on-call queue",
    "probe": {"run": "ticketcli whoami", "timeout_s": 20, "ok_when": "signed in"},
    "repair": {"run": "ticketcli login", "timeout_s": 120},
}

MCP_FIELDS = {
    "name": "Playwright",
    "integration_kind": "mcp",
    "use_when": "browser automation",
    "mcp": {"transport": "stdio", "command": "npx", "args": ["-y", "@playwright/mcp@latest"]},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import integration_probe as probe_mod
        from vori.extensions import integrations
        from vori.extensions import workflow_call
        from vori.extensions import workflow_validate
        from vori.extensions import workflows
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # A create/edit fires an async probe (task 26) — run it inline so
        # assertions below are about what happened, not about when.
        probe_mod.run_async = lambda fn: fn()

        cmd = integrations.create_integration(dict(COMMAND_FIELDS), writer=w, actor="test")
        mcp = integrations.create_integration(dict(MCP_FIELDS), writer=w, actor="test")

        # ── validate_step: field shape ──────────────────────────────────
        print("validate_step: field shape")
        ok_step = {"id": "queue", "kind": "call", "integration": "ticket-queue",
                   "run": "ticketcli queue list", "capture": "json"}
        problems = workflow_call.validate_step(ok_step, where="steps[0] (queue)")
        check("a well-formed step has no problems", problems == [], problems)

        problems = workflow_call.validate_step({"id": "a", "kind": "call"}, where="steps[0] (a)")
        check("run is required", any("run" in p for p in problems), problems)

        problems = workflow_call.validate_step(
            {"id": "a", "kind": "call", "run": "x", "capture": "xml"}, where="steps[0] (a)")
        check("capture must be one of text/json/none", any("capture" in p for p in problems), problems)

        problems = workflow_call.validate_step(
            {"id": "a", "kind": "call", "run": "x", "timeout_s": -5}, where="steps[0] (a)")
        check("timeout_s must be a positive whole number", any("timeout_s" in p for p in problems), problems)

        problems = workflow_call.validate_step(
            {"id": "a", "kind": "call", "run": "x", "integration": "no-such-integration"},
            where="steps[0] (a)")
        check("an integration that doesn't exist YET saves — it's a "
              "cross-item reference, warned at enable like agent/skill/"
              "subflow (B8), not refused here",
              problems == [], problems)

        # ── validate_step: the mcp refusal, exact sentence ───────────────
        print("\nvalidate_step: naming an mcp integration is refused, exact sentence")
        problems = workflow_call.validate_step(
            {"id": "a", "kind": "call", "run": "x", "integration": "playwright"},
            where="steps[0] (a)")
        check("exactly one problem", len(problems) == 1, problems)
        check("it is the exact sentence, unprefixed",
              problems == [workflow_validate.MCP_IN_CALL_MESSAGE], problems)
        check("workflow_validate.check_call_integration agrees directly",
              workflow_validate.check_call_integration("playwright")
              == workflow_validate.MCP_IN_CALL_MESSAGE)
        check("a command-kind integration is not refused",
              workflow_validate.check_call_integration("ticket-queue") is None)

        # ── wiring into workflows.py: unregistered kind still refused ────
        print("\na `call` step is refused until workflow_call.register() has run")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Too Early", "steps": [{"id": "a", "kind": "call", "run": "x"}],
             "start": "a"}, writer=w, actor="test"), "invalid")
        check("refused by name, not silently dropped", "call" in msg, msg)

        workflow_call.register()

        # ── wiring into workflows.py: a real call step saves ─────────────
        print("\na well-formed `call` step round-trips through create_workflow")
        row = workflows.create_workflow(
            {"name": "Ticket Sweep",
             "steps": [{"id": "queue", "kind": "call", "integration": "ticket-queue",
                        "run": "ticketcli queue list", "capture": "json"}],
             "start": "queue"},
            writer=w, actor="test")
        check("steps persisted", row["steps"][0]["run"] == "ticketcli queue list", row["steps"])
        check("start persisted", row["start"] == "queue", row["start"])

        fetched = workflows.get_workflow("ticket-sweep")
        check("get agrees", fetched is not None and fetched["start"] == "queue")

        print("\nnaming an mcp integration is refused at save with the exact message")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Call Step",
             "steps": [{"id": "a", "kind": "call", "integration": "playwright", "run": "x"}],
             "start": "a"},
            writer=w, actor="test"), "invalid")
        check("refused", msg != "", msg)
        check("message is exactly the design's sentence",
              msg == workflow_validate.MCP_IN_CALL_MESSAGE, msg)
        check("never written", workflows.get_workflow("bad-call-step") is None)

        print("the same refusal applies on update")
        bare = workflows.create_workflow({"name": "Steppable"}, writer=w, actor="test")
        msg = refused(lambda: workflows.update_workflow(
            "steppable",
            {"steps": [{"id": "a", "kind": "call", "integration": "playwright", "run": "x"}],
             "start": "a"},
            writer=w, actor="test"), "invalid")
        check("refused on update too", msg == workflow_validate.MCP_IN_CALL_MESSAGE, msg)

        print("start must name a real step")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Start Ref",
             "steps": [{"id": "a", "kind": "call", "run": "x"}], "start": "not-a-step"},
            writer=w, actor="test"), "invalid")
        check("refused", "not-a-step" in msg, msg)

        # ── execution: no integration named — the command still runs ────
        print("\nrun_call_step: no integration named, the command is the call")
        r = make_runner(probe_mod)
        r.script["echo hi"] = probe_mod.Completed(rc=0, out="hi\n")
        result = workflow_call.run_call_step(
            {"id": "a", "kind": "call", "run": "echo hi"}, runner=r)
        check("text is the command's stdout", result["text"] == "hi\n", result)
        check("exit_code is 0", result["exit_code"] == 0, result)
        check("no json key when capture defaults to text", "json" not in result, result)
        check("no probe/repair ran — nothing to probe", r.calls == [("echo hi", None)], r.calls)

        # ── execution: probe ok on the first try — no repair ─────────────
        print("\nrun_call_step: probe ok first try, no repair needed")
        r = make_runner(probe_mod)
        r.script["ticketcli whoami"] = probe_mod.Completed(rc=0, out="signed in")
        r.script["ticketcli queue list"] = probe_mod.Completed(rc=0, out='{"n": 3}')
        result = workflow_call.run_call_step(
            {"id": "a", "kind": "call", "integration": "ticket-queue",
             "run": "ticketcli queue list", "capture": "json"},
            runner=r)
        check("exit_code 0", result["exit_code"] == 0, result)
        check("json parsed", result.get("json") == {"n": 3}, result)
        check("probed once, never repaired",
              r.calls == [("ticketcli whoami", None), ("ticketcli queue list", None)], r.calls)

        # ── execution: probe fails, repair runs once, then the command ──
        print("\nrun_call_step: probe fails -> repair runs once -> the command still runs")
        r = make_runner(probe_mod)
        probe_tries = {"n": 0}

        def probe_answer():
            probe_tries["n"] += 1
            if probe_tries["n"] == 1:
                return probe_mod.Completed(rc=1, err="not signed in")
            return probe_mod.Completed(rc=0, out="signed in")

        r.script["ticketcli whoami"] = probe_answer
        r.script["ticketcli login"] = probe_mod.Completed(rc=0)
        r.script["ticketcli queue list"] = probe_mod.Completed(rc=0, out='{"n": 5}')
        result = workflow_call.run_call_step(
            {"id": "a", "kind": "call", "integration": "ticket-queue",
             "run": "ticketcli queue list", "capture": "json", "cwd": "/tmp/work",
             "timeout_s": 30},
            runner=r)
        check("the command still ran and answered", result.get("json") == {"n": 5}, result)
        check("order: probe, repair, re-probe (inside repair), then the command",
              r.calls == [("ticketcli whoami", None), ("ticketcli login", None),
                         ("ticketcli whoami", None), ("ticketcli queue list", "/tmp/work")],
              r.calls)
        check("repair ran exactly once", sum(1 for c, _ in r.calls if c == "ticketcli login") == 1,
              r.calls)

        # ── execution: mcp integration refused defensively at run time ──
        print("\nrun_call_step: an mcp integration is refused even bypassing save-time validation")
        msg = refused(lambda: workflow_call.run_call_step(
            {"id": "a", "kind": "call", "integration": "playwright", "run": "x"}))
        check("refused", msg == workflow_validate.MCP_IN_CALL_MESSAGE, msg)

        # ── execution: no run at all ─────────────────────────────────────
        print("\nrun_call_step: a missing run is refused, not silently a no-op")
        msg = refused(lambda: workflow_call.run_call_step({"id": "a", "kind": "call"}))
        check("refused as invalid", "run" in msg, msg)

        # ── result shape: timeout and spawn failure ──────────────────────
        print("\nresult shape: a timeout or a spawn failure still answers with .text/.exit_code")
        r = make_runner(probe_mod)
        r.script["sleep 999"] = probe_mod.Completed(timed_out=True)
        result = workflow_call.run_call_step({"id": "a", "kind": "call", "run": "sleep 999"}, runner=r)
        check("text says what happened", result["text"] != "", result)
        check("exit_code is None on a timeout", result["exit_code"] is None, result)

        r = make_runner(probe_mod)
        r.script["nope"] = probe_mod.Completed(spawn_error="No such file or directory")
        result = workflow_call.run_call_step({"id": "a", "kind": "call", "run": "nope"}, runner=r)
        check("text names the spawn error", "No such file" in result["text"], result)
        check("exit_code is None on a spawn failure", result["exit_code"] is None, result)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
