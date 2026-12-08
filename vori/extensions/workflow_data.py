"""The data-flow and expression layer for workflows (Extensions design
§3.5.2 "Data flow", implementation task 57 `workflowdata`).

**Nodes carry the data, edges carry order only.** Every step writes one
result into an immutable per-run bag keyed by step id, and every later
step reads it back through string interpolation:

| form | reads |
|---|---|
| `{{input.<name>}}` | what the run was started with |
| `{{vars.<name>}}` | a workflow var's live value (machine-local, task 55) |
| `{{out.<name>}}` | a declared output, as far as it has been filled in |
| `{{steps.<id>.text}}` | that step's prose result |
| `{{steps.<id>.json.<field>}}` | that step's structured result |
| `{{loop.item}}` | the item the enclosing loop is on |
| `{{trigger.<path>}}` | the payload that fired the workflow's entry point |
| `{{run.<field>}}` | facts about this run |

**String interpolation only — there is no scripting language here**, and
that is the point rather than a shortcut: vori has to be able to read an
expression back as English ("it uses the summary from the triage step"),
which `describe()` at the bottom of this module actually does. A test, a
sum or a substring is a step's job, not an expression's.

**An unresolved reference is a save-time error** (design §3.5.2), never a
runtime surprise. `check_workflow()` is that pass — task 56's validator
calls it; nothing here is reachable from a run without having gone
through it. The split it draws is the one that matters:

- a reference to something the *definition* does not declare — an input
  that does not exist, a step id nothing produces, `{{loop.item}}`
  outside a loop, `{{trigger.*}}` in a workflow with no trigger entry
  point — is **refused at save time**;
- a reference that is declared but has no *value* yet at run time — a
  step that has not run, an output not filled in — resolves to empty and
  never raises. A run must not die because a field arrived empty, the
  same discipline `comparators.py` holds to.

**One comparator set, imported not rebuilt.** `NAMES`, `UNARY` and
`evaluate` below are task 20's objects re-exported by reference, so a
surface's `{% if %}` and a workflow's `branch` cannot drift apart. Task
59's `branch` step imports them from here and gets the same objects.

**The bag is immutable.** Every write returns a new `Bag`; nothing
mutates in place, so a step handed a bag cannot alter what a sibling
running in parallel sees. A step that runs twice — a loop body, or a
`checkpoint` back-edge — replaces its own entry in the new bag, because
"revise → show me again" means the newest result is the one to read.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterator, Mapping

from .comparators import NAMES, UNARY, evaluate, is_empty  # noqa: F401

__all__ = [
    "Bag", "Reference", "Scope",
    "NAMES", "UNARY", "evaluate", "is_empty",
    "ROOTS", "RUN_FIELDS",
    "parse", "has_reference", "check", "check_condition", "check_workflow",
    "resolve", "resolve_text", "resolve_all",
    "evaluate_condition", "describe", "as_text",
]

#: Every namespace an expression may start with. Closed on purpose — a
#: root outside this set is a typo, and a typo that reads as a valid
#: reference is exactly the runtime surprise the save-time pass exists to
#: prevent.
ROOTS: tuple[str, ...] = (
    "input", "vars", "out", "steps", "loop", "trigger", "run",
)

#: What `{{run.*}}` may name. The runner (task 65) owns the *values*; the
#: data layer owns the *names*, because a save-time pass cannot catch
#: `{{run.startd}}` unless the set is closed. If task 65 needs another
#: fact about a run, it is one line here and the expression layer keeps
#: its promise.
RUN_FIELDS: tuple[str, ...] = (
    "id", "workflow", "started_at", "actor", "def_hash",
)

#: The two suffixes a step result has (§3.5.2 kind 1: a step with
#: `output` declared produces `.text` **and** `.json`).
STEP_FORMS: tuple[str, ...] = ("text", "json")

#: `{{ … }}`, tolerant of whitespace inside the braces and nothing else.
#: Nested braces are not a thing — there is no expression language to
#: nest.
_REF_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")

#: A path segment: a name, or a list index.
_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]+\Z")


# ── the reference ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Reference:
    """One `{{ … }}` occurrence: the raw text as written (so an error can
    quote it back exactly as the author typed it), the root namespace,
    and the dotted path under it."""

    raw: str
    root: str
    path: tuple[str, ...]

    @property
    def expr(self) -> str:
        """The reference without its braces — `steps.triage.json.summary`."""
        return ".".join((self.root,) + self.path) if self.root else ""


def parse(text: Any) -> list[Reference]:
    """Every reference in `text`, in the order written. A non-string, or a
    string with no braces, yields nothing. A malformed reference still
    yields a `Reference` — with an empty `root` when the root is not one
    of `ROOTS` — because `check()` has to be able to name what is wrong,
    and something that silently vanished cannot be named."""
    if not isinstance(text, str) or "{{" not in text:
        return []
    out: list[Reference] = []
    for m in _REF_RE.finditer(text):
        inner = m.group(1).strip()
        parts = [p.strip() for p in inner.split(".")] if inner else []
        root = parts[0] if parts and parts[0] in ROOTS else ""
        rest = tuple(parts[1:]) if root else tuple(parts)
        out.append(Reference(raw=m.group(0), root=root, path=rest))
    return out


def has_reference(value: Any) -> bool:
    return isinstance(value, str) and "{{" in value


# ── the run bag ──────────────────────────────────────────────────────────

def _frozen(value: Any) -> Any:
    """A deep copy with every mapping made read-only, so a caller holding
    a bag cannot reach through it and edit a step's result in place."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _frozen(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(v) for v in value)
    return copy.deepcopy(value)


