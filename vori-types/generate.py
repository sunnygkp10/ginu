#!/usr/bin/env python3
"""Stale-check for the hand-written vori-types.

`schema.py` is plain dataclasses with untyped nested dicts, so a mechanical
generator would emit `any` for everything a client renders. The types are
therefore authored by hand in `src/schema.ts`, and THIS script keeps them
honest: it parses both sides and fails when

  - a slice exists in `vori/state/schema.py` but has no interface here
    (or vice versa),
  - a top-level dataclass field is missing from the matching interface
    (redacted / mono-clock fields are expected to be absent),
  - an act registered in the Python tree is missing from `ActName`
    (or vice versa).

Run as `pnpm generate` (same as --check; nothing is emitted) or in CI.
Exit 0 = in sync.
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA_PY = ROOT / "vori" / "state" / "schema.py"
TASKS_PY = ROOT / "vori" / "tasks.py"
SCHEMA_TS = pathlib.Path(__file__).parent / "src" / "schema.ts"
PROTOCOL_TS = pathlib.Path(__file__).parent / "src" / "protocol.ts"

# TaskRecord fields that never need a same-named counterpart in AgentRecord:
# `prompt` is popped and renamed to `task` (trimmed) at the wire boundary
# (vori/workers.py `_record_view`), so it never reaches the client as `prompt`.
TASK_RECORD_ONLY_FIELDS = {"prompt"}

# AgentRecord fields that never need a same-named counterpart in TaskRecord —
# `task`/`tail` are synthesized at the wire boundary, `result`/`schema_version`
# already share a name with a real TaskRecord field but are called out here
# for parity with schema.ts's own docstring (schema.ts:180-182).
# `project_slug` is the same shape as `task`/`tail` and is here for the same
# reason: `_record_view` resolves it from `task_line_id` against the live
# vault at push time, and there is no TaskRecord field behind it by design —
# the browser has no `tasks.md` and must not acquire one (unified-state
# §1.2c). A stored counterpart would be a second answer to re-derive.
# `needs_you` is the same again: `_record_view` stamps `tasks.needs_you(rec)`
# so the bell is handed the verdict rather than a copy of the rule.
# `resumable_until` (lane reuse: the epoch a follow-up stops reopening a
# finished lane) and `outcome` (the one status word, `tasks.outcome`) are
# stamped by `_record_view` the same way: computed on the server, never stored.
AGENT_RECORD_ONLY_FIELDS = {"task", "result", "tail", "schema_version",
                            "project_slug", "needs_you", "resumable_until",
                            "outcome"}

# Slice name (schema.py SLICES key) → TS interface name.
SLICE_TO_INTERFACE = {
    "session": "SessionSlice",
    "conversation": "ConversationSlice",
    "agents": "AgentsSlice",
    "agents_live": "AgentsLiveSlice",
    "agents_news": "AgentsNewsSlice",
    "ide": "IdeSlice",
    "attention": "AttentionSlice",
    "permissions": "PermissionsSlice",
    "review": "ReviewSlice",
    "memory_meta": "MemoryMetaSlice",
    "settings": "SettingsSlice",
    "profile": "ProfileSlice",
    "machine": "MachineSlice",
    "machine_channel": "MachineChannelSlice",
    "projects": "ProjectsSlice",
    "streams": "StreamsSlice",
    "shells": "ShellsSlice",
    "extensions": "ExtensionsSlice",
    "ext_activity": "ExtActivitySlice",
    "updates": "UpdatesSlice",
    "notices": "NoticesSlice",
    "account": "AccountSlice",
    "avatar": "AvatarSlice",
}


def python_slices() -> dict[str, dict[str, dict]]:
    """{slice_name: {field: {"redacted": bool}}} from schema.py, via ast."""
    tree = ast.parse(SCHEMA_PY.read_text())
    classes: dict[str, dict[str, dict]] = {}
    slice_map: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            fields: dict[str, dict] = {}
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    redacted = False
                    call = stmt.value
                    if isinstance(call, ast.Call):
                        for kw in call.keywords:
                            if kw.arg == "redact" and getattr(kw.value, "value", False):
                                redacted = True
                            if kw.arg == "clock" and getattr(kw.value, "value", "") == "mono":
                                redacted = True
                    fields[stmt.target.id] = {"redacted": redacted}
            classes[node.name] = fields
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for tgt in targets:
            if isinstance(tgt, ast.Name) and tgt.id == "SLICES" and isinstance(node.value, ast.Dict):
                for k, v in zip(node.value.keys, node.value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Name):
                        slice_map[k.value] = v.id

    return {name: classes.get(cls, {}) for name, cls in slice_map.items()}


def task_record_fields() -> dict[str, dict]:
    """TaskRecord's own fields, same technique as python_slices() but
    pointed at one dataclass by name instead of a SLICES-registered one."""
    tree = ast.parse(TASKS_PY.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "TaskRecord":
            fields: dict[str, dict] = {}
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fields[stmt.target.id] = {"redacted": False}
            return fields
    return {}


def ts_interface_fields(source: str, interface: str) -> set[str] | None:
    m = re.search(rf"export interface {interface}\b[^{{]*\{{", source)
    if not m:
        return None
    depth, i = 1, m.end()
    body_start = m.end()
    while i < len(source) and depth:
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        i += 1
    body = source[body_start:i - 1]
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    body = re.sub(r"//[^\n]*", "", body)
    # top-level `name:` / `name?:` only — skip nested object literal bodies
    fields, depth = set(), 0
    for line in body.splitlines():
        stripped = line.strip()
        if depth == 0:
            fm = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\??:", stripped)
            if fm:
                fields.add(fm.group(1))
        depth += stripped.count("{") - stripped.count("}")
    return fields


def python_acts() -> set[str]:
    acts: set[str] = set()
    for path in (ROOT / "vori").rglob("*.py"):
        text = path.read_text(errors="ignore")
        acts.update(re.findall(r'register_act\(\s*\n?\s*"([a-z_]+)"', text))
        # registry commands become acts through StateServer.attach_registry
        # (memory spec §9.3); dotted names (vault.write) are queries' kin
        # and never reach ActName
        acts.update(re.findall(r'\.command\(\s*"([a-z_]+)"', text))
    return acts


def ts_acts() -> set[str]:
    src = PROTOCOL_TS.read_text()
    m = re.search(r"export type ActName =(.*?);", src, flags=re.S)
    return set(re.findall(r"'([a-z_]+)'", m.group(1))) if m else set()


def python_kinds() -> set[str]:
    """Extract kind names from Python's KIND_CHANNEL dict in vori/ui.py."""
    ui_py = ROOT / "vori" / "ui.py"
    text = ui_py.read_text()
    tree = ast.parse(text)

    # First extract all KIND_* = "string" constants
    constants = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("KIND_"):
                    if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                        constants[target.id] = node.value.value

    # Now find KIND_CHANNEL (can be Assign or AnnAssign with type annotation)
    for node in ast.walk(tree):
        target = None
        value = None
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "KIND_CHANNEL":
                    target = t
                    value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "KIND_CHANNEL":
                target = node.target
                value = node.value

        if target and value and isinstance(value, ast.Dict):
            kinds = set()
            for k in value.keys:
                if isinstance(k, ast.Name) and k.id in constants:
                    kinds.add(constants[k.id])
            return kinds

    return set()


