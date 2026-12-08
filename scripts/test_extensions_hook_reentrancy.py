#!/usr/bin/env python3
"""extensions/45 — the depth/re-entrancy guards (`vori/hooks.py`,
`vori/extensions/hooks.py`, Extensions design §5.2, implementation task 45
`hookreentry`).

Task 42 (`hookcatalog`) already landed and tested the `VORI_HOOK_DEPTH`
guard's two in-process halves (env var, and a hook-started thread) in
`scripts/test_extensions_hooks_dispatch.py` — this file does not repeat
that. What is here is what task 42 left open, honestly:

  - the depth seam actually surviving a real process boundary, which is
    the whole point of "depth rides the run, not the process" — task 42's
    test proved the reader and the seam's shape, not that a real
    subprocess started with `spawn_env()`'s output actually refuses
  - `task.pre_spawn` refusing outright, before any hook runs, for a
    workflow-sourced spawn — cheaper and independent of the depth counter
  - a `vault.pre_write` hook naming a vault-writing action, refused at
    save, before it can ever deadlock the writer's own lock
  - a `tool.pre` hook naming a task action (the fork-bomb case design
    §5.2 also calls out), refused at save for the same reason

Run:  python scripts/test_extensions_hook_reentrancy.py
"""
from __future__ import annotations