def _plain(value: Any) -> Any:
    """The inverse: a plain, mutable, JSON-shaped copy — what a caller
    gets back out, so nothing downstream has to know about proxies."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return copy.deepcopy(value)


@dataclass(frozen=True)
class Bag:
    """The immutable per-run result bag. `steps` is keyed by step id, each
    entry `{"text": …, "json": …}`."""

    inputs: Mapping[str, Any] = field(default_factory=dict)
    vars: Mapping[str, Any] = field(default_factory=dict)
    outputs: Mapping[str, Any] = field(default_factory=dict)
    steps: Mapping[str, Any] = field(default_factory=dict)
    trigger: Mapping[str, Any] = field(default_factory=dict)
    run: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("inputs", "vars", "outputs", "steps", "trigger", "run"):
            object.__setattr__(self, name, _frozen(getattr(self, name) or {}))

    # -- reading -----------------------------------------------------------

    def step(self, step_id: str) -> dict[str, Any] | None:
        """One step's result as a plain dict, or `None` if it has not run."""
        entry = self.steps.get(step_id)
        return None if entry is None else _plain(entry)

    def ran(self, step_id: str) -> bool:
        return step_id in self.steps

    def as_dict(self) -> dict[str, Any]:
        """The whole bag as plain data — what a run record persists."""
        return {name: _plain(getattr(self, name))
                for name in ("inputs", "vars", "outputs", "steps",
                             "trigger", "run")}

    # -- writing (each returns a new bag) ----------------------------------

    def _replaced(self, **changes: Any) -> "Bag":
        base = {name: _plain(getattr(self, name))
                for name in ("inputs", "vars", "outputs", "steps",
                             "trigger", "run")}
        base.update(changes)
        return Bag(**base)

    def with_step(self, step_id: str, *, text: Any = "",
                  json_value: Any = None) -> "Bag":
        """A new bag carrying `step_id`'s result. A step that runs a second
        time — a loop body, or a checkpoint's dashed return arrow —
        replaces its entry rather than being refused: the newest result is
        the one a later step means."""
        steps = _plain(self.steps)
        steps[str(step_id)] = {"text": text if text is not None else "",
                               "json": json_value}
        return self._replaced(steps=steps)

    def with_output(self, name: str, value: Any) -> "Bag":
        """`set` (§3.5.2): one declared output takes a value."""
        outputs = _plain(self.outputs)
        outputs[str(name)] = value
        return self._replaced(outputs=outputs)

    def with_appended(self, name: str, value: Any) -> "Bag":
        """`append` (§3.5.2) — accumulation across sweeps, which is the one
        thing string interpolation genuinely cannot express. An output that
        is not yet a list becomes one; an absent output starts empty."""
        outputs = _plain(self.outputs)
        current = outputs.get(name)
        if current is None:
            items: list[Any] = []
        elif isinstance(current, list):
            items = list(current)
        else:
            items = [current]
        items.append(value)
        outputs[str(name)] = items
        return self._replaced(outputs=outputs)

    def with_var(self, name: str, value: Any) -> "Bag":
        """A var's live value, which belongs to the machine and never to
        the vault file (task 55's boundary — this only ever holds it for
        the duration of a run)."""
        vars_ = _plain(self.vars)
        vars_[str(name)] = value
        return self._replaced(vars=vars_)


