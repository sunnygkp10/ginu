"""The one shared index, and the `EXTENSIONS_MODE` block (Extensions
design §2.4, §2.4.2, §5.1, §5.5).

Four kinds carry a use-when line and can match the same sentence. This
module is the only place that says which one wins, and the only place
that turns installed items into prompt text. Six areas build on it; none
of them re-derives the rules, the sections or the cap.

**Areas register rows, not lines.** The design's §2.4.1 calls each area's
contribution `index_lines()`, but the cap has to read `system` and
`products` off an item to decide what survives an overflow, and `list()`
and `get()` are dict surfaces — a pre-rendered string can do neither. So
`register_kind` takes a callable returning **rows** (the envelope dicts
§2.9 already defines), and the line shape lives here, once, where the
three sections and the cap can agree on it. That is the one deliberate
deviation from the brief's literal signature.

**A row's kind is printed.** §2.4.1 sketches `[you can delegate to these]`
holding agent, workflow and surface rows in one undifferentiated list —
but R3 makes the model prefer a workflow over an agent on a tie, and a
cross-area reference is `<kind>:<slug>` (§2.1.3), so a row whose kind is
invisible is a row that cannot be acted on. Rows are therefore grouped
under a one-word kind label inside each section: three extra lines, and
both R3 and the reference form become usable.

**A slug is shown only when it is not derivable.** Rows lead with `name`
as the design says (it is what gets said out loud, and `taskctl spawn
--role <name>` is name-keyed), with `(slug)` appended only when the slug
is not `slugify(name)` — which closes the rename gap without paying ~20
characters a row for the usual case.

**Skills are never in this block.** The CLI already lists every
`~/.claude/skills/<name>/SKILL.md` in every prompt it builds, in the main
session and in every worker (§2.4.1, §5.1). Restating them costs ~720
tokens for no new information and goes stale the moment a skill changes.
They are still registrable — `ext list --kind skill` and the landing
page's count want them — they are simply never rendered.

**The cap** (`EXT_INDEX_MAX_CHARS`, decision 2) bounds the index half of
the block, not the rules half: the rules are a fixed ~2.5k characters
that do not grow, and §5.1 sizes "the index half at 6,000 characters".
Past it the block keeps `system: true` items and items owned by the
workspace's active product, names the rest by name alone, and closes with
a line pointing at `ext list`. If even the names do not fit they become a
count, and the cap holds whatever accumulates (§5.5).

`counts()` publishes `index_chars` — the whole assembled block, which is
what Extensions actually costs in every prompt — so the number is a fact
on the landing page rather than an argument (§5.1, §5.5).
"""
from __future__ import annotations

import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from ..storage import paths
from .envelope import SLUG_RE, USE_WHEN_MAX, slugify

#: The cap on the index half of the block (§2.4.1, decision 2). One cap
#: over every kind together, never a budget per area.
EXT_INDEX_MAX_CHARS = 6000

#: `list` is a public name on this module; keep the builtin reachable.
_list = list

# ── the three sections ───────────────────────────────────────────────────
#
# Which section a kind lands in is the design's own classification of what
# can act on it (R1), never an area's choice, so it is stated here and an
# area cannot override it.

DELEGATE = "[you can delegate to these]"
REACH = "[you can reach these]"
WATCH = "[standing watches — not things to use]"

SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (DELEGATE, ("agent", "workflow", "surface")),
    (REACH, ("integration",)),
    (WATCH, ("trigger",)),
)

#: Rendered order for `list()` and `counts()`: the block's order first,
#: then the kinds that are never in the block.
_KIND_ORDER: tuple[str, ...] = (
    "agent", "workflow", "surface", "integration", "trigger", "skill", "vocab",
)

#: Kinds that are indexed but never rendered into the block, and why.
NOT_IN_BLOCK: dict[str, str] = {
    "skill": "the CLI lists every SKILL.md in every prompt it builds (§2.4.1)",
    "vocab": "vocabulary is an ASR layer, not something to route to (§4.2)",
}

