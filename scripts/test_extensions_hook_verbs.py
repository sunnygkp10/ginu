#!/usr/bin/env python3
"""extensions/46 — `ext hook` verbs (`vori/extensions/hook_verbs.py`,
`vori/extensions/verbs.py`, Extensions design §3.4.5, implementation task 46
`hookui`).

Guards, the task's own list first:
  - `ext hook create|edit|delete|enable|disable|list` round-trip through
    `on_ext`, the same socket shape `_trigger_action` already answers to
  - `on_ext` refuses a hook write cleanly before a writer is registered
  - `list` only ever returns hooks, never the four watch-source triggers
    sitting in the same file (`hooks.py`'s `list_hooks` filters by
    `trigger_source.kind`)
  - a hook created through this door is a real trigger row: it shows up in
    `triggers.list_triggers()` with `mode: "hook"`, and the Triggers
    façade (`ext.view()`'s `extensions.triggers`) carries `on_hang` and
    `may_change` through for the frontend's detail modal
  - a save-time refusal (an unknown event) reaches the caller as `invalid`,
    not a crash — `hooks.py`'s validator, exercised through this door

Run:  python scripts/test_extensions_hook_verbs.py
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


LINT_HOOK = {
    "name": "Lint Before Edits",
    "use_when": "checks a command against the house rules before it runs",
    "event": "tool.pre",
    "timeout_s": 5,
    "action": {"kind": "call", "verb": "ext skill check", "args": {}},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import hooks as ext_hooks
        from vori.extensions import index as ext_index
        from vori.extensions import triggers
        from vori.extensions import verbs as ext_verbs
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # ── on_ext refuses before a writer is registered ──────────────────
        print("on_ext refuses a hook write before a writer is registered")
        reply = ext_verbs.on_ext({"action": "hook-create",
                                  "fields": dict(LINT_HOOK)})
        check("it fails cleanly", reply.get("ok") is False, reply)
        check("naming the reason", "writer" in reply.get("error", ""), reply)

        # ── wire it, the way vori/session.py does at boot ────────────────
        reg = Registry()
        ext_verbs.register(reg, writer=w)
        triggers.register()
        check("the grammar names the hook verb",
              "hook" in ext_index._VERBS and "create" in ext_index._VERBS["hook"],  # noqa: SLF001
              ext_index._VERBS.get("hook"))

        # ── ext hook create|edit|delete|enable|disable|list, round-trip ──
        print("\next hook create|edit|delete|enable|disable|list, through on_ext")
        reply = ext_verbs.on_ext({"action": "hook-create", "fields": dict(LINT_HOOK)})
        check("create succeeds", reply.get("ok") is True, reply)
        slug = reply["item"]["slug"]
        check("slug derived", slug == "lint-before-edits", slug)
        check("it reports its event back", reply["item"]["event"] == "tool.pre", reply["item"])
        check("on_hang defaults to allow", reply["item"]["on_hang"] == "allow", reply["item"])
        check("may_change defaults false", reply["item"]["may_change"] is False, reply["item"])

        reply = ext_verbs.on_ext({"action": "hook-list"})
        check("list succeeds", reply.get("ok") is True, reply)
        check("the new hook is in it",
              any(i["slug"] == slug for i in reply["items"]), reply["items"])

        reply = ext_verbs.on_ext({"action": "hook-edit", "slug": slug,
                                  "patch": {"may_change": True}})
        check("edit succeeds", reply.get("ok") is True, reply)
        check("edit persisted", reply["item"]["may_change"] is True, reply["item"])

        reply = ext_verbs.on_ext({"action": "hook-disable", "slug": slug})
        check("disable succeeds", reply.get("ok") is True and reply["item"]["enabled"] is False, reply)

        reply = ext_verbs.on_ext({"action": "hook-enable", "slug": slug})
        check("enable succeeds", reply.get("ok") is True and reply["item"]["enabled"] is True, reply)

        # ── it is a real trigger row, mode "hook", facade carries the two ──
        print("\na hook created this way is a real trigger row")
        row = triggers.get_trigger(slug)
        check("mode is hook", row is not None and row["mode"] == "hook", row)
        check("trigger_source.kind is hook",
              row is not None and row["trigger_source"]["kind"] == "hook", row)

        facade = triggers.view()["extensions"]["triggers"]
        facade_row = next((r for r in facade if r["slug"] == slug), None)
        check("the façade carries the hook facts through",
              facade_row is not None and facade_row["may_change"] is True
              and facade_row["on_hang"] == "allow", facade_row)

        # ── list never leaks a watch-source trigger in ────────────────────
        print("\next hook list never returns a watch-source trigger")
        watch = triggers.create_trigger({
            "name": "Watch Something",
            "trigger_source": {"kind": "schedule", "interval_s": 3600},
            "action": {"kind": "task", "agent": "janitor", "brief": "check"},
        }, writer=w, actor="test")
        reply = ext_verbs.on_ext({"action": "hook-list"})
        check("the watch trigger is not in the hook list",
              not any(i["slug"] == watch["slug"] for i in reply["items"]), reply["items"])

        # ── delete, and a bad event is refused cleanly ────────────────────
        print("\next hook delete, and a save-time refusal")
        reply = ext_verbs.on_ext({"action": "hook-delete", "slug": slug})
        check("delete succeeds", reply.get("ok") is True, reply)
        check("really gone", ext_hooks.get_hook(slug) is None)

        reply = ext_verbs.on_ext({"action": "hook-create", "fields": {
            "name": "Bad Event", "event": "not.a.real.event",
            "action": {"kind": "call", "verb": "ext skill check", "args": {}},
        }})
        check("an unknown event is refused, not crashed",
              reply.get("ok") is False and reply.get("code") == "invalid", reply)

        reply = ext_verbs.on_ext({"action": "hook-edit", "slug": "no-such-hook",
                                  "patch": {"may_change": True}})
        check("editing a missing hook is a clean not_found",
              reply.get("ok") is False and reply.get("code") == "not_found", reply)

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
