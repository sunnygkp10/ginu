#!/usr/bin/env python3
"""Gemini as a third CLI engine, and the two walls around it.

Gemini is the first engine here that is neither Claude nor an endpoint on
the Claude binary: it is its own executable (`agy`/`gemini`), spawned and
talked to over stdin/stdout in bidirectional stream-json mode. The user's hard
requirement: it must be a piped CLI engine like the
others, never an HTTP API integration. The first section below asserts that
from the outside — real argv, no network module, env vars aimed at a child
process rather than a request — because a refactor that quietly grew an
HTTP client would otherwise satisfy every functional check.

The second wall is the registry. `Adapter.binary` used to answer
`CLAUDE_BIN` for anything that was not codex, so before this wiring a Gemini
engine would have spawned the Claude binary and reported itself as Gemini.
That is a silent failure of exactly the kind this repo writes tests for, so
the binary assertions come in pairs: every one that proves Gemini resolves
its own executable proves, beside it, that Claude still resolves its own.

Nothing here spawns a CLI. Constructing a bridge stores its argv and its
env without starting a process, which is what makes `_argv()` safe to read.

Run:  python scripts/test_gemini_engine.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.config import CFG
        from vori import models
        from vori import cli_bridge
        from vori.gemini_bridge import GeminiBridge

        print("\n  it is a piped CLI, not an HTTP integration\n")
        import ast
        import inspect
        from vori import gemini_bridge
        source = inspect.getsource(gemini_bridge)
        # From the import graph, not from the text. A substring search over
        # the source is defeated by prose — the comment about auto-approving
        # "all tool permission requests" contains the word `requests` — and a
        # check that fails on an innocent sentence is one someone deletes.
        imported: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.add((node.module or "").split(".")[0])
        for module in ("urllib", "requests", "httpx", "http", "aiohttp", "socket"):
            check(f"the bridge never imports {module}", module not in imported,
                  repr(sorted(imported)))
        # And the shape the requirement actually names: everything it talks
        # to is a subprocess's stdin. `send` is the one method that could
        # plausibly have become a request, so it is asserted directly.
        check("send writes to the child's stdin",
              "self.proc.stdin.write" in inspect.getsource(gemini_bridge.GeminiBridge.send))
        check("and never touches the network module set",
              not (imported & {"urllib", "requests", "httpx", "http", "aiohttp", "socket"}),
              repr(sorted(imported)))

        print("\n  the adapter is registered and speaks the CLI's own model names\n")
        check("gemini is in the registry", "gemini" in models.REGISTRY)
        adapter = models.REGISTRY.get("gemini")
        # Real names, taken from the installed CLI's `agy models` rather
        # than invented — a typo here is a spawn that fails on an unknown
        # model id, at the moment a person is waiting for an answer.
        check("a worker tier lands on a flash model",
              adapter is not None and "flash" in adapter.model_for_tier("standard"),
              repr(adapter and adapter.model_for_tier("standard")))
        check("an apex tier lands on a pro model",
              adapter is not None and "pro" in adapter.model_for_role(models.MAIN),
              repr(adapter and adapter.model_for_role(models.MAIN)))

        print("\n  the wall: it spawns its own binary, and Claude still spawns its own\n")
        check("Gemini resolves the Gemini executable",
              adapter is not None and adapter.binary == CFG.GEMINI_BIN,
              repr(adapter and adapter.binary))
        check("which is not the Claude binary",
              adapter is not None and adapter.binary != CFG.CLAUDE_BIN,
              repr(adapter and adapter.binary))
        claude = models.REGISTRY["claude"]
        check("Claude still resolves the Claude executable",
              claude.binary == CFG.CLAUDE_BIN, repr(claude.binary))
        check("and is not the Gemini binary",
              claude.binary != CFG.GEMINI_BIN, repr(claude.binary))

        print("\n  it is reached through the same seam as every other engine\n")
        gem = cli_bridge.bridge_for(lambda _t: None, platform="gemini")
        check("bridge_for builds a GeminiBridge for the gemini platform",
              isinstance(gem, GeminiBridge), type(gem).__name__)
        plain = cli_bridge.bridge_for(lambda _t: None, platform="claude")
        check("and a Claude bridge for the claude platform",
              not isinstance(plain, GeminiBridge),
              type(plain).__name__)

        print("\n  the command line it would spawn is a real one\n")
        argv = gem._argv()
        check("argv starts with the Gemini binary", argv[0] == CFG.GEMINI_BIN, repr(argv[0]))
        check("argv never names the Claude binary", CFG.CLAUDE_BIN not in argv, repr(argv))
        for flag in ("--input-format", "stream-json", "--output-format"):
            check(f"argv carries {flag}", flag in argv, repr(argv))
        check("the model on the command line is one of the CLI's own",
              gem.model in adapter.aliases, repr(gem.model))

        print("\n  effort from another engine is dropped, not passed through\n")
        # ClaudeBridge resolves effort against the SESSION's platform even
        # when the bridge is built for another one, so a worker spawned from
        # a Codex session reaches here holding "xhigh". agy accepts three
        # values and would reject it at spawn.
        leaked = cli_bridge.bridge_for(lambda _t: None, platform="gemini",
                                       effort="xhigh")
        check("a foreign effort never reaches the command line",
              "--effort" not in leaked._argv(), repr(leaked._argv()))
        kept = cli_bridge.bridge_for(lambda _t: None, platform="gemini", effort="high")
        check("one of agy's three does",
              "--effort" in kept._argv() and "high" in kept._argv(),
              repr(kept._argv()))

        print("\n  the ungated hole is refused, and only for Gemini\n")
        gated = cli_bridge.bridge_for(lambda _t: None, platform="gemini",
                                      permission_mode="vori")
        try:
            gated._argv()
            raised = ""
        except RuntimeError as exc:
            raised = str(exc)
        check("a Gemini bridge under vori's gate refuses to start", bool(raised),
              "it built an argv instead of refusing")
        # Gemini runs Full auto or Read only (permission-modes T8); asking
        # for a gated mode is refused with the user-facing reason.
        check("and the refusal says what Gemini can run instead",
              "Full auto" in raised and "Read only" in raised,
              repr(raised))
        # The inverse trap, asserted separately because it is a different
        # mistake with the same silence. `disallow_tools` means "deny every
        # tool"; the inherited `or self._disallow_tools` on the bypass
        # branch would have AUTO-APPROVED every tool — the exact opposite of
        # what the caller asked for, while looking like a working spawn.
        # A mutation test found this assertion missing after the comment
        # describing the bug was already written.
        no_tools = cli_bridge.bridge_for(lambda _t: None, platform="gemini",
                                        disallow_tools=True)
        try:
            argv_no_tools = no_tools._argv()
            refusal = ""
        except RuntimeError as exc:
            refusal, argv_no_tools = str(exc), []
        check("a Gemini bridge asked to deny every tool refuses", bool(refusal),
              f"it built {argv_no_tools}")
        check("and never auto-approves everything instead",
              "--dangerously-skip-permissions" not in argv_no_tools,
              repr(argv_no_tools))
        # The paired half: the refusal is Gemini's, not a global change to
        # how permission modes are handled.
        claude_vori = cli_bridge.bridge_for(lambda _t: None, platform="claude",
                                            permission_mode="vori")
        check("a Claude bridge still builds its own vori gate argv",
              "--permission-prompt-tool" in claude_vori._argv(),
              repr(claude_vori._argv()))
        claude_no_tools = cli_bridge.bridge_for(lambda _t: None, platform="claude",
                                                disallow_tools=True)
        check("and a Claude bridge still denies every tool its own way",
              "--disallowedTools" in claude_no_tools._argv(),
              repr(claude_no_tools._argv()))

        print("\n  the key goes to the child, never to this process\n")
        CFG.GEMINI_API_KEY = "gm-test-key"
        CFG.GEMINI_BASE_URL = "https://example.invalid/gemini"
        wired = cli_bridge.bridge_for(lambda _t: None, platform="gemini")
        env = dict(getattr(wired, "_env_extra", {}))
        check("the worker carries the Gemini key",
              env.get("GEMINI_API_KEY") == "gm-test-key", repr(env))
        check("and the configured base URL",
              env.get("GEMINI_BASE_URL") == "https://example.invalid/gemini",
              repr(env))
        check("this process was never given the key",
              os.environ.get("GEMINI_API_KEY") != "gm-test-key",
              repr(os.environ.get("GEMINI_API_KEY")))
        other = cli_bridge.bridge_for(lambda _t: None, platform="claude")
        other_env = dict(getattr(other, "_env_extra", {}))
        check("a Claude bridge is given no Gemini settings",
              "GEMINI_API_KEY" not in other_env and "GEMINI_BASE_URL" not in other_env,
              repr(other_env))
        carried = cli_bridge.bridge_for(
            lambda _t: None, platform="gemini", env_extra={"VORI_LEASE_ID": "abc"})
        carried_env = dict(getattr(carried, "_env_extra", {}))
        check("a caller's own env_extra is not trampled",
              carried_env.get("VORI_LEASE_ID") == "abc")
        check("and the key is still wired alongside it",
              carried_env.get("GEMINI_API_KEY") == "gm-test-key")

        print("\n  an unset key leaves the CLI's own sign-in alone\n")
        CFG.GEMINI_API_KEY = ""
        CFG.GEMINI_BASE_URL = ""
        unsigned = cli_bridge.bridge_for(lambda _t: None, platform="gemini")
        check("nothing is exported over an empty key",
              "GEMINI_API_KEY" not in dict(getattr(unsigned, "_env_extra", {})),
              repr(getattr(unsigned, "_env_extra", {})))

        print("\n  the read side normalizes the CLI's events onto a Turn\n")
        # The whole read path is `_handle`, so driving it with the event
        # shapes the shipped binary documents is real evidence about the
        # half of the protocol that IS verified — and this starts no
        # process, so it is safe to run anywhere.
        from vori.cli_bridge import Turn
        seen: dict[str, list] = {"text": [], "tools": [], "results": [], "blocks": 0}

        def on_text(chunk):
            seen["text"].append(chunk)

        def on_tool_use(name, params):
            seen["tools"].append((name, params))

        def on_tool_result(result):
            seen["results"].append(result)

        def on_block_end():
            seen["blocks"] += 1

        read = cli_bridge.bridge_for(
            on_text, platform="gemini", on_tool_use=on_tool_use,
            on_tool_result=on_tool_result, on_block_end=on_block_end)
        # Stand in for what `send` sets up, without a process to talk to.
        read._current = Turn(text_blocks=[], tool_calls=[], seq=1)
        read._turn_done.clear()
        read._handle({"event": "init", "conversation_id": "conv-123"})
        check("the session id is taken off init",
              read.session_id == "conv-123", repr(read.session_id))
        read._handle({"event": "step_update", "step_update": {
            "conversation_id": "conv-123", "step_type": "agent_response",
            "text_delta": "hello "}})
        read._handle({"event": "step_update", "step_update": {
            "step_type": "agent_response", "text_delta": "there",
            "state": "DONE", "usage": {"input_tokens": 7, "output_tokens": 3,
                                       "cache_read_tokens": 11}}})
        check("deltas reach the speaker as they arrive",
              seen["text"] == ["hello ", "there"], repr(seen["text"]))
        check("and are kept for the transcript",
              read._current.text_blocks == ["hello ", "there"],
              repr(read._current.text_blocks))
        check("a finished block is announced", seen["blocks"] == 1, repr(seen["blocks"]))
        check("the usage block lands on the turn",
              (read._current.input_tokens, read._current.output_tokens,
               read._current.cache_read) == (7, 3, 11),
              repr((read._current.input_tokens, read._current.output_tokens,
                    read._current.cache_read)))
        read._handle({"event": "step_update", "step_update": {
            "step_type": "tool", "state": "ACTIVE",
            "tool_info": {"name": "shell", "parameters": {"command": "ls"}}}})
        check("a tool call reaches the interface",
              seen["tools"] == [("shell", {"command": "ls"})], repr(seen["tools"]))
        check("and is recorded on the turn",
              read._current.tool_calls == [("shell", {"command": "ls"})],
              repr(read._current.tool_calls))
        read._handle({"event": "step_update", "step_update": {
            "step_type": "tool", "state": "DONE",
            "tool_info": {"name": "shell", "result": "a.txt"}}})
        check("a tool result is reported, not dropped",
              seen["results"] == [{"name": "shell", "result": "a.txt"}],
              repr(seen["results"]))
        read._handle({"event": "result", "result": {
            "conversation_id": "conv-123", "status": "SUCCESS",
            "usage": {"input_tokens": 9, "output_tokens": 4},
            "duration_seconds": 1.5}})
        check("the terminal result releases the waiter", read._turn_done.is_set())
        check("with the turn's timing recorded",
              read._current.duration_ms == 1500, repr(read._current.duration_ms))
        check("and the final usage values", read._current.input_tokens == 9,
              repr(read._current.input_tokens))

        # The refusal side of the same path, run on its own thread and
        # joined with a timeout rather than called inline.
        #
        # That is not fussiness. `_note_auth_failure` takes `self._lock`,
        # and this handler originally called it from INSIDE a block already
        # holding that lock — a plain non-reentrant `threading.Lock`, so the
        # read thread deadlocked every time a credential was rejected. A
        # test that calls this inline does not report that regression, it
        # hangs the whole suite, which is how the bug survived being written
        # in the first place. On a thread, a re-introduced deadlock is a
        # clean FAIL with a name on it.
        import threading
        failed = cli_bridge.bridge_for(lambda _t: None, platform="gemini")
        failed._current = Turn(text_blocks=[], tool_calls=[], seq=1)
        failed._turn_done.clear()
        worker = threading.Thread(target=failed._handle, args=(
            {"event": "result", "result": {
                "status": "ERROR", "error": "credential rejected"}},), daemon=True)
        worker.start()
        worker.join(timeout=5.0)
        check("a rejected credential does not deadlock the read thread",
              not worker.is_alive())
        check("a rejected credential is marked on the turn",
              failed._current.auth_failed, repr(failed._current.auth_failed))
        check("and is not mistaken for a clean finish",
              failed._current.is_error, repr(failed._current.is_error))
        check("the waiting caller is released rather than left hanging",
              failed._turn_done.is_set())
        # An ordinary error must NOT be read as a dead credential, or the
        # session would tell someone to sign in over a failed tool call.
        ordinary = cli_bridge.bridge_for(lambda _t: None, platform="gemini")
        ordinary._current = Turn(text_blocks=[], tool_calls=[], seq=1)
        ordinary._turn_done.clear()
        ordinary._handle({"event": "result", "result": {
            "status": "ERROR", "error": "the author of this file is unknown"}})
        check("an ordinary error is not mistaken for a dead credential",
              not ordinary._current.auth_failed, repr(ordinary._current.auth_failed))
        check("but the turn is still marked as failed",
              ordinary._current.is_error, repr(ordinary._current.is_error))

        print("\n  a screen can find it, so its availability is honest\n")
        from vori import cli_discovery
        row = cli_discovery.cli("gemini")
        check("discovery has a row for it", row is not None)
        check("with no guessed sign-in command", row is not None and not row.login,
              repr(row and row.login))
        # Without a row, `engine_slice_view` falls through to
        # `_hosted_availability`, which reports `installed: True` for a CLI
        # that may be absent — the row is what makes that answer truthful.
        check("whose binary is the one the adapter spawns",
              row is not None and row.binary() == CFG.GEMINI_BIN,
              repr(row and row.binary()))

    print()
    if FAILED:
        print(f"FAIL — {FAILED} check(s) failed")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