#: The plural word printed above a kind's rows.
_LABEL: dict[str, str] = {
    "agent": "agents", "workflow": "workflows", "surface": "surfaces",
    "integration": "integrations", "trigger": "triggers",
}

# ── where the bytes live (§2.3) ──────────────────────────────────────────
#
# A prose body is markdown with frontmatter; everything else is YAML.

_DIRS: dict[str, tuple[str, str]] = {
    "agent": ("extensions/agents", ".md"),
    "trigger": ("extensions/triggers", ".yaml"),
    "integration": ("extensions/integrations", ".yaml"),
    "surface": ("extensions/surfaces", ".yaml"),
    "workflow": ("extensions/workflows", ".yaml"),
    "vocab": ("extensions/vocabulary", ".yaml"),
    "pack": ("extensions/packs", ".yaml"),
}


class UnknownKind(KeyError):
    """`path_for` was asked for a kind that has no home on disk. A
    `KeyError` because the caller asked for something that does not
    exist, and the message names what does."""

    def __str__(self) -> str:  # KeyError quotes its argument otherwise
        return self.args[0]


def path_for(kind: str, slug: str) -> Path:
    """Where this item's bytes live. Refuses a slug that is not a slug, so
    a name arriving where a slug was expected cannot walk out of the vault.

    A system agent's overlay lives at `extensions/agents/system/<slot>.md`
    and is keyed by slot rather than slug (§3.1.3); Agents resolves that
    one itself and this returns the ordinary item path.

    A skill is a directory, not a file: `extensions/skills/<slug>/SKILL.md`
    plus its resource files alongside (decision 4, overruling the design's
    original `~/.claude/skills` recommendation — the vault is the source of
    truth for every kind, skills included; `vori/extensions/adapters/
    claude_skills.py` is the adapter that syncs a skill out to the CLI's
    own directory, and it is not this function's concern).
    """
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise ValueError(
            f"{slug!r} is not a slug, so it has no path; a slug is lowercase "
            f"letters, digits and hyphens")
    if kind == "skill":
        return paths.vault() / "extensions" / "skills" / slug / "SKILL.md"
    try:
        directory, suffix = _DIRS[kind]
    except KeyError:
        raise UnknownKind(
            f"{kind!r} is not an extension kind; known kinds are "
            f"{', '.join(sorted([*_DIRS, 'skill']))}") from None
    return paths.vault() / directory / f"{slug}{suffix}"


# ── registration ─────────────────────────────────────────────────────────

@dataclass
class _Registration:
    kind: str
    rows: Callable[[], _list[dict[str, Any]]]
    actions: tuple[str, ...] = ()


_KINDS: dict[str, _Registration] = {}
_VERBS: dict[str, str] = {}
_ACTIVE_PRODUCT: str = ""


def register_kind(kind: str, rows: Callable[[], _list[dict[str, Any]]],
                  *, actions: Sequence[str] = ()) -> None:
    """An area declares itself. `rows()` is called every time the index is
    read — it is a view over the vault, never a cache this module owns.

    A row is the envelope §2.9 already defines. This module reads
    `kind, slug, name, use_when, enabled, system, products` and, for two
    kinds, one extra: a surface's `inputs` (list of names) and a trigger's
    `mode` (`"watching"` or `"hook"`). Every other key is carried through
    `list()` and `get()` untouched.

    `actions` are the verbs the area answers to, printed once in the
    grammar as `ext <kind> <action>`. Declare only what works today: a
    listed verb that is not wired is a verb the model will call and fail.

    Registering a kind twice replaces it. This is a view, not a state pen:
    the last registration wins, and there is no second-claim to catch
    because the kinds are a closed set.
    """
    _KINDS[kind] = _Registration(kind=kind, rows=rows, actions=tuple(actions))


def register_verb(verb: str, usage: str) -> None:
    """A cross-area verb line for the grammar — `pack`, `vocab`, `update`,
    `migrate` and the rest of §2.10 as each lands. Same discipline as
    `actions`: only what is wired."""
    _VERBS[verb] = usage


