#!/usr/bin/env python3
"""extensions/42 — the hook catalogue, the dispatcher and the hang design
(`vori/hooks.py`, `vori/extensions/hooks.py`, Extensions design §3.4.5 and
§5.2, implementation task 42 `hookcatalog`).

Guards, the section's own list first:

  - a hook that sleeps past its deadline still returns `allow`, and it
    returns it *inside the timeout window* — the waiter cut it off, the
    hook did not cooperate
  - `on_hang: block` inverts that
  - three consecutive timeouts auto-pause the hook, and a verdict that
    arrives in time resets the streak
  - a workflow-capable event accepts `timeout_s: 900` at save time while
    `session.pre_turn` refuses anything above 2

and then the two things that make the rest safe:

  - the catalogue is served, not shipped — `ext.hook_events` and the
    validator read the same six rows
  - the depth guard refuses at dispatch, both halves: `VORI_HOOK_DEPTH` in
    the environment, and the in-process ContextVar that catches a
    hook-started workflow, which is a thread and carries no environment

Run:  python scripts/test_extensions_hooks_dispatch.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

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


LINT_HOOK = {
    "name": "Lint before edits",
    "use_when": "checks a command against the house rules before it runs",
    "event": "tool.pre",
    "timeout_s": 1,
    "action": {"kind": "call", "verb": "ext skill check", "args": {}},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_HOOK_DEPTH", None)

        from vori import hooks as dispatcher
        from vori.config import CFG
        from vori.extensions import hooks as ext_hooks
        from vori.extensions import index as ext_index
        from vori.extensions import trigger_state
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        ext_hooks.register()

        # ── the catalogue is served, not shipped ─────────────────────────
        print("the six-event catalogue, from one copy")
        rows = dispatcher.catalogue()
        check("six events", len(rows) == 6, [r["event"] for r in rows])
        check("the design's six, in the design's order",
              [r["event"] for r in rows] == [
                  "tool.pre", "task.pre_spawn", "task.pre_finish",
                  "vault.pre_write", "permission.pre_ask", "session.pre_turn"],
              [r["event"] for r in rows])
        by = {r["event"]: r for r in rows}
        check("the four workflow-capable events are the 900s ones",
              {e for e, r in by.items() if r["workflow_capable"]}
              == {"tool.pre", "task.pre_spawn", "task.pre_finish"},
              {e: r["workflow_capable"] for e, r in by.items()})
        check("session.pre_turn tops out at 2s", by["session.pre_turn"]["max_timeout_s"] == 2)
        check("vault.pre_write tops out at 10s", by["vault.pre_write"]["max_timeout_s"] == 10)
        check("the audio path is not in the catalogue",
              not any("say" in e or "speak" in e or "audio" in e for e in by))
        check("the validator reads the same table",
              dispatcher.max_timeout_s("session.pre_turn") == by["session.pre_turn"]["max_timeout_s"])

        # ── save-time bounds ─────────────────────────────────────────────
        print("\nthe deadline is bounded by the event, at save time")
        long_one = ext_hooks.create_hook(
            {**LINT_HOOK, "name": "Deep review", "event": "task.pre_spawn",
             "timeout_s": 900}, writer=w, actor="test")
        check("a workflow-capable event accepts 900s",
              long_one["timeout_s"] == 900, long_one["timeout_s"])
        check("it is stored as a trigger, not a seventh kind",
              long_one["kind"] == "trigger", long_one["kind"])
        check("…in extensions/triggers/",
              (vault / "extensions" / "triggers" / f"{long_one['slug']}.yaml").is_file())
        check("its mode reads hook", long_one["mode"] == "hook", long_one["mode"])

        msg = refused(lambda: ext_hooks.create_hook(
            {**LINT_HOOK, "name": "Slow turn check", "event": "session.pre_turn",
             "timeout_s": 3}, writer=w, actor="test"), "invalid")
        check("session.pre_turn refuses 3s", "timeout_s" in msg, msg)
        check("…and the refusal names the ceiling and says why", "2s" in msg and "watch trigger" in msg, msg)

        ok_turn = ext_hooks.create_hook(
            {**LINT_HOOK, "name": "Quick turn check", "event": "session.pre_turn",
             "timeout_s": 2}, writer=w, actor="test")
        check("session.pre_turn accepts exactly 2s", ok_turn["timeout_s"] == 2)

        msg = refused(lambda: ext_hooks.create_hook(
            {**LINT_HOOK, "name": "No such event", "event": "mouth.pre_say"},
            writer=w, actor="test"), "invalid")
        check("an event outside the catalogue is refused (the audio path is not hookable)",
              "trigger_source.event" in msg, msg)

        msg = refused(lambda: ext_hooks.create_hook(
            {**LINT_HOOK, "name": "Bad hang", "on_hang": "shrug"},
            writer=w, actor="test"), "invalid")
        check("on_hang must be allow or block", "on_hang" in msg, msg)

        check("a hook is not a fifth SOURCE_KINDS entry",
              "hook" not in triggers.SOURCE_KINDS, triggers.SOURCE_KINDS)
        check("…but source_kinds() accepts it once the variant registered",
              "hook" in triggers.source_kinds(), triggers.source_kinds())

        # ── the hang design ──────────────────────────────────────────────
        print("\nthe waiter enforces the deadline, never the hook")
        for slug in [r["slug"] for r in ext_hooks.list_hooks()]:
            triggers.delete_trigger(slug, writer=w, actor="test")

        hung = ext_hooks.create_hook(dict(LINT_HOOK), writer=w, actor="test")
        slug = hung["slug"]
        check("timeout_s defaults are respected", hung["timeout_s"] == 1)
        check("on_hang defaults to allow", hung["on_hang"] == "allow")
        check("may_change defaults to false", hung["may_change"] is False)

        entered = threading.Event()
        release = threading.Event()

        def sleeper(row, payload):
            entered.set()
            release.wait(30)      # far past the 1s deadline, and it never checks a clock
            return {"verdict": "block", "reason": "too late to matter"}

        dispatcher.set_hook_runner(sleeper)
        check("hooks_wired is true once a runner exists", dispatcher.hooks_wired() is True)

        t0 = time.monotonic()
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        waited = time.monotonic() - t0
        check("a hook that sleeps past its deadline still answers", v.verdict == "allow", v.as_dict())
        check("…and it answered inside the window, not after the hook woke up",
              waited < 5.0, f"{waited:.2f}s")
        check("…marked as a timeout, because allowed is not the same as fine", v.timed_out is True)
        check("…naming the hook that hung", v.hook == slug, v.hook)
        check("the sleeping body was actually entered", entered.is_set())
        check("one strike recorded", trigger_state.get(slug).get("hook_strikes") == 1,
              trigger_state.get(slug))
        check("one strike does not pause it", not trigger_state.get(slug).get("paused_reason"))

        print("\non_hang: block inverts the fallback")
        ext_hooks.update_hook(slug, {"on_hang": "block"}, writer=w, actor="test")
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("the same hang now blocks", v.verdict == "block", v.as_dict())
        check("…still recorded as a timeout, not as an answer", v.timed_out is True)
        check("…and the reason says the deadline fired", "timed out" in v.reason, v.reason)
        check("two strikes", trigger_state.get(slug).get("hook_strikes") == 2)

        print("\nthree consecutive timeouts auto-pause the hook")
        check("the strike limit is three", CFG.HOOK_STRIKES_MAX == 3)
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("three strikes", trigger_state.get(slug).get("hook_strikes") == 3)
        paused_reason = trigger_state.get(slug).get("paused_reason") or ""
        check("…and it paused itself", bool(paused_reason), trigger_state.get(slug))
        check("…with a reason that names the timeouts", "timed out" in paused_reason, paused_reason)
        check("the dispatch reported the pause", v.paused == [slug], v.paused)
        check("the pause is runtime state, never the vault file",
              "paused_reason" not in (vault / "extensions" / "triggers" / f"{slug}.yaml").read_text())

        t0 = time.monotonic()
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("a paused hook is not dispatched at all", v.hook == "" and v.verdict == "allow", v.as_dict())
        check("…so the caller is not held", (time.monotonic() - t0) < 0.5)

        release.set()

        print("\na verdict that arrives in time resets the streak")
        trigger_state.update(slug, paused_reason="")
        dispatcher.set_hook_runner(lambda row, payload: {"verdict": "allow"})
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("it answers allow", v.verdict == "allow" and v.timed_out is False, v.as_dict())
        check("strikes back to zero", trigger_state.get(slug).get("hook_strikes") == 0,
              trigger_state.get(slug))

        print("\nblock carries its reason, and a change needs may_change")
        dispatcher.set_hook_runner(
            lambda row, payload: {"verdict": "block", "reason": "the checklist has an unticked box"})
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("block wins", v.verdict == "block", v.as_dict())
        check("…verbatim, for the model to read",
              v.reason == "the checklist has an unticked box", v.reason)

        # The change lane's other three gates, and what `updated_input`
        # comes back as, are task 44's own test
        # (`test_extensions_hook_change.py`). Here: the opt-in only.
        bash = {"tool": "Bash", "input": {"command": "git commit --no-verify"}}
        dispatcher.set_hook_runner(
            lambda row, payload: {"verdict": "change", "reason": "dropped --no-verify",
                                  "change": {"command": "git commit"}})
        v = dispatcher.dispatch("tool.pre", dict(bash))
        check("a change from a hook that never opted in degrades to allow",
              v.verdict == "allow" and v.change is None, v.as_dict())
        ext_hooks.update_hook(slug, {"may_change": True}, writer=w, actor="test")
        v = dispatcher.dispatch("tool.pre", dict(bash))
        check("may_change: true lets it through",
              v.verdict == "change" and v.change == {"command": "git commit"}, v.as_dict())
        check("…and the merged payload is what the caller sends on",
              v.updated_input == {"command": "git commit"}, v.updated_input)

        print("\na hook body that raises is not a verdict")

        def boom(row, payload):
            raise RuntimeError("the script is not there")

        dispatcher.set_hook_runner(boom)
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("a raising hook fails open", v.verdict == "allow", v.as_dict())
        check("…and says what happened", "not there" in v.reason, v.reason)
        check("…and does not count as a timeout strike",
              trigger_state.get(slug).get("hook_strikes") == 0, trigger_state.get(slug))

        # ── the depth guard (§5.2) ───────────────────────────────────────
        print("\nre-entrancy is refused at dispatch, both halves")
        dispatcher.set_hook_runner(lambda row, payload: {"verdict": "block", "reason": "no"})

        os.environ["VORI_HOOK_DEPTH"] = "1"
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("a process spawned under a hook refuses at depth 1",
              v.verdict == "allow" and v.reentrant is True, v.as_dict())
        check("…and never ran the hook", v.hook == "", v.hook)
        del os.environ["VORI_HOOK_DEPTH"]
        check("the guard is off again", dispatcher.current_depth() == 0)

        inner: list[object] = []

        def reenters(row, payload):
            # A hook whose body starts a workflow: a THREAD in this
            # session, carrying no environment of its own. This is the
            # case the original design missed.
            inner.append(dispatcher.current_depth())
            box: list[object] = []
            t = threading.Thread(
                target=lambda: box.append(dispatcher.dispatch("tool.pre", {"tool": "Edit"})))
            t.start()
            t.join(10)
            inner.append(box[0] if box else None)
            return {"verdict": "allow"}

        dispatcher.set_hook_runner(reenters)
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("the hook body runs at depth 1", inner and inner[0] == 1, inner)
        nested = inner[1] if len(inner) > 1 else None
        check("a workflow-as-a-thread underneath it is refused",
              nested is not None and nested.reentrant is True, nested)
        check("…fail-open, never a block", nested is not None and nested.verdict == "allow", nested)
        check("the outer dispatch still answered", v.verdict == "allow", v.as_dict())
        check("depth is back to zero afterwards", dispatcher.current_depth() == 0)
        check("spawn_env carries the depth out to a real process",
              dispatcher.spawn_env(1) == {"VORI_HOOK_DEPTH": "1"}, dispatcher.spawn_env(1))

        # ── run records ──────────────────────────────────────────────────
        print("\nevery fire lands in the shared run history")
        from vori.extensions import runs

        history = runs.list_runs("trigger", slug, limit=50)
        check("runs recorded", len(history) >= 5, len(history))
        check("a hook run's outcome is 'answered', not filed or spawned",
              any(r["outcome"] == "answered" for r in history),
              [r["outcome"] for r in history])
        check("a timeout is recorded as an error with its verdict",
              any(r["outcome"] == "error" and r["verdict"] in ("allow", "block")
                  for r in history),
              [(r["outcome"], r["verdict"]) for r in history])
        check("the terminal row carries waited_ms",
              any(isinstance(r.get("waited_ms"), (int, float)) for r in history))

        # ── the query ────────────────────────────────────────────────────
        print("\next.hook_events serves the catalogue")
        from vori.state.registry import Registry

        reg = Registry()
        ext_hooks.register(reg)
        served = reg.run_query("ext.hook_events", {})
        check("the query returns the same six rows",
              [r["event"] for r in served["events"]] == list(dispatcher.EVENT_NAMES),
              served.get("events"))
        check("…with the default deadline", served["default_timeout_s"] == CFG.HOOK_TIMEOUT_S)
        check("…and the honest wired flag", served["hooks_wired"] is True)

        dispatcher.set_hook_runner(None)
        check("hooks_wired goes false with no runner", dispatcher.hooks_wired() is False)
        v = dispatcher.dispatch("tool.pre", {"tool": "Edit"})
        check("an unwired dispatcher allows rather than blocks", v.verdict == "allow", v.as_dict())

        dispatcher.shutdown()
        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
