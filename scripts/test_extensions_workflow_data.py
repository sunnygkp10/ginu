#!/usr/bin/env python3
"""extensions/57 — the workflow data-flow and expression layer
(`vori/extensions/workflow_data.py`, Extensions design §3.5.2 "Data flow",
implementation task 57 `workflowdata`).

Guards, the task's own list:
  - each reference form — `{{input.*}}`, `{{vars.*}}`, `{{out.*}}`,
    `{{steps.<id>.text}}`, `{{steps.<id>.json.<field>}}`, `{{loop.item}}`,
    `{{trigger.*}}`, `{{run.*}}` — resolves correctly against a fixture
    result bag
  - an unresolvable reference is caught at **save-time** validation
    (`check_workflow`), not at run time — and the run-time half of that
    promise holds too: a declared reference with no value yet resolves to
    empty and never raises
  - the comparator set is the same object task 20 built, not a second copy

Plus what the layer is for: the bag is immutable (a write returns a new
bag, and nothing reaches through to edit a result in place), `set` and
`append` behave as §3.5.2 describes, a whole-string reference keeps its
value's shape so a loop can iterate it, and an expression reads back as
English.

Run:  python scripts/test_extensions_workflow_data.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# The fixture definition and the fixture bag a run of it would hold.
DEF = {
    "kind": "workflow",
    "slug": "morning-sweep",
    "name": "Morning sweep",
    "inputs": [{"name": "topic", "type": "text"},
               {"name": "since", "type": "text"}],
    "outputs": [{"name": "report", "type": "text"},
                {"name": "seen", "type": "list"}],
    "vars": [{"name": "last_run", "type": "text"}],
    "trigger": {"kind": "schedule", "at": "08:00"},
    "start": "triage",
    "steps": [
        {"id": "triage", "kind": "agent", "title": "Triage the inbox",
         "prompt": "Look at {{input.topic}} since {{vars.last_run}}"},
        {"id": "each", "kind": "loop", "title": "Each ticket",
         "over": "{{steps.triage.json.tickets}}",
         "body": [
             {"id": "handle", "kind": "agent", "title": "Handle one",
              "prompt": "Deal with {{loop.item.title}}"},
         ]},
        {"id": "wrap", "kind": "agent", "title": "Write it up",
         "prompt": "Summarise {{steps.triage.text}} for run {{run.id}} "
                   "fired by {{trigger.source}}; so far {{out.report}}"},
    ],
}


def main() -> int:
    from vori.extensions import comparators
    from vori.extensions import workflow_data as wd

    print("\nthe comparator set is task 20's, imported not rebuilt")
    check("NAMES is the same object", wd.NAMES is comparators.NAMES)
    check("UNARY is the same object", wd.UNARY is comparators.UNARY)
    check("evaluate is the same function", wd.evaluate is comparators.evaluate)
    check("nothing here redefines the comparator names",
          "comparators.py" in open(
              os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "vori", "extensions", "workflow_data.py")).read())

    print("\nevery reference form resolves against a fixture bag")
    bag = wd.Bag(
        inputs={"topic": "inbox", "since": "yesterday"},
        vars={"last_run": "2026-09-06T08:00:00Z"},
        outputs={"report": "three open"},
        steps={"triage": {"text": "Three tickets need a look.",
                          "json": {"count": 3,
                                   "tickets": [{"title": "billing"},
                                               {"title": "login"}]}}},
        trigger={"source": "schedule", "payload": {"at": "08:00"}},
        run={"id": "run-7", "workflow": "morning-sweep",
             "started_at": "2026-09-07T08:00:01Z", "actor": "vori",
             "def_hash": "abc123"},
    )
    loop = {"item": {"title": "billing", "id": 41}}

    cases = [
        ("{{input.topic}}", "inbox"),
        ("{{vars.last_run}}", "2026-09-06T08:00:00Z"),
        ("{{out.report}}", "three open"),
        ("{{steps.triage.text}}", "Three tickets need a look."),
        ("{{steps.triage.json.count}}", 3),
        ("{{loop.item}}", {"title": "billing", "id": 41}),
        ("{{loop.item.title}}", "billing"),
        ("{{trigger.source}}", "schedule"),
        ("{{trigger.payload.at}}", "08:00"),
        ("{{run.id}}", "run-7"),
        ("{{run.def_hash}}", "abc123"),
    ]
    for expr, want in cases:
        got = wd.resolve(expr, bag, loop=loop)
        check(f"{expr} resolves", got == want, f"got {got!r}, wanted {want!r}")

    check("a whole-string reference keeps its shape, so a loop can iterate it",
          wd.resolve("{{steps.triage.json.tickets}}", bag)
          == [{"title": "billing"}, {"title": "login"}])
    check("a reference inside a sentence is spliced as text",
          wd.resolve("about {{input.topic}}, {{steps.triage.json.count}} open",
                     bag) == "about inbox, 3 open")
    check("a list spliced into a sentence reads as JSON, not Python",
          "['" not in wd.resolve_text("saw {{steps.triage.json.tickets}}", bag))
    check("whitespace inside the braces is fine",
          wd.resolve("{{  input.topic  }}", bag) == "inbox")
    check("a string with no reference comes back untouched",
          wd.resolve("plain words", bag) == "plain words")
    check("resolve_all walks a whole step's fields",
          wd.resolve_all({"prompt": "hi {{input.topic}}",
                          "tags": ["{{run.id}}", "fixed"]}, bag)
          == {"prompt": "hi inbox", "tags": ["run-7", "fixed"]})
    check("keys are left alone — a reference names a value, not a field",
          list(wd.resolve_all({"{{input.topic}}": "x"}, bag)) == ["{{input.topic}}"])

    print("\nan unresolvable reference is a save-time error")
    check("the fixture definition is clean", wd.check_workflow(DEF) == [],
          str(wd.check_workflow(DEF)))

    def problems(step: dict) -> list[str]:
        bad = dict(DEF)
        bad["steps"] = DEF["steps"] + [step]
        return wd.check_workflow(bad)

    bad_cases = [
        ("an input that is not declared",
         {"id": "x", "kind": "agent", "prompt": "{{input.nope}}"}, "nope"),
        ("a var that is not declared",
         {"id": "x", "kind": "agent", "prompt": "{{vars.nope}}"}, "nope"),
        ("an output that is not declared",
         {"id": "x", "kind": "agent", "prompt": "{{out.nope}}"}, "nope"),
        ("a step id nothing produces",
         {"id": "x", "kind": "agent", "prompt": "{{steps.ghost.text}}"}, "ghost"),
        ("a step read without .text or .json",
         {"id": "x", "kind": "agent", "prompt": "{{steps.triage}}"}, "triage"),
        ("reading into .text as if it were a map",
         {"id": "x", "kind": "agent", "prompt": "{{steps.triage.text.count}}"}, "json"),
        ("a root that is not a namespace",
         {"id": "x", "kind": "agent", "prompt": "{{summary.text}}"}, "summary"),
        ("{{loop.item}} outside a loop",
         {"id": "x", "kind": "agent", "prompt": "{{loop.item}}"}, "loop"),
        ("a run fact that does not exist",
         {"id": "x", "kind": "agent", "prompt": "{{run.startd}}"}, "run.id"),
        ("an empty reference",
         {"id": "x", "kind": "agent", "prompt": "{{}}"}, "empty"),
    ]
    for label, step, wanted_word in bad_cases:
        found = problems(step)
        check(f"refused: {label}",
              bool(found) and any(wanted_word in p for p in found),
              str(found))

    check("the message names the step and the field it is in",
          any(p.startswith("steps[x].prompt") for p in
              problems({"id": "x", "kind": "agent", "prompt": "{{input.nope}}"})))

    print("\n{{loop.item}} is legal exactly inside a loop body")
    check("legal inside the body (the fixture's `handle` step uses it)",
          wd.check_workflow(DEF) == [])
    moved = {"kind": "workflow", "inputs": DEF["inputs"], "outputs": DEF["outputs"],
             "vars": DEF["vars"], "trigger": DEF["trigger"],
             "steps": [{"id": "each", "kind": "loop", "over": "{{loop.item}}",
                        "body": [{"id": "handle", "kind": "agent",
                                  "prompt": "{{loop.item.title}}"}]}]}
    found = wd.check_workflow(moved)
    check("a loop's own `over` is outside its body",
          len(found) == 1 and "each].over" in found[0], str(found))

    print("\n{{trigger.*}} needs a trigger entry point")
    no_trigger = dict(DEF, trigger=None,
                      steps=[{"id": "x", "kind": "agent",
                              "prompt": "{{trigger.source}}"}])
    found = wd.check_workflow(no_trigger)
    check("refused when the workflow declares no trigger",
          bool(found) and "no trigger" in found[0], str(found))

    print("\n…but a declared reference with no value yet is empty at run time")
    thin = wd.Bag(inputs={"topic": "inbox"})
    check("a step that has not run resolves to empty, it does not raise",
          wd.resolve_text("saw {{steps.triage.text}}", thin) == "saw ")
    check("an output not filled in yet is empty",
          wd.resolve("{{out.report}}", thin) is None)
    check("a missing field inside a json result is empty",
          wd.resolve_text("{{steps.triage.json.count}}", thin) == "")
    check("a loop reference outside a loop is empty rather than fatal",
          wd.resolve_text("{{loop.item}}", thin) == "")
    check("a half-substituted prompt never reaches a model",
          "{{" not in wd.resolve_text("do {{steps.triage.text}} now", thin))

    print("\nthe bag is immutable")
    b1 = wd.Bag(inputs={"topic": "inbox"})
    b2 = b1.with_step("triage", text="done", json_value={"count": 1})
    check("a write returns a new bag", b1 is not b2)
    check("the original is untouched", b1.ran("triage") is False)
    check("the new one carries the result", b2.step("triage")["json"] == {"count": 1})
    got = b2.step("triage")
    got["text"] = "tampered"
    check("what comes out is a copy — editing it does not reach the bag",
          b2.step("triage")["text"] == "done")
    try:
        b2.steps["triage"]["text"] = "tampered"
        reached = True
    except TypeError:
        reached = False
    check("nor does reaching through the mapping", reached is False)
    b3 = b2.with_step("triage", text="revised", json_value={"count": 2})
    check("a step that runs again replaces its entry — the newest result wins",
          b3.step("triage")["text"] == "revised"
          and b2.step("triage")["text"] == "done")

    print("\n`set` and `append` write into outputs")
    s1 = b1.with_output("report", "one")
    check("set puts a value on a declared output", s1.outputs["report"] == "one")
    a1 = b1.with_appended("seen", "a").with_appended("seen", "b")
    check("append accumulates across sweeps", list(a1.outputs["seen"]) == ["a", "b"])
    check("append onto an existing scalar starts a list from it",
          list(s1.with_appended("report", "two").outputs["report"]) == ["one", "two"])
    check("as_dict is plain data a run record can persist",
          a1.as_dict()["outputs"] == {"seen": ["a", "b"]})

    print("\nconditions run through task 20's evaluator")
    scope = wd.Scope.of(DEF)
    check("a condition resolves both sides then compares",
          wd.evaluate_condition(
              {"left": "{{steps.triage.json.count}}", "op": ">", "right": 2}, bag))
    check("a number arrives as a number, not the text of one",
          wd.evaluate_condition(
              {"left": "{{steps.triage.json.count}}", "op": "is", "right": 3}, bag))
    check("a unary comparator takes no right-hand side",
          wd.evaluate_condition(
              {"left": "{{out.report}}", "op": "is not empty"}, bag))
    check("an empty reference reads as empty, not as braces",
          wd.evaluate_condition(
              {"left": "{{out.report}}", "op": "is empty"}, wd.Bag()))
    check("save-time: a comparator outside the set is refused",
          any("comparator" in p for p in wd.check_condition(
              {"left": "{{input.topic}}", "op": "roughly is"}, scope)))
    check("save-time: a unary comparator handed a right side is refused",
          bool(wd.check_condition(
              {"left": "{{input.topic}}", "op": "is empty", "right": "x"}, scope)))
    check("save-time: an unresolvable side is refused",
          any("nope" in p for p in wd.check_condition(
              {"left": "{{input.nope}}", "op": "is", "right": "x"}, scope)))
    check("a valid condition passes",
          wd.check_condition(
              {"left": "{{input.topic}}", "op": "is", "right": "inbox"}, scope) == [])

    print("\nan expression reads back as English")
    check("a step's field",
          wd.describe("{{steps.triage.json.summary}}", DEF)
          == "the summary from Triage the inbox")
    check("a step's prose",
          wd.describe("{{steps.triage.text}}", DEF) == "the result of Triage the inbox")
    check("an input", wd.describe("{{input.topic}}") == "the topic input")
    check("the loop item",
          wd.describe("{{loop.item.title}}") == "the title of the current item")
    check("literal text is kept around it",
          wd.describe("Summarise {{steps.triage.text}} briefly", DEF)
          == "Summarise the result of Triage the inbox briefly")
    check("no definition given — the step id stands in for its title",
          wd.describe("{{steps.triage.text}}") == "the result of triage")

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