def unregister_kind(kind: str) -> None:
    _KINDS.pop(kind, None)


def reset() -> None:
    """Drop every registration. For tests, and for a session tearing down."""
    _KINDS.clear()
    _VERBS.clear()
    _seed_verbs()
    set_active_product("")


def _seed_verbs() -> None:
    # The two that work with zero areas registered (task 6).
    _VERBS["list"] = "ext list [--kind <kind>] — every item, with what it is for"
    _VERBS["show"] = "ext show <kind>:<slug> — one item in full"


_seed_verbs()


def set_active_product(slug: str) -> None:
    """The product the workspace is on. Its items survive the cap, so this
    is set once by whoever knows the workspace rather than threaded through
    every caller."""
    global _ACTIVE_PRODUCT
    _ACTIVE_PRODUCT = (slug or "").strip()


def active_product() -> str:
    return _ACTIVE_PRODUCT


# ── reading ──────────────────────────────────────────────────────────────

def _kinds_in_order() -> _list[str]:
    known = [k for k in _KIND_ORDER if k in _KINDS]
    return known + [k for k in _KINDS if k not in _KIND_ORDER]


def _rows_for(kind: str) -> _list[dict[str, Any]]:
    """One area's rows, or none of them. An area that cannot list itself
    must not take the session's prompt down with it — the prompt degrades
    to what still reads, and the area's own screen tells the truth about
    the failure through its query's `unavailable` (§5.4)."""
    reg = _KINDS.get(kind)
    if reg is None:
        return []
    try:
        rows = reg.rows()
    except Exception:
        return []
    if not isinstance(rows, _list):
        return []
    out: _list[dict[str, Any]] = []
    for r in rows:
        if isinstance(r, dict):
            row = dict(r)
            row["kind"] = kind
            out.append(row)
    return out


def list(kind: str | None = None) -> _list[dict[str, Any]]:
    """Every registered item, or one kind's. Disabled items are included:
    this is `ext list`, which shows what exists, not what the model may
    route to. Rows are copies — mutating one does not touch the vault."""
    if kind is not None:
        return _rows_for(kind)
    out: _list[dict[str, Any]] = []
    for k in _kinds_in_order():
        out.extend(_rows_for(k))
    return out


def get(kind: str, slug: str) -> dict[str, Any] | None:
    for row in _rows_for(kind):
        if row.get("slug") == slug:
            return row
    return None


def knows(kind: str) -> bool:
    """Whether an area for `kind` has registered at all.

    The difference between "there is no agent called that" and "nothing
    has told me what an agent is" matters to any caller that would refuse
    something over a missing item: `get()` returns `None` for both, and
    treating the second as the first turns a wiring gap into a wrong
    accusation. `references.what_references` already draws this line in
    prose ("`[]` is the honest answer, not a placeholder"); this is the
    same line, askable.
    """
    return kind in _KINDS


def counts() -> dict[str, Any]:
    """Per-kind counts for the landing page, plus the block's real size.

    `index_chars` is the whole assembled block — what Extensions costs in
    every prompt. `rows_chars` is the index half the cap governs, and
    `capped` says whether it bit (§5.1, §5.5).
    """
    out: dict[str, Any] = {k: len(_rows_for(k)) for k in _kinds_in_order()}
    body, capped = _index_text()
    out["rows_chars"] = len(body)
    out["capped"] = capped
    out["index_chars"] = len(extensions_mode())
    return out


# ── the block ────────────────────────────────────────────────────────────

