"""The shape of a parallel fan-out, worked out once (workflow redesign plan
§5.2, decisions D15-D17).

A step whose `next` lists two or more steps is a **fan-out**; each listed
step starts a **branch**, and every branch must reach the same single
step, the **join** — the first step all of them have in common. This
module is pure graph arithmetic over a definition's top-level steps. The
validator (`workflow_validate`) uses it to refuse a shape the runner
cannot prove correct, and the runner (`workflow_runner`) uses the same
answer to know where the join is, so the two can never disagree about it.

The one shape accepted in this version:

- the branches meet only at the join: no step is in two branches, and no
  edge leaves a branch except to the join (an `on_error: step` target
  must be inside the same branch);
- every path through a branch ends at the join — none stops short;
- inside a branch there is no second fan-out, no `checkpoint`, `stop`,
  `subflow` or `loop`. "This branch failed" is said with `fail: true` on
  a step that then carries on to the join;
- two sibling branches never `set` the same variable (`append` is fine);
- `fail: true` only means something inside a branch;
- `touches` globs that overlap between siblings are a warning for the
  author, not a refusal — the merge is the guard.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any

#: `on_branch_error` on a fan-out step (D17).
BRANCH_POLICIES: tuple[str, ...] = ("wait_all", "cancel_others")
DEFAULT_BRANCH_POLICY = "wait_all"

#: Kinds a branch may not contain in this version.
REFUSED_IN_BRANCH: tuple[str, ...] = ("checkpoint", "stop", "subflow", "loop")


def _t(s: Any) -> str:
    return f"`{s}`"


def next_targets(step: dict[str, Any]) -> list[str]:
    nxt = step.get("next")
    if isinstance(nxt, str) and nxt:
        return [nxt]
    if isinstance(nxt, list):
        return [n for n in nxt if isinstance(n, str) and n]
    return []


def is_fan_out(step: dict[str, Any]) -> bool:
    return len(next_targets(step)) > 1


def error_target(step: dict[str, Any]) -> str:
    raw = step.get("on_error")
    if isinstance(raw, dict):
        return str(raw.get("step") or "") if raw.get("route") == "step" else ""
    if raw == "step":
        return str(step.get("on_error_step") or "")
    return ""


def out_edges(step: dict[str, Any]) -> list[str]:
    """Every step this one can hand the run to: `next`, a branch step's
    cases and `else`, a checkpoint's outputs, and its `on_error` target."""
    out = list(next_targets(step))
    if step.get("kind") == "branch":
        for case in step.get("cases") or []:
            if isinstance(case, dict) and isinstance(case.get("next"), str):
                out.append(case["next"])
        if isinstance(step.get("else"), str):
            out.append(step["else"])
    if step.get("kind") == "checkpoint" and isinstance(step.get("outputs"), dict):
        out.extend(v for v in step["outputs"].values() if isinstance(v, str))
    target = error_target(step)
    if target:
        out.append(target)
    return out


def policy_of(step: dict[str, Any]) -> str:
    value = str(step.get("on_branch_error") or DEFAULT_BRANCH_POLICY)
    return value if value in BRANCH_POLICIES else DEFAULT_BRANCH_POLICY


