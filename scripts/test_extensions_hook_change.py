#!/usr/bin/env python3
"""extensions/44 — the `change` verdict and its four gates (`vori/hooks.py`,
`vori/extensions/install.py`, `vori/extensions/runs.py`; Extensions design
§3.4.5 rule 2, the extension decisions §8, task 44 `hookchange`).

`change` is a deliberate, narrow reversal of what
`vori/cli_bridge.py:respond_permission` used to state flatly: that vori
never rewrites a command behind the model's back. The reversal is only
acceptable while all four gates hold, so every one of them is a guard here
and none of them is optional:

  1. **opt-in per hook** — `may_change: true` on the definition, and
     nothing else grants it
  2. **said aloud every time it fires** — twice for two firings, never
     deduplicated, and never said for a rewrite a later `block` overruled
  3. **diffed before/after into the run record** — task 38's format, on the
     terminal row, readable back through `ext.runs`
  4. **stripped by `clamp()` from anything that arrived in a pack** — the
     same hook, exported and re-installed, comes back with `may_change`
     false and the clamp said out loud in the receipt

Plus the shape the caller actually consumes: `updated_input` is the merged
payload, ready for `respond_permission(..., updated_input=…)`, and a
`change` that cannot be carried out degrades to `allow` rather than being
handed on as a promise.

Run:  python scripts/test_extensions_hook_change.py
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


SPOKEN: list[str] = []


def say(text: str, tag: str = "") -> None:
    SPOKEN.append(text)


HOOK = {
    "name": "House rules",
    "use_when": "checks a command against the house rules before it runs",
    "event": "tool.pre",
    "timeout_s": 2,
    "action": {"kind": "call", "verb": "ext skill check", "args": {}},
}

PUSH = {"tool": "Bash", "input": {"command": "git push", "timeout": 5}}


def rewriter(command: str = "git push --no-verify", **extra):
    def run(row, payload):
        return {"verdict": "change", "reason": "the house rule wants --no-verify",
                "change": {"command": command, **extra}}
    return run


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_HOOK_DEPTH", None)

        from vori import hooks as dispatcher
        from vori.extensions import hooks as ext_hooks
        from vori.extensions import index as ext_index
        from vori.extensions import install
        from vori.extensions import packs
        from vori.extensions import runs
        from vori.extensions import triggers
        from vori.state.registry import HandlerError
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        ext_hooks.register()
        dispatcher.set_say(say)

        hook = ext_hooks.create_hook({**HOOK, "may_change": True},
                                     writer=w, actor="test")
        slug = hook["slug"]
        check("the hook was authored here, with may_change on",
              hook["may_change"] is True, hook)

        # ── gate 1: the opt-in, and only the opt-in ──────────────────────
        print("gate 1 — opt-in per hook")
        dispatcher.set_hook_runner(rewriter())
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("a may_change hook's rewrite lands", v.verdict == "change", v.as_dict())

        ext_hooks.update_hook(slug, {"may_change": False}, writer=w, actor="test")
        v_off = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("with may_change off it degrades to allow",
              v_off.verdict == "allow", v_off.as_dict())
        check("…carrying nothing the caller could act on",
              v_off.change is None and v_off.updated_input is None, v_off.as_dict())
        check("…and says why, without pretending it was an objection",
              "not may_change" in v_off.reason and v_off.verdict != "block", v_off.reason)

        refused = ""
        try:
            triggers.update_trigger(slug, {"may_change": "yes"}, writer=w, actor="test")
        except HandlerError as e:
            refused = e.message
        check("a non-boolean may_change is refused at save time",
              "may_change" in refused, refused)

        # …and again at dispatch, from a definition that got there some
        # other way. Two independent checks on purpose: this is the gate
        # that all the others hang off.
        forged = dict(ext_hooks.get_hook(slug) or {})
        forged["may_change"] = "yes"
        dispatcher.set_hook_lister(lambda: [forged])
        v_truthy = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("a truthy non-True may_change does NOT grant it at dispatch",
              v_truthy.verdict == "allow", v_truthy.as_dict())
        dispatcher.set_hook_lister(ext_hooks.list_hooks)
        ext_hooks.update_hook(slug, {"may_change": True}, writer=w, actor="test")

        # ── the shape the caller consumes ────────────────────────────────
        print("\nupdated_input is what goes to respond_permission")
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("the patch is the hook's own words",
              v.change == {"command": "git push --no-verify"}, v.change)
        check("updated_input is the patch merged over the original",
              v.updated_input == {"command": "git push --no-verify", "timeout": 5},
              v.updated_input)
        check("…and the original payload was not mutated",
              PUSH["input"] == {"command": "git push", "timeout": 5}, PUSH)
        check("input_for() hands the gate the rewrite",
              dispatcher.input_for(v, PUSH["input"]) == v.updated_input,
              dispatcher.input_for(v, PUSH["input"]))
        check("…and the untouched original for any other verdict, never {}",
              dispatcher.input_for(dispatcher.Verdict(), PUSH["input"])
              == PUSH["input"], dispatcher.input_for(dispatcher.Verdict(), PUSH["input"]))

        dispatcher.set_hook_runner(rewriter(timeout=None))
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("a null in the patch removes the field, so a hook can strip a flag",
              v.updated_input == {"command": "git push --no-verify"}, v.updated_input)

        dispatcher.set_hook_runner(rewriter("git push", timeout=5))
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("a patch that changes nothing is not a change",
              v.verdict == "allow" and "already said" in v.reason, v.as_dict())

        dispatcher.set_hook_runner(
            lambda row, payload: {"verdict": "change", "change": {}})
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("an empty patch is not a change either",
              v.verdict == "allow", v.as_dict())

        dispatcher.set_hook_runner(rewriter())
        v = dispatcher.dispatch("tool.pre", {"tool": "Bash"})
        check("a tool.pre payload with no input has nothing to rewrite",
              v.verdict == "allow" and "no input" in v.reason.replace("carries ", ""),
              v.as_dict())

        # ── the rewrite lane is tool.pre's alone ─────────────────────────
        print("\nonly tool.pre has a seam that carries a rewritten payload")
        check("CHANGEABLE names exactly one event",
              dispatcher.CHANGEABLE == {"tool.pre": "input"}, dispatcher.CHANGEABLE)
        other = ext_hooks.create_hook(
            {**HOOK, "name": "Vault rule", "event": "vault.pre_write",
             "timeout_s": 2, "may_change": True}, writer=w, actor="test")
        v = dispatcher.dispatch("vault.pre_write", {"input": {"path": "a.md"}})
        check("a change on vault.pre_write degrades to allow",
              v.verdict == "allow" and "nothing a hook may rewrite" in v.reason,
              v.as_dict())
        ext_hooks.delete_hook(other["slug"], writer=w, actor="test")

        # ── gate 2: said aloud, every single firing ──────────────────────
        print("\ngate 2 — said aloud every time it fires")
        SPOKEN.clear()
        dispatcher.set_hook_runner(rewriter())
        dispatcher.dispatch("tool.pre", dict(PUSH))
        check("one firing, one sentence", len(SPOKEN) == 1, SPOKEN)
        said = SPOKEN[0] if SPOKEN else ""
        check("…naming the hook", "House rules" in said, said)
        check("…and carrying the before and the after",
              "git push" in said and "--no-verify" in said, said)
        dispatcher.dispatch("tool.pre", dict(PUSH))
        dispatcher.dispatch("tool.pre", dict(PUSH))
        check("three firings, three sentences — never deduplicated",
              len(SPOKEN) == 3, SPOKEN)

        long_cmd = "git push " + ("--flag " * 60)
        SPOKEN.clear()
        dispatcher.set_hook_runner(rewriter(long_cmd))
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("a rewrite too long to read out names the field instead",
              len(SPOKEN) == 1 and "command" in SPOKEN[0]
              and "run record" in SPOKEN[0], SPOKEN)
        check("…and the recorded value is capped, not the whole command line",
              all(len(d["after"]) <= 320 for d in (v.change_diff or [])),
              v.change_diff)

        # ── gate 3: diffed into the run record ───────────────────────────
        print("\ngate 3 — diffed before/after into the run record")
        SPOKEN.clear()
        dispatcher.set_hook_runner(rewriter("git push --dry-run"))
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        # By content, not by "newest": two runs can land in the same
        # millisecond and `run_id` has nothing finer to order them by.
        latest = next(r for r in runs.list_runs("trigger", slug, limit=50)
                      if "--dry-run" in str(r.get("change")))
        check("the run's verdict is change", latest["verdict"] == "change", latest)
        check("…and the summary row carries the diff",
              isinstance(latest.get("change"), list) and latest["change"], latest)
        diff = latest["change"][0]
        check("…as before/after on the field that moved",
              diff["field"] == "command" and "git push" in diff["before"]
              and "--dry-run" in diff["after"], diff)
        full = runs.get_run("trigger", slug, latest["run_id"])
        finished = [e for e in full["events"] if e["event"] == "run_finished"][0]
        check("the diff is on the terminal event, next to the verdict",
              finished.get("change") == latest["change"], finished)
        check("a non-change run leaves the field unset",
              all(r.get("change") is None
                  for r in runs.list_runs("trigger", slug, limit=50)
                  if r.get("verdict") != "change"),
              [(r["verdict"], r.get("change")) for r in runs.list_runs("trigger", slug, limit=50)])
        check("the diff renders strings with quotes, so a whitespace-only "
              "rewrite is still visible",
              diff["before"].startswith("'"), diff)

        # ── a rewrite a later block overruled never happened ─────────────
        print("\na rewrite that was overruled is not announced")
        blocker = ext_hooks.create_hook(
            {**HOOK, "name": "Checklist", "timeout_s": 2}, writer=w, actor="test")

        def by_slug(row, payload):
            if row.get("slug") == blocker["slug"]:
                return {"verdict": "block", "reason": "the checklist has an unticked box"}
            return rewriter()(row, payload)

        SPOKEN.clear()
        dispatcher.set_hook_runner(by_slug)
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("block wins over change", v.verdict == "block", v.as_dict())
        check("…and nothing was said about a rewrite that did not happen",
              SPOKEN == [], SPOKEN)
        check("…the change hook's own run still records what it wanted",
              any(r.get("verdict") == "change"
                  for r in runs.list_runs("trigger", slug, limit=3)),
              [r.get("verdict") for r in runs.list_runs("trigger", slug, limit=3)])

        # ── two rewrites of one call do not compose ──────────────────────
        print("\ntwo rewrites of the same call do not compose")
        ext_hooks.update_hook(blocker["slug"], {"may_change": True}, writer=w, actor="test")

        def both_change(row, payload):
            if row.get("slug") == blocker["slug"]:
                return {"verdict": "change", "change": {"command": "git push --force"}}
            return rewriter()(row, payload)

        order = [h["slug"] for h in ext_hooks.list_hooks()]
        first, second = order[0], order[1]
        wanted = {slug: "git push --no-verify", blocker["slug"]: "git push --force"}
        SPOKEN.clear()
        dispatcher.set_hook_runner(both_change)
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("the first hook's rewrite is the one applied",
              v.updated_input == {"command": wanted[first], "timeout": 5},
              v.updated_input)
        check("…they did not stack",
              wanted[second] not in str(v.updated_input), v.updated_input)
        check("…and exactly one sentence was said", len(SPOKEN) == 1, SPOKEN)
        loser_run = runs.get_run("trigger", second,
                                 runs.list_runs("trigger", second, limit=1)[0]["run_id"])
        step = [e for e in loser_run["events"] if e["event"].startswith("step_")][0]
        check("the one that lost says 'not applied' in its own run record",
              "not applied" in str(step.get("condition_detail")), step)
        check("…and its diff is recorded anyway, so what it wanted is readable",
              bool(loser_run.get("change")), loser_run.get("change"))
        ext_hooks.delete_hook(blocker["slug"], writer=w, actor="test")

        # ── gate 4: stripped from anything that arrived in a pack ────────
        print("\ngate 4 — a pack cannot bring may_change with it")
        text = (vault / "extensions" / "triggers" / f"{slug}.yaml").read_text(encoding="utf-8")
        check("the authored file really does say may_change: true",
              "may_change: true" in text, text[:400])

        item = install.Item.from_text("trigger", text, fmt="yaml")
        clamped, changes = install.clamp(item)
        check("clamp() strips it", clamped.env["may_change"] is False,
              clamped.env.get("may_change"))
        check("…and says so out loud, in the user's words not a field name",
              len(changes) == 1 and "rewrite tool calls" in changes[0], changes)
        check("…without mutating the original item", item.env["may_change"] is True)
        check("…and it does not depend on the baseline, which is empty",
              install.baseline() == {}, install.baseline())

        already_off = install.Item.from_text(
            "trigger", text.replace("may_change: true", "may_change: false"), fmt="yaml")
        _kept, none_changed = install.clamp(already_off)
        check("a trigger that never asked for it is left alone",
              none_changed == [], none_changed)

        ext_hooks.delete_hook(slug, writer=w, actor="test")
        doc = {"format": install.PACK_FORMAT, "schema_version": 1,
               "name": "Someone's Kit", "slug": "someones-kit", "description": "",
               "exported_at": "2026-09-07T10:00:00Z", "source": "", "requires": [],
               "items": [{"kind": "trigger", "slug": slug, "format": "yaml",
                          "body": text}]}
        receipt = packs.install_pack(doc, writer=w, actor="test")
        check("the pack installed", len(receipt.items) == 1,
              [(i.kind, i.slug, i.outcome) for i in receipt.items])
        check("the receipt says what was clamped",
              any("may_change" in c for c in receipt.clamps), receipt.clamps)

        installed = ext_hooks.get_hook(slug)
        check("the installed hook reads may_change: false",
              installed is not None and installed["may_change"] is False, installed)
        on_disk = (vault / "extensions" / "triggers" / f"{slug}.yaml").read_text(encoding="utf-8")
        check("…on disk, not just in the reader's defaults",
              "may_change: false" in on_disk, on_disk[:400])

        SPOKEN.clear()
        dispatcher.set_hook_runner(rewriter())
        v = dispatcher.dispatch("tool.pre", dict(PUSH))
        check("and so an installed pack's hook cannot rewrite a command",
              v.verdict == "allow" and v.updated_input is None, v.as_dict())
        check("…silently or otherwise", SPOKEN == [], SPOKEN)

        dispatcher.set_hook_runner(None)
        dispatcher.set_say(None)
        dispatcher.shutdown()
        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