EXTENSIONS_RULES = """\

## Extensions: what has been built here, and how to choose between them

Everything listed below is installed and real. An item is referred to as
`<kind>:<slug>` — the slug is its name lowercased with every run of
anything that is not a letter or digit turned into one hyphen, unless the
row shows a different slug in parentheses.

CHOOSING ONE — these rules are the whole of it, and none of them is a
judgement call:
- KIND IS DECIDED BY WHAT CAN ACT ON IT, never by what it is about. An
  AGENT is spawned, works in its own process and leaves a task. A WORKFLOW
  is run, keeps checkpoints and saved state, and leaves a run. A SURFACE
  is how an answer gets drawn on the screen. An INTEGRATION is somewhere
  to reach. A TRIGGER fires on its own.
- A SKILL IS NEVER A ROUTING DESTINATION, and skills are never listed here
  because they are already listed for you. Routing answers WHO does the
  work; a skill answers HOW, and is chosen by whoever is already working,
  once who is settled. Agent versus skill is therefore never a tie.
- A WORKFLOW BEATS AN AGENT ON A TIE. If a workflow matches and its inputs
  can be satisfied, run the workflow. A workflow that needs the agent will
  reach for it anyway; picking the agent instead silently drops the
  workflow's checkpoints, its saved state and its failure policy.
- A SURFACE NEVER COMPETES. It is chosen at output time, not at work time.
- AN EXPLICIT NAME BEATS ALL OF THIS. "Use the deploy skill" loads that
  skill even when a workflow also matches.
- NO MATCH means no skill and no workflow, but always an agent: fall back
  to the default agent and say out loud which one you picked. Somebody has
  to do the work; nobody has to follow a procedure.
- NEVER ASK WHICH ONE TO USE. Asking is reserved for installing something.
  Pick one, act, and say what you picked.
- A TRIGGER IS NEVER A ROUTING DESTINATION. Its rows are here so you can
  talk about one and not reinvent one. Whether a schedule is due is
  decided in code, on the tick.
- AN INTEGRATION IS NEVER A ROUTING DESTINATION either. It is named by an
  agent, a workflow step or a trigger's condition, and its rows say only
  what is reachable.

THE VERBS — `{taskctl} ext <area> <action> …`, one JSON line back:
"""