# ── the save-time scope ──────────────────────────────────────────────────

def _step_ids(steps: Any, into: set[str]) -> None:
    """Every step id in a step list, including the bodies a `loop`
    contains (§3.5.2 kind 5: the loop *contains* its body rather than
    wiring a back-edge, so its steps are nested, not siblings)."""
    if not isinstance(steps, list):
        return
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        sid = step.get("id")
        if isinstance(sid, str) and sid:
            into.add(sid)
        _step_ids(step.get("body"), into)


def _names(items: Any) -> frozenset[str]:
    if not isinstance(items, list):
        return frozenset()
    return frozenset(str(i["name"]) for i in items
                     if isinstance(i, Mapping) and isinstance(i.get("name"), str)
                     and i["name"])


@dataclass(frozen=True)
class Scope:
    """What the definition declares, which is all a save-time check needs
    to know. `in_loop` is set for the steps inside a `loop` body — the one
    place `{{loop.item}}` means anything."""

    inputs: frozenset[str] = frozenset()
    vars: frozenset[str] = frozenset()
    outputs: frozenset[str] = frozenset()
    steps: frozenset[str] = frozenset()
    has_trigger: bool = False
    in_loop: bool = False

    @classmethod
    def of(cls, env: Mapping[str, Any], *, in_loop: bool = False) -> "Scope":
        ids: set[str] = set()
        _step_ids(env.get("steps"), ids)
        return cls(
            inputs=_names(env.get("inputs")),
            vars=_names(env.get("vars")),
            outputs=_names(env.get("outputs")),
            steps=frozenset(ids),
            has_trigger=env.get("trigger") is not None,
            in_loop=in_loop,
        )

    def inside_loop(self) -> "Scope":
        return Scope(self.inputs, self.vars, self.outputs, self.steps,
                     self.has_trigger, True)


def _bad_segments(ref: Reference) -> str | None:
    for seg in ref.path:
        if not seg or not _SEGMENT_RE.match(seg):
            return (f"{ref.raw}: {seg!r} is not a name — a reference is "
                    f"dotted names, nothing else")
    return None


