#!/usr/bin/env python3
"""`{{…}}` reference checking (`workflow_data.check_workflow`) is part of
the validation pass: refused at switch-on and at every start, with nothing
written for a refused start. Also: the two real vault definitions
(catalogue-rebuild, design-build) still pass the full pass when the vault
copy is present (read-only; skipped otherwise).

Run:  python scripts/test_workflow_reference_check.py
"""
from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    real_vault = os.path.expanduser("~/.vori/vault/extensions/workflows")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        import test_extensions_workflow_runner as t
        from vori.extensions import boot, workflow_runner as wf
        from vori.extensions import workflow_validate as v
        from vori.state.registry import HandlerError

        boot._register_step_kinds()

        def notify(sid, msg, nxt=None):
            s = {"id": sid, "kind": "notify", "message": msg}
            if nxt:
                s["next"] = nxt
            return s

        bad = {"slug": "badref", "name": "badref", "start": "a",
               "steps": [notify("a", "got {{steps.nosuch.why}}")]}
        good = {"slug": "goodref", "name": "goodref", "start": "a",
                "steps": [notify("a", "hello", "b"),
                          notify("b", "after {{steps.a.text}}")]}

        print("\nthe validation pass")
        r = v.validate(bad)
        check("a reference to a step that does not exist is a problem",
              any("nosuch" in p for p in r.problems), r.problems)
        check("a good reference is not", v.validate(good).problems == [],
              v.validate(good).problems)

        print("\nswitch-on")
        try:
            v.check_enable(dict(bad))
            err = ""
        except HandlerError as e:
            err = str(e)
        check("check_enable refuses the bad reference, naming it", "nosuch" in err, err)

        print("\nevery start")
        t.write_workflow("badref", start="a", steps=bad["steps"])
        r2 = wf.WorkflowRunner(pool=t.FakePool(), outbound=t.FakeOutbound(), now=t.FakeClock())
        try:
            r2.begin("badref")
            err = ""
        except ValueError as e:
            err = str(e)
        check("begin refuses a start with a broken reference", "nosuch" in err, err)
        check("…and wrote no run file",
              not wf.runs_dir().is_dir() or not list(wf.runs_dir().glob("badref@*.json")))

        print("\nthe real vault definitions")
        if not os.path.isdir(real_vault):
            print("  (vault copy absent — skipped)")
        else:
            import yaml
            defs = {}
            for f in os.listdir(real_vault):
                if f.endswith(".yaml"):
                    with open(os.path.join(real_vault, f)) as fh:
                        e = yaml.safe_load(fh)
                    defs[e["slug"]] = e
            for slug in ("catalogue-rebuild", "design-build"):
                if slug not in defs:
                    continue
                rep = v.validate(defs[slug], loader=defs.get)
                check(f"{slug} passes the full pass, references included",
                      rep.problems == [], rep.problems)

    print("\nFAILED" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