@dataclass
class FanShape:
    """One fan-out's worked-out shape. `join` is `""` when the branches
    never meet; `problems` says what is wrong, each naming its step."""

    fan: str
    join: str = ""
    #: branch first-step id -> the step ids in that branch, in file order
    branches: dict[str, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _index(steps: list[Any]) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    by_id: dict[str, dict[str, Any]] = {}
    order: dict[str, int] = {}
    for i, step in enumerate(steps or []):
        if isinstance(step, dict) and isinstance(step.get("id"), str):
            by_id.setdefault(step["id"], step)
            order.setdefault(step["id"], i)
    return by_id, order


def _reach(start: str, by_id: dict[str, dict[str, Any]]) -> set[str]:
    seen: set[str] = set()
    stack = [start]
    while stack:
        sid = stack.pop()
        if sid in seen or sid not in by_id:
            continue
        seen.add(sid)
        stack.extend(out_edges(by_id[sid]))
    return seen


def shape(steps: list[Any], fan_id: str) -> FanShape:
    """Work out the fan-out at `fan_id`: its join, each branch's steps,
    and everything about the shape this version refuses."""
    by_id, order = _index(steps)
    fan = by_id.get(fan_id) or {}
    starts = next_targets(fan)
    result = FanShape(fan=fan_id)
    if len(starts) < 2:
        return result
    if len(set(starts)) != len(starts):
        result.problems.append(
            f"step {_t(fan_id)} lists the same step twice in its `next` — each "
            f"parallel branch starts at a different step")
        return result
    missing = [s for s in starts if s not in by_id]
    if missing:
        return result          # the edge check already names these

    # The join: the earliest step, other than a branch's own first step,
    # that two or more branches reach. Not "the first step ALL branches
    # reach" — with one branch broken that is nothing, or a step past the
    # real join, and every message after would blame the wrong step. The
    # branch that does not arrive there is then named for it below.
    reach = {b: _reach(b, by_id) for b in starts}
    counts: dict[str, int] = {}
    for b in starts:
        for sid in reach[b]:
            if sid not in starts:
                counts[sid] = counts.get(sid, 0) + 1
    candidates = [sid for sid, n in counts.items() if n >= 2]
    if not candidates:
        for b in starts:
            if all(b in reach[o] for o in starts if o != b):
                result.problems.append(
                    f"step {_t(b)} is both a parallel branch of step {_t(fan_id)} "
                    f"and the step its branches join at — list only the branches "
                    f"in `next`, and let each one lead to {_t(b)}")
                return result
        result.problems.append(
            f"the parallel branches of step {_t(fan_id)} ({', '.join(map(_t, starts))}) "
            f"never meet again — every branch has to reach the same join step")
        return result
    join = min(candidates, key=lambda s: order.get(s, 1 << 30))
    result.join = join

    fan_pos = order.get(fan_id, -1)
    join_pos = order.get(join, 1 << 30)
    owner: dict[str, str] = {}
    for b in starts:
        members: list[str] = []
        stack, seen = [b], set()
        while stack:
            sid = stack.pop()
            if sid in seen:
                continue
            seen.add(sid)
            members.append(sid)
            step = by_id[sid]
            targets = out_edges(step)
            if not targets:
                result.problems.append(
                    f"step {_t(sid)} in the parallel branch {_t(b)} ends without "
                    f"reaching the join {_t(join)} — every path through a branch "
                    f"has to arrive there")
            for target in targets:
                if target == join:
                    continue
                if target not in by_id:
                    continue           # named by the edge check
                pos = order.get(target, -1)
                if pos <= fan_pos:
                    result.problems.append(
                        f"step {_t(sid)} in the parallel branch {_t(b)} sends to "
                        f"{_t(target)}, outside its branch — a branch may only "
                        f"continue inside itself or to its join {_t(join)}")
                    continue
                if pos > join_pos:
                    result.problems.append(
                        f"step {_t(sid)} in the parallel branch {_t(b)} sends to "
                        f"{_t(target)}, past the join {_t(join)} — every branch "
                        f"has to arrive at the join first")
                    continue
                stack.append(target)
        for sid in members:
            if sid in owner and owner[sid] != b:
                result.problems.append(
                    f"step {_t(sid)} is reached from both parallel branches "
                    f"{_t(owner[sid])} and {_t(b)} — branches may only meet at "
                    f"their join {_t(join)}")
            owner.setdefault(sid, b)
        result.branches[b] = sorted(members, key=lambda s: order.get(s, 0))

    # what a branch may contain
    sets: dict[str, dict[str, str]] = {}
    for b, members in result.branches.items():
        for sid in members:
            step = by_id[sid]
            kind = str(step.get("kind") or "")
            if kind in REFUSED_IN_BRANCH:
                why = {"checkpoint": "a branch cannot wait on a person while its siblings run",
                       "stop": "end the branch with `fail: true` on a step that carries on to the join",
                       "subflow": "a subflow inside a branch is not supported yet",
                       "loop": "a loop inside a branch is not supported yet"}[kind]
                result.problems.append(
                    f"step {_t(sid)} is a {kind} inside the parallel branch {_t(b)} — {why}")
            if is_fan_out(step):
                result.problems.append(
                    f"step {_t(sid)} fans out again inside the parallel branch "
                    f"{_t(b)} — parallel branches cannot nest in this version")
            if error_target(step) and error_target(step) not in members \
                    and error_target(step) in by_id:
                result.problems.append(
                    f"step {_t(sid)} in the parallel branch {_t(b)} hands its "
                    f"errors to {_t(error_target(step))}, outside its branch — an "
                    f"`on_error` step has to be inside the same branch")
            if isinstance(step.get("set"), dict):
                for var in step["set"]:
                    sets.setdefault(str(var), {}).setdefault(b, sid)

    for var, where in sets.items():
        if len(where) > 1:
            names = ", ".join(f"{_t(sid)} (branch {_t(b)})" for b, sid in where.items())
            result.problems.append(
                f"the parallel branches of step {_t(fan_id)} both set the variable "
                f"{_t(var)}: {names} — siblings finish in any order, so neither "
                f"would reliably win. Use `append`, or set it after the join")

    _touch_warnings(result, by_id)
    return result


def _fixed_prefix(glob: str) -> str:
    for i, ch in enumerate(glob):
        if ch in "*?[":
            return glob[:i]
    return glob


def globs_overlap(a: str, b: str) -> bool:
    """A conservative "could these two globs name the same file". Exact
    matching of glob against glob is undecidable in general; this says yes
    when either matches the other literally or one's fixed prefix extends
    the other's — the cases an author writing `vori/**` and `vori/x.py`
    would want to hear about."""
    if fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    pa, pb = _fixed_prefix(a), _fixed_prefix(b)
    wild_a, wild_b = pa != a, pb != b
    if wild_a and pb.startswith(pa):
        return True
    if wild_b and pa.startswith(pb):
        return True
    return False


def _touch_warnings(result: FanShape, by_id: dict[str, dict[str, Any]]) -> None:
    touches: dict[str, list[str]] = {}
    for b in result.branches:
        raw = by_id[b].get("touches")
        if raw is None:
            continue
        if not isinstance(raw, list) or not all(isinstance(g, str) and g for g in raw):
            result.problems.append(
                f"step {_t(b)}.touches: must be a list of file globs")
            continue
        touches[b] = raw
    names = list(touches)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pairs = [(x, y) for x in touches[a] for y in touches[b] if globs_overlap(x, y)]
            if pairs:
                x, y = pairs[0]
                result.warnings.append(
                    f"the parallel branches {_t(a)} and {_t(b)} may touch the same "
                    f"files ({_t(x)} and {_t(y)}) — they will each need their own "
                    f"merge, one at a time under a lock")


def fan_outs(steps: list[Any]) -> list[str]:
    return [s["id"] for s in steps or []
            if isinstance(s, dict) and isinstance(s.get("id"), str) and is_fan_out(s)]


def branch_steps(steps: list[Any]) -> dict[str, tuple[str, str]]:
    """`step_id -> (fan_id, branch first-step id)` for every step inside a
    branch of any fan-out, as far as the shapes resolve."""
    out: dict[str, tuple[str, str]] = {}
    for fan_id in fan_outs(steps):
        s = shape(steps, fan_id)
        for b, members in s.branches.items():
            for sid in members:
                out.setdefault(sid, (fan_id, b))
    return out