def _check_ref(ref: Reference, scope: Scope) -> str | None:
    """The one problem with `ref`, in the voice a person can act on, or
    `None` if it resolves against `scope`."""
    if not ref.root:
        return (f"{ref.raw}: {ref.expr or 'empty'} is not something a "
                f"workflow can read — it must start with one of "
                + ", ".join(ROOTS))
    bad = _bad_segments(ref)
    if bad:
        return bad
    root, path = ref.root, ref.path

    if root in ("input", "vars", "out"):
        declared, label = {
            "input": (scope.inputs, "input"),
            "vars": (scope.vars, "var"),
            "out": (scope.outputs, "output"),
        }[root]
        if not path:
            return f"{ref.raw}: say which {label} — {root}.<name>"
        if path[0] not in declared:
            known = ", ".join(sorted(declared)) or "none are declared"
            return (f"{ref.raw}: this workflow has no {label} called "
                    f"{path[0]!r} ({known})")
        return None

    if root == "steps":
        if not path:
            return f"{ref.raw}: say which step — steps.<id>.text or .json"
        if path[0] not in scope.steps:
            known = ", ".join(sorted(scope.steps)) or "it has no steps"
            return (f"{ref.raw}: no step in this workflow is called "
                    f"{path[0]!r} ({known})")
        if len(path) < 2 or path[1] not in STEP_FORMS:
            return (f"{ref.raw}: a step is read as steps.{path[0]}.text or "
                    f"steps.{path[0]}.json")
        if path[1] == "text" and len(path) > 2:
            return (f"{ref.raw}: .text is the step's prose — read into a "
                    f"field with steps.{path[0]}.json.{path[2]}")
        return None

    if root == "loop":
        if not scope.in_loop:
            return (f"{ref.raw}: only a step inside a loop has an item to "
                    f"read")
        if not path or path[0] != "item":
            return f"{ref.raw}: a loop reads its current item as loop.item"
        return None

    if root == "trigger":
        if not scope.has_trigger:
            return (f"{ref.raw}: this workflow has no trigger, so there is "
                    f"no trigger payload to read")
        if not path:
            return f"{ref.raw}: say which field — trigger.<field>"
        return None

    if root == "run":
        if len(path) != 1 or path[0] not in RUN_FIELDS:
            return (f"{ref.raw}: a run is read as one of "
                    + ", ".join(f"run.{f}" for f in RUN_FIELDS))
        return None

    return None  # unreachable: root came from ROOTS


def check(value: Any, scope: Scope, *, where: str = "") -> list[str]:
    """Every unresolvable reference in `value`, which may be a string or
    any nesting of lists and maps around strings. Empty means every
    reference in there resolves against what the definition declares."""
    problems: list[str] = []
    prefix = f"{where}: " if where else ""
    for path, text in _walk_strings(value, where):
        for ref in parse(text):
            problem = _check_ref(ref, scope)
            if problem:
                problems.append(f"{path}: {problem}" if path else prefix + problem)
    return problems


def _walk_strings(value: Any, where: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, Mapping):
        for k, v in value.items():
            yield from _walk_strings(v, f"{where}.{k}" if where else str(k))
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _walk_strings(v, f"{where}[{i}]")


def check_condition(cond: Any, scope: Scope, *, where: str = "") -> list[str]:
    """A condition — `{left, op, right}` — checked at save time: the
    comparator is one of the closed set, a unary comparator is not handed
    a right-hand side, and both sides' references resolve. Task 59's
    `branch` step calls this; task 20's surfaces reach the same set
    through `comparators.evaluate_jinja`."""
    prefix = f"{where}: " if where else ""
    if not isinstance(cond, Mapping):
        return [f"{prefix}a condition is {{left, op, right}}"]
    problems: list[str] = []
    op = cond.get("op")
    if not isinstance(op, str) or op not in NAMES:
        problems.append(f"{prefix}{op!r} is not a comparator — the set is: "
                        + " · ".join(NAMES))
    elif op in UNARY and cond.get("right") not in (None, ""):
        problems.append(f"{prefix}{op!r} takes nothing on the right")
    if "left" not in cond:
        problems.append(f"{prefix}say what to test — a condition needs a left side")
    for side in ("left", "right"):
        if side in cond:
            problems.extend(check(cond[side], scope,
                                  where=f"{where}.{side}" if where else side))
    return problems