import os
import subprocess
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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_HOOK_DEPTH", None)

        from vori import hooks as dispatcher
        from vori.extensions import hooks as ext_hooks
        from vori.extensions import index as ext_index
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        ext_hooks.register()

        # ── the seam across a real process boundary ─────────────────────
        print("depth rides the run, not the process — proved across a real fork")
        env = {**os.environ, **dispatcher.spawn_env(1)}
        check("spawn_env(1) is what a runner hands to pool.spawn(env_extra=...)",
              env.get("VORI_HOOK_DEPTH") == "1", env.get("VORI_HOOK_DEPTH"))

        proof = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); from vori import hooks as d; "
             "v = d.dispatch('tool.pre', {'tool': 'Edit'}); "
             "print(v.verdict, v.reentrant)" % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))],
            env=env, capture_output=True, text=True, timeout=30)
        check("a brand-new process started with spawn_env(1) refuses on its own dispatch",
              proof.stdout.strip() == "allow True", (proof.stdout, proof.stderr))

        clean = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); from vori import hooks as d; "
             "print(d.current_depth())" % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))],
            env=os.environ, capture_output=True, text=True, timeout=30)
        check("…and a process started without it sees depth zero",
              clean.stdout.strip() == "0", (clean.stdout, clean.stderr))

        # ── task.pre_spawn: refused before any hook runs ─────────────────
        print("\ntask.pre_spawn refuses a workflow-sourced spawn outright")
        ran = []
        dispatcher.set_hook_runner(lambda row, payload: ran.append(1) or {"verdict": "block"})

        never_saved = ext_hooks.create_hook(
            {"name": "Would-be gate", "use_when": "x",
             "event": "task.pre_spawn", "timeout_s": 5,
             "action": {"kind": "call", "verb": "ext list", "args": {}}},
            writer=w, actor="test")
        check("a task.pre_spawn hook can be saved at all (not the thing under test)",
              never_saved["event"] == "task.pre_spawn", never_saved)

        v = dispatcher.dispatch("task.pre_spawn", {"source": "workflow:nightly-review"})
        check("a workflow-sourced spawn is refused", v.verdict == "allow", v.as_dict())
        check("…flagged as the workflow-spawn refusal, not the depth guard",
              v.workflow_spawn is True and v.reentrant is False, v.as_dict())
        check("…and the hook body never ran", not ran, ran)

        v = dispatcher.dispatch("task.pre_spawn", {"source": "trigger:some-slug"})
        check("a trigger-sourced spawn is NOT refused by this guard — the hook runs",
              ran == [1], (v.as_dict(), ran))
        check("…and its verdict is the hook's own", v.verdict == "block", v.as_dict())

        ran.clear()
        v = dispatcher.dispatch("task.pre_spawn", {})
        check("no source at all behaves like any other spawn — the hook runs",
              ran == [1], (v.as_dict(), ran))

        triggers.delete_trigger(never_saved["slug"], writer=w, actor="test")
        dispatcher.set_hook_runner(None)

        # ── save-time: vault.pre_write may never write ───────────────────
        print("\na vault.pre_write hook naming a vault-writing action is refused at save")
        for verb, is_write in [
            ("ext surface create", True), ("ext surface edit", True),
            ("ext surface delete", True), ("ext surface enable", True),
            ("ext surface disable", True),
            ("ext trigger create", True), ("ext trigger edit", True),
            ("ext trigger delete", True), ("ext trigger enable", True),
            ("ext trigger disable", True),
            ("ext vocab add", True), ("ext vocab edit", True), ("ext vocab remove", True),
            ("ext pack install", True), ("ext pack remove", True),
            ("ext list", False), ("ext show", False),
            ("ext trigger pause", False), ("ext vocab list", False),
            ("ext pack list", False), ("ext pack show", False), ("ext pack export", False),
            ("ext probe", False), ("ext secret-set", False),
        ]:
            msg = refused(lambda verb=verb: ext_hooks.create_hook(
                {"name": f"probe {verb}", "use_when": "x",
                 "event": "vault.pre_write", "timeout_s": 5,
                 "action": {"kind": "call", "verb": verb, "args": {}}},
                writer=w, actor="test"), "invalid")
            if is_write:
                check(f"{verb!r} is refused (writes through the vault writer)",
                      "deadlock" in msg, msg)
            else:
                check(f"{verb!r} is accepted (never touches the vault writer)",
                      msg == "", msg)

        # the read-only ones actually persisted — clean them up and prove
        # the refused ones never wrote a single byte
        before = {r["slug"] for r in ext_hooks.list_hooks()}
        msg = refused(lambda: ext_hooks.create_hook(
            {"name": "definitely refused", "use_when": "x",
             "event": "vault.pre_write", "timeout_s": 5,
             "action": {"kind": "call", "verb": "ext surface create", "args": {}}},
            writer=w, actor="test"), "invalid")
        after = {r["slug"] for r in ext_hooks.list_hooks()}
        check("a refused save writes nothing to the vault", before == after, (before, after))
        check("…and the reason names the writer and the deadlock",
              "vault" in msg.lower() and "deadlock" in msg.lower(), msg)

        # an existing hook may not be edited into a vault-write either
        editable = ext_hooks.create_hook(
            {"name": "starts safe", "use_when": "x",
             "event": "vault.pre_write", "timeout_s": 5,
             "action": {"kind": "call", "verb": "ext list", "args": {}}},
            writer=w, actor="test")
        msg = refused(lambda: ext_hooks.update_hook(
            editable["slug"], {"action": {"kind": "call", "verb": "ext trigger delete", "args": {}}},
            writer=w, actor="test"), "invalid")
        check("editing a safe hook into a vault-write is refused too", "deadlock" in msg, msg)

        # ── save-time: tool.pre may never file a task ────────────────────
        print("\na tool.pre hook naming a task action is refused at save (the fork-bomb case)")
        msg = refused(lambda: ext_hooks.create_hook(
            {"name": "spawns an agent", "use_when": "x",
             "event": "tool.pre", "timeout_s": 5,
             "action": {"kind": "task", "agent": "assistant", "brief": "review this"}},
            writer=w, actor="test"), "invalid")
        check("refused, naming the fork-bomb reason",
              "action.kind" in msg and "tool" in msg.lower(), msg)

        ok_call = ext_hooks.create_hook(
            {"name": "just checks", "use_when": "x",
             "event": "tool.pre", "timeout_s": 5,
             "action": {"kind": "call", "verb": "ext list", "args": {}}},
            writer=w, actor="test")
        check("a tool.pre hook whose action is a call is unaffected",
              ok_call["event"] == "tool.pre", ok_call)

        # a task action on an event OTHER than tool.pre is untouched by
        # this refusal — task.pre_spawn is workflow-capable and a task
        # action there is ordinary, ­not a fork bomb through the gate
        other_event_task = ext_hooks.create_hook(
            {"name": "files a task on spawn", "use_when": "x",
             "event": "task.pre_spawn", "timeout_s": 5,
             # a read-only agent works on the desk, so the save-time
             # placement check (a trigger cannot ask "which repo?") passes
             "action": {"kind": "task", "agent": "analyst", "brief": "review this"}},
            writer=w, actor="test")
        check("a task action on task.pre_spawn (not tool.pre) is accepted",
              other_event_task["event"] == "task.pre_spawn", other_event_task)

        dispatcher.shutdown()
        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
