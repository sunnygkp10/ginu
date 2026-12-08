#!/usr/bin/env python3
"""Every published setter seam gets filled — or it's on the allowlist.
The bug this guards: a module publishes `set_x()` / `register_x()` /
`install_x()` at module level so a parallel lane can fill it later without
an import cycle (`vori/triggers.py`'s four seams are the model case,
`vori/extensions/boot.py:_wire_trigger_seams`). The lane lands its half.
Nobody lands the call. The seam looks like a feature — it saves, it lists,
it validates — and does nothing, usually silently (a 20-line script found 39
such seams across `vori/`, and five of the audit's seven orphans were exactly
this shape). Nothing before this check ran that script in CI.

Method, same as the audit's:
  1. `ast`-walk every `.py` file under `vori/` for top-level `set_*` /
     `register_*` / `install_*` function definitions.
  2. `ast`-walk every `.py` file in the repo for `Call` nodes naming one of
     those functions (bare or attribute call), and separately for Load
     references to the same names that are not the func of a Call — a seam
     handed to something else to call later.
  3. A seam is WIRED if at least one such call OR handover lives in a file
     that is not a test, a fixture, or the seam's own defining module's
     docstring/`__all__` (neither of those is an `ast` node naming
     anything, so they are excluded by construction, not by a special
     case).
  4. Anything left unwired must be on the ALLOWLIST below, each entry
     carrying a one-line reason. An unlisted unwired seam fails the check;
     a listed one with no reason also fails it — the allowlist is not a
     silencer, it is a paper trail.

Run:  .venv/bin/python scripts/test_seams_wired.py
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: Top-level directories that are not this codebase. A seam is only wired
#: by code we wrote.
NOT_OUR_CODE = {".git", ".venv", "venv", "node_modules", "dist", "build",
                ".vori", "site-packages"}

#: Seams that are deliberately unfilled today. Key is
#: "dotted.module.qualname", value is the one-line reason a human wrote
#: down when they chose not to fix it. An empty reason fails the check —
#: that is the point, it forces the sentence to exist.
ALLOWLIST: dict[str, str] = {
    # `vori.hooks.set_hook_runner` and `vori.hooks.set_say` — the audit's
    # finding #1 — were here until they were wired from
    # `vori/extensions/boot.py:_wire_hook_seams`. `_run_hook` runs a hook's
    # own `action` through `trigger_action.run_action`, the same execution
    # path `_run_trigger_action` already uses for a plain trigger, and
    # turns the result into a verdict instead of an `{outcome, ref, detail}`
    # triple. Left off this table on purpose now that both are filled.
    "vori.extensions.workflow_runner.register_step_runner":
        "unwired, repair tracked: six of the "
        "ten workflow step kinds are implemented and merged but have no "
        "execution runner registered, and the failure message misreports "
        "them as not built.",
    "vori.extensions.workflow_failure.set_sleeper":
        "unwired, repair tracked: "
        "workflow_failure.register() is never called, so retry and "
        "backoff are inert; this is its sibling seam, also test-only.",
    "vori.extensions.ask_slot.set_renderer":
        "unwired, repair tracked: checkpoint "
        "questions are recorded but never drawn to the scratchpad.",
    "vori.extensions.ask_slot.set_announcer":
        "unwired, repair tracked: checkpoint "
        "questions are recorded but never spoken.",
    "vori.extensions.integrations.register_scratchpad":
        "deliberately optional — 'Checked and "
        "cleared': an unset scratchpad integration is a session with no "
        "screen attached, which is documented as legitimate, not an error.",
    # The one below is one this checker
    # found. Flagged here rather than fixed
    # because the repair belongs to whoever owns workflow steps, not to
    # the script that found the gap. The user: this needs a real decision
    # (fix or intentionally-skip), not just a green build.
    #
    # `set_step_effects` and `set_trigger_arming` (the same finding,
    # `workflow_runner.py`'s sibling seams) are wired from
    # `boot.py:_wire_workflow_stop_seams`, so they are off this table.
    "vori.extensions.workflow_validate.set_enabled":
        "NEW FINDING (2026-09-13, this checker, not in the audit) — "
        "its own docstring calls this 'the named verb' for `ext workflow "
        "enable|disable`, but workflow_verbs.WorkflowVerbs.enable/disable "
        "call workflows.update_workflow directly and never reach this "
        "function; only tests call it. "
        "READ DONE, and the safety half is settled: this is "
        "NOT a hole. set_enabled's own docstring says the gate is not in "
        "it — it is workflows._gate, on the write path it delegates to — "
        "and _gate is called from both workflows.py:558 (create) and :607 "
        "(update), so workflow_verbs.enable reaching update_workflow "
        "directly gets the identical validation. Nothing can be enabled "
        "broken by either route. What is left is a naming question, not a "
        "correctness one: set_enabled is a redundant wrapper that only "
        "tests call. USER'S CHOICE, one line either way — delete it and "
        "point its tests at update_workflow, or route "
        "workflow_verbs.enable/disable through it so the function the "
        "docstring calls 'the named verb' actually is one. Second is the "
        "better shape; neither is urgent.",
}

#: Prefixes a top-level function name has to start with to count as a
#: published seam at all. Order matters for nothing; membership does.
SEAM_PREFIXES = ("set_", "register_", "install_")


def dotted_module(path: pathlib.Path) -> str:
    return ".".join(path.relative_to(ROOT).with_suffix("").parts)


def is_test_like(path: pathlib.Path) -> bool:
    """A file whose calls don't count as wiring: a test, a fixture, or
    scaffolding for either. Filling a seam only from here is exactly the
    failure shape this check exists to catch, not proof it is wired."""
    rel = path.relative_to(ROOT)
    parts = rel.parts
    name = rel.name
    if name.startswith("test_") or name == "conftest.py":
        return True
    if name.endswith("_fixture.py") or name.endswith("_fixtures.py"):
        return True
    if "fixtures" in parts or "fixture" in parts or "tests" in parts:
        return True
    return False


def find_seams(vori_dir: pathlib.Path) -> list[tuple[str, str, int]]:
    """[(dotted module, function name, line)] for every top-level
    set_*/register_*/install_* function under vori_dir. Top-level only —
    a method with this name is a different, narrower claim than a
    module publishing a seam for another module to fill."""
    seams = []
    for path in sorted(vori_dir.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        mod = dotted_module(path)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith(SEAM_PREFIXES):
                    seams.append((mod, node.name, node.lineno))
    return seams


def find_call_sites(
    repo_root: pathlib.Path,
) -> tuple[dict[str, list[pathlib.Path]], dict[str, list[pathlib.Path]]]:
    """Two maps of name -> files: the seams that are CALLED, and the seams
    that are HANDED OVER.

    A docstring mention or an __all__ entry is a string, never an ast node
    naming anything, so neither can appear in either map — that exclusion
    needs no special case.

    The second map exists because a seam can be filled without ever being
    called at the fill site. `statistics_sender` takes
    `installation.install_id` as a constructor default and calls it later
    through `self._get_install_id`; the name appears in a Load context, not
    as the func of a Call. Counting calls alone reported that seam as never
    filled, which was the first thing this checker ever got wrong. An
    import does not produce a Name node (it is an ast.alias), so this
    cannot be satisfied by an unused import either."""
    calls: dict[str, list[pathlib.Path]] = {}
    handoffs: dict[str, list[pathlib.Path]] = {}
    for path in repo_root.rglob("*.py"):
        parts = path.relative_to(repo_root).parts
        # Vendored code is not this repo. Without this, a same-named
        # function anywhere in site-packages counts as filling our seam —
        # torch ships its own `set_enabled`, which is exactly how this was
        # found. The call-site scan had the same hole from the start.
        if parts and parts[0] in NOT_OUR_CODE:
            continue
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        called: set[str] = set()
        referenced: set[str] = set()
        call_funcs: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                call_funcs.add(id(fn))
                if isinstance(fn, ast.Name):
                    called.add(fn.id)
                elif isinstance(fn, ast.Attribute):
                    called.add(fn.attr)
        for node in ast.walk(tree):
            if id(node) in call_funcs:
                continue
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                referenced.add(node.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                referenced.add(node.attr)
        for name in called:
            calls.setdefault(name, []).append(path)
        for name in referenced - called:
            handoffs.setdefault(name, []).append(path)
    return calls, handoffs


def main() -> int:
    vori_dir = ROOT / "vori"
    seams = find_seams(vori_dir)
    call_sites, handoff_sites = find_call_sites(ROOT)

    print(f"found {len(seams)} top-level set_*/register_*/install_* "
          f"seam(s) under vori/\n")

    bad_allowlist: list[str] = []
    for key, reason in ALLOWLIST.items():
        if not reason or not reason.strip():
            bad_allowlist.append(key)

    unwired_unlisted: list[tuple[str, str, int]] = []
    ok = 0
    for mod, name, lineno in seams:
        key = f"{mod}.{name}"
        non_test_callers = [
            p for p in call_sites.get(name, []) if not is_test_like(p)
        ]
        non_test_handoffs = [
            p for p in handoff_sites.get(name, []) if not is_test_like(p)
        ]
        # A seam filled by handing the function to something that calls it
        # later is filled. The two are reported apart so the paper trail
        # still says which shape it is.
        fillers = non_test_callers or non_test_handoffs
        if fillers:
            ok += 1
            how = "called from" if non_test_callers else "passed as a dependency in"
            print(f"  ok    {key} ({mod.replace('.', '/')}.py:{lineno}) — "
                  f"{how} {fillers[0].relative_to(ROOT)}"
                  + (f" (+{len(fillers) - 1} more)"
                     if len(fillers) > 1 else ""))
            continue
        if key in ALLOWLIST:
            print(f"  skip  {key} ({mod.replace('.', '/')}.py:{lineno}) — "
                  f"allowlisted: {ALLOWLIST[key]}")
            continue
        unwired_unlisted.append((mod, name, lineno))
        print(f"  FAIL  {key} ({mod.replace('.', '/')}.py:{lineno}) — "
              f"no non-test caller and no non-test handover anywhere in "
              f"the repo")

    print()
    if bad_allowlist:
        print("FAIL — allowlist entries with no reason:")
        for key in bad_allowlist:
            print(f"    {key}")
        print("  every ALLOWLIST entry needs a one-line reason; an empty "
              "one is a failure by design.")

    if unwired_unlisted:
        print(f"FAIL — {len(unwired_unlisted)} seam(s) published and never "
              f"filled, and not on the allowlist:")
        for mod, name, lineno in unwired_unlisted:
            print(f"    {mod}.{name}  ({mod.replace('.', '/')}.py:{lineno})")
        print("\n  Either land the caller that fills the seam, or add it "
              "to ALLOWLIST in this file with a one-line reason it is "
              "deliberately unfilled.")

    total = len(seams)
    allowlisted = total - ok - len(unwired_unlisted)
    print(f"\n{ok} wired, {allowlisted} allowlisted, "
          f"{len(unwired_unlisted)} FAILED, out of {total} seam(s)")
    return 1 if (unwired_unlisted or bad_allowlist) else 0


if __name__ == "__main__":
    sys.exit(main())