def check_workflow(env: Mapping[str, Any]) -> list[str]:
    """The save-time pass over a whole definition: every reference in
    every step, checked against what the definition declares. Task 56's
    validator calls this — the reference half of "enabling a workflow
    re-runs the whole pass" lives here so there is one implementation of
    what a reference means, not one per caller.

    A `loop` step's `body` is checked with `{{loop.item}}` in scope and
    the loop's own `over` without it, which is the only place the two
    differ."""
    scope = Scope.of(env)
    problems: list[str] = []
    _check_steps(env.get("steps"), scope, "steps", problems)
    return problems


def _check_steps(steps: Any, scope: Scope, where: str,
                 problems: list[str]) -> None:
    if not isinstance(steps, list):
        return
    for i, step in enumerate(steps):
        if not isinstance(step, Mapping):
            continue
        sid = step.get("id")
        label = f"{where}[{sid}]" if isinstance(sid, str) and sid else f"{where}[{i}]"
        body = step.get("body") if step.get("kind") == "loop" else None
        for key, value in step.items():
            if key == "body" and body is not None:
                continue
            problems.extend(check(value, scope, where=f"{label}.{key}"))
        if body is not None:
            _check_steps(body, scope.inside_loop(), f"{label}.body", problems)


# ── run-time resolution ──────────────────────────────────────────────────

_MISSING = object()


def _dig(value: Any, path: tuple[str, ...]) -> Any:
    """Walk `path` into `value`. Anything that is not there answers
    `_MISSING` — nothing raises, because a run must not die over a field
    that arrived empty."""
    current = value
    for seg in path:
        if isinstance(current, Mapping):
            if seg not in current:
                return _MISSING
            current = current[seg]
        elif isinstance(current, (list, tuple)) and seg.lstrip("-").isdigit():
            i = int(seg)
            if not -len(current) <= i < len(current):
                return _MISSING
            current = current[i]
        else:
            return _MISSING
    return current


def _lookup(ref: Reference, bag: Bag, loop: Mapping[str, Any] | None) -> Any:
    root, path = ref.root, ref.path
    if root == "input":
        return _dig(bag.inputs, path)
    if root == "vars":
        return _dig(bag.vars, path)
    if root == "out":
        return _dig(bag.outputs, path)
    if root == "trigger":
        return _dig(bag.trigger, path)
    if root == "run":
        return _dig(bag.run, path)
    if root == "loop":
        return _MISSING if loop is None else _dig(loop, path)
    if root == "steps":
        if not path:
            return _MISSING
        entry = bag.steps.get(path[0])
        if entry is None:
            return _MISSING
        return _dig(entry, path[1:])
    return _MISSING