def _clip(text: Any, limit: int = USE_WHEN_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _display(row: dict[str, Any]) -> str:
    """`Name` — or `Name (slug)` when the slug cannot be derived from the
    name, which is what a rename leaves behind (§2.1.3)."""
    name = _clip(row.get("name") or row.get("slug") or "", 80)
    slug = str(row.get("slug") or "")
    if slug and slugify(name) != slug:
        return f"{name} ({slug})"
    return name


def _row_line(row: dict[str, Any]) -> str:
    kind = row.get("kind")
    head = _display(row)
    use_when = _clip(row.get("use_when"))
    if kind == "integration":
        return f"  {head}: {use_when}"
    line = f"  {head} — {use_when}"
    if kind == "surface":
        inputs = row.get("inputs") or []
        if isinstance(inputs, (_list, tuple)) and inputs:
            line += " — inputs: " + ", ".join(str(i) for i in inputs)
    elif kind == "trigger":
        mode = str(row.get("mode") or "watching")
        line += f" [{mode}]"
    return line


def _routable(row: dict[str, Any]) -> bool:
    """A paused item is not offered (PR-19), and neither is one with no
    use-when — it renders on its own screen marked incomplete and is not
    offered to the router (§2.1.2)."""
    if row.get("enabled") is False:
        return False
    return bool(_clip(row.get("use_when")))


def _survives_cap(row: dict[str, Any]) -> bool:
    if row.get("system") is True:
        return True
    product = _ACTIVE_PRODUCT
    if not product:
        return False
    products = row.get("products") or []
    return isinstance(products, (_list, tuple)) and product in products


def _plan() -> _list[tuple[str, str, _list[dict[str, Any]]]]:
    """(section heading, kind, routable rows) in render order."""
    out: _list[tuple[str, str, _list[dict[str, Any]]]] = []
    for heading, kinds in SECTIONS:
        for kind in kinds:
            if kind in NOT_IN_BLOCK:
                continue
            rows = [r for r in _rows_for(kind) if _routable(r)]
            if rows:
                out.append((heading, kind, rows))
    return out


def _render(groups: Sequence[tuple[str, str, _list[dict[str, Any]],
                                   _list[dict[str, Any]]]],
            hidden: int, taskctl: str) -> str:
    """`groups` is (heading, kind, full rows, name-only rows). `hidden` is
    how many were dropped entirely because even their names did not fit."""
    lines: _list[str] = []
    heading = None
    demoted = hidden > 0
    for head, kind, full, named in groups:
        if not full and not named:
            continue
        if head != heading:
            lines.append("")
            lines.append(head)
            heading = head
        lines.append(f"{_LABEL.get(kind, kind)}:")
        lines.extend(_row_line(r) for r in full)
        if named:
            demoted = True
            lines.extend(textwrap.wrap(
                "by name only: " + ", ".join(_display(r) for r in named),
                width=76, initial_indent="  ", subsequent_indent="    ",
                break_long_words=False, break_on_hyphens=False))
    if hidden:
        lines.append(f"  … and {hidden} more not shown")
    if demoted:
        lines.append("")
        lines.append(f"That is every name, but not every use-when — "
                     f"`{taskctl} ext list` has them all.")
    return "\n".join(lines).strip("\n")


def _index_text(taskctl: str | None = None) -> tuple[str, bool]:
    """The three headed sections, inside the cap. Returns (text, capped).

    Reduction happens in stages, each one keeping `system` items and the
    active product's items: full rows for everything → full rows for those
    two plus the rest by name → names dropped to a count → in the
    pathological case where the kept rows alone overflow, kept rows
    dropped to a count too. The cap holds however many accumulate (§5.5).
    """
    if taskctl is None:
        taskctl = _taskctl()
    plan = _plan()
    if not plan:
        return "", False

    full_all = [(h, k, rows, []) for h, k, rows in plan]
    text = _render(full_all, 0, taskctl)
    if len(text) <= EXT_INDEX_MAX_CHARS:
        return text, False

    groups: _list[tuple[str, str, _list[dict[str, Any]], _list[dict[str, Any]]]] = []
    for heading, kind, rows in plan:
        keep = [r for r in rows if _survives_cap(r)]
        rest = [r for r in rows if not _survives_cap(r)]
        groups.append((heading, kind, keep, rest))

    hidden = 0
    text = _render(groups, hidden, taskctl)
    # Drop names from the end, then kept rows from the end, one at a time,
    # rather than guessing a budget: the row lengths are not uniform.
    # Dropping from the end means the standing watches go before the
    # integrations, and the things that can actually be delegated to go
    # last — the reverse of how much a missing row costs.
    for column in (3, 2):
        while len(text) > EXT_INDEX_MAX_CHARS:
            for i in range(len(groups) - 1, -1, -1):
                bucket = groups[i][column]
                if bucket:
                    bucket.pop()
                    hidden += 1
                    break
            else:
                break
            text = _render(groups, hidden, taskctl)
    return text, True


def _taskctl(python_bin: str | None = None) -> str:
    return f"{python_bin or sys.executable} -m vori.taskctl"


def _grammar(taskctl: str) -> str:
    lines = [f"- {taskctl} {usage}" for usage in _VERBS.values()]
    for kind in _kinds_in_order():
        actions = _KINDS[kind].actions
        if actions:
            lines.append(f"- {taskctl} ext {kind} " + "|".join(actions))
    return "\n".join(lines)


def extensions_mode(python_bin: str | None = None) -> str:
    """The whole `EXTENSIONS_MODE` block: the shared rules once, the verb
    grammar once, then the three headed sections (§2.4.1).

    Empty when nothing is routable. The rules exist to choose *between*
    installed things, and paying ~600 standing tokens to disambiguate an
    empty list is exactly the cost §5.1 is careful about. The caller
    appends this the way `work_prompt` is appended, and appending nothing
    is the correct answer for a machine with no extensions on it.
    """
    taskctl = _taskctl(python_bin)
    body, _capped = _index_text(taskctl)
    if not body:
        return ""
    return (EXTENSIONS_RULES.format(taskctl=taskctl)
            + _grammar(taskctl) + "\n\n" + body + "\n")