def ts_kinds() -> set[str]:
    """Extract kind names from TypeScript's KIND_CHANNEL dict in schema.ts."""
    src = SCHEMA_TS.read_text()
    # First extract all KIND_* = 'value' constants
    constants = {}
    for m in re.finditer(r"const (KIND_\w+)\s*=\s*['\"]([^'\"]+)['\"]", src):
        constants[m.group(1)] = m.group(2)

    # Then find the KIND_CHANNEL export const declaration
    m = re.search(r"export const KIND_CHANNEL:\s*Record<string,\s*string>\s*=\s*\{(.*?)\};", src, flags=re.S)
    if not m:
        return set()
    body = m.group(1)
    # Extract all kind string values from [KIND_X]: CHANNEL pattern
    kinds = set()
    for line in body.splitlines():
        # Look for patterns like [KIND_YOU]: CONVERSATION or [KIND_YOU]: MACHINE
        m_const = re.search(r"\[(KIND_\w+)\]:", line)
        if m_const:
            const_name = m_const.group(1)
            if const_name in constants:
                kinds.add(constants[const_name])
        # Also look for direct string literal patterns like 'diff.add': MACHINE
        m_str = re.search(r"['\"](.*?)['\"]:", line)
        if m_str:
            kinds.add(m_str.group(1))
    return kinds


def main() -> int:
    problems: list[str] = []
    ts_src = SCHEMA_TS.read_text()

    py = python_slices()
    for slice_name, iface in SLICE_TO_INTERFACE.items():
        if slice_name not in py:
            problems.append(f"slice {slice_name!r} vanished from schema.py")
            continue
        ts_fields = ts_interface_fields(ts_src, iface)
        if ts_fields is None:
            problems.append(f"interface {iface} missing from schema.ts")
            continue
        for field, meta in py[slice_name].items():
            if meta["redacted"]:
                if field in ts_fields:
                    problems.append(
                        f"{iface}.{field} is redacted in schema.py — remove it from schema.ts")
                continue
            if field not in ts_fields:
                problems.append(f"{iface} is missing field {field!r} (new in schema.py?)")
        for field in ts_fields:
            if field not in py[slice_name] and field != "schema_version":
                problems.append(
                    f"{iface}.{field} does not exist in schema.py slice {slice_name!r}")
    extra = set(py) - set(SLICE_TO_INTERFACE)
    for s in sorted(extra):
        problems.append(f"schema.py has a new slice {s!r} — add its interface and mapping")

    task_fields = task_record_fields()
    agent_fields = ts_interface_fields(ts_src, "AgentRecord")
    if agent_fields is None:
        problems.append("interface AgentRecord missing from schema.ts")
    else:
        for field in task_fields:
            if field not in agent_fields and field not in TASK_RECORD_ONLY_FIELDS:
                problems.append(
                    f"AgentRecord is missing field {field!r} (TaskRecord has it, vori/tasks.py)")
        for field in agent_fields:
            if field not in task_fields and field not in AGENT_RECORD_ONLY_FIELDS:
                problems.append(
                    f"AgentRecord.{field} does not exist in TaskRecord (vori/tasks.py)")

    py_a, ts_a = python_acts(), ts_acts()
    for a in sorted(py_a - ts_a):
        problems.append(f"act {a!r} is registered in Python but missing from ActName")
    for a in sorted(ts_a - py_a):
        problems.append(f"ActName lists {a!r} but no Python code registers it")

    py_k, ts_k = python_kinds(), ts_kinds()
    for k in sorted(py_k - ts_k):
        problems.append(f"kind {k!r} is in Python KIND_CHANNEL but missing from TypeScript KIND_CHANNEL")
    for k in sorted(ts_k - py_k):
        problems.append(f"kind {k!r} is in TypeScript KIND_CHANNEL but missing from Python KIND_CHANNEL")

    if problems:
        print("vori-types is STALE against the code:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    print(f"vori-types in sync: {len(SLICE_TO_INTERFACE)} slices, {len(py_a)} acts, {len(py_k)} kinds.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