def as_text(value: Any) -> str:
    """A value spliced into a sentence. Nothing renders as empty, a
    yes/no renders as the word a person would say, and a list or a map
    renders as JSON — a prompt reading `['a', 'b']` would be Python
    leaking into English."""
    if value is None or value is _MISSING:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, Mapping) or isinstance(value, (list, tuple)):
        try:
            return json.dumps(_plain(value), ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(_plain(value))
    return str(value)


def resolve(expr: Any, bag: Bag, *, loop: Mapping[str, Any] | None = None) -> Any:
    """Resolve `expr` against the bag, keeping the value's shape when the
    whole string is one reference and nothing else.

    That single carve-out is what lets `over: "{{steps.triage.json.tickets}}"`
    hand a loop a real list rather than the text of one, and
    `when: {left: "{{steps.count.json.n}}"}` compare a number as a number.
    A string with anything around the braces is a sentence, so it comes
    back as text."""
    if not isinstance(expr, str):
        return expr
    refs = parse(expr)
    if not refs:
        return expr
    whole = _REF_RE.fullmatch(expr.strip())
    if whole is not None and len(refs) == 1:
        value = _lookup(refs[0], bag, loop)
        return None if value is _MISSING else _plain(value)
    return resolve_text(expr, bag, loop=loop)


def resolve_text(expr: Any, bag: Bag, *,
                 loop: Mapping[str, Any] | None = None) -> str:
    """`resolve`, always as text — what a prompt, a title or a notify body
    gets. A reference with no value yet is empty, never the literal
    braces: a half-substituted prompt reaching a model is worse than a
    gap."""
    if not isinstance(expr, str):
        return as_text(expr)

    def sub(m: re.Match[str]) -> str:
        ref = parse(m.group(0))
        if not ref:
            return ""
        return as_text(_lookup(ref[0], bag, loop))

    return _REF_RE.sub(sub, expr)


def resolve_all(value: Any, bag: Bag, *,
                loop: Mapping[str, Any] | None = None) -> Any:
    """`resolve` over a whole step's fields — every string in any nesting
    of lists and maps. Keys are left alone: a reference names a value, not
    a field name."""
    if isinstance(value, str):
        return resolve(value, bag, loop=loop)
    if isinstance(value, Mapping):
        return {k: resolve_all(v, bag, loop=loop) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [resolve_all(v, bag, loop=loop) for v in value]
    return value


def evaluate_condition(cond: Mapping[str, Any], bag: Bag, *,
                       loop: Mapping[str, Any] | None = None) -> bool:
    """Does `{left, op, right}` hold, once both sides are resolved? The
    comparison itself is task 20's `comparators.evaluate` — imported, not
    reimplemented, so a surface's `{% if %}` and a workflow's `branch`
    can never answer the same question two ways."""
    op = cond.get("op")
    if not isinstance(op, str):
        raise ValueError("a condition needs an `op` — the set is: "
                         + " · ".join(NAMES))
    left = resolve(cond.get("left"), bag, loop=loop)
    if op in UNARY:
        return evaluate(left, op)
    right = resolve(cond.get("right"), bag, loop=loop)
    return evaluate(left, op, right)


# ── reading an expression back as English ────────────────────────────────

def _words(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").strip()


def _step_titles(env: Mapping[str, Any] | None) -> dict[str, str]:
    titles: dict[str, str] = {}

    def walk(steps: Any) -> None:
        if not isinstance(steps, list):
            return
        for step in steps:
            if not isinstance(step, Mapping):
                continue
            sid, title = step.get("id"), step.get("title")
            if isinstance(sid, str) and sid:
                titles[sid] = title if isinstance(title, str) and title else _words(sid)
            walk(step.get("body"))

    walk((env or {}).get("steps"))
    return titles


def _describe_ref(ref: Reference, titles: Mapping[str, str]) -> str:
    root, path = ref.root, ref.path
    if not root:
        return ref.raw
    if root == "input" and path:
        return f"the {_words(path[0])} input"
    if root == "vars" and path:
        return f"the {_words(path[0])} variable"
    if root == "out" and path:
        return f"the {_words(path[0])} output"
    if root == "steps" and len(path) >= 2:
        step = titles.get(path[0], _words(path[0]))
        if path[1] == "text":
            return f"the result of {step}"
        if len(path) >= 3:
            return f"the {_words(path[-1])} from {step}"
        return f"the structured result of {step}"
    if root == "loop":
        if len(path) > 1:
            return f"the {_words(path[-1])} of the current item"
        return "the current item"
    if root == "trigger" and path:
        return f"the trigger's {_words(path[-1])}"
    if root == "run" and path:
        return f"the run's {_words(path[0])}"
    return ref.raw


def describe(expr: Any, env: Mapping[str, Any] | None = None) -> str:
    """An expression read back as English — *"it uses the summary from the
    triage step"*, which design §3.5.2 gives as the reason there is no
    scripting language here. Step titles come from `env` when it is given,
    so a person hears the step's name rather than its id."""
    if not isinstance(expr, str):
        return as_text(expr)
    titles = _step_titles(env)

    def sub(m: re.Match[str]) -> str:
        found = parse(m.group(0))
        return _describe_ref(found[0], titles) if found else m.group(0)

    return _REF_RE.sub(sub, expr)
