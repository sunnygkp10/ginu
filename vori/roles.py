"""The team: a fixed spine of (model tier, mandate) plus the names the
VAULT puts on top — the single source of truth for.

"Worker" is a machine word; the user runs a team, and the vocabulary has to say
so. The rule that keeps it from being decoration: a role must carry real
information. Six SLOTS below are the real distinction that already exists —
a `models` tier, and whether the thing may touch the workspace's deliverable
at all — so picking a role IS picking the tier, and the two cannot drift
apart.
**Where the words come from (Extensions decision 6): one single
source of truth.** The vault holds all six system agents as ordinary
(locked) items at `extensions/agents/<slot>.md`, and this module reads their
`name` from there. There is no second writer and no overlay: renaming
"analyst" in the Agents tab is what changes what `--role analyst` resolves
to. The two domain vocabularies this file used to ship (software, content)
survive only as SEED PRESETS — words a brand-new vault's six files are
created with — and are never consulted again once the vault exists. The
per-workspace primer no longer carries a vocabulary at all.

The implementation trap decision 6 pins: **all code keys off the SLOT**, the
file's slug, never the display name. The name is a label the user owns; the
slot is the identity, and its tier and mandate come from `_SPINE` below, so
a rename cannot move them.

**The user's own agents are role words too (task 11, `agentspawn`).** The
table this module hands out is the six plus every enabled non-system agent
in the vault, in ONE namespace: `--role <word>` is what a person says, and
they do not know or care which half a word came from. What differs is where
the facts come from — a spine role's tier and mandate are read off `_SPINE`,
a user agent's off its own (already validated) file, because decision 7
lets one take any of the nine `tier` × `mandate` pairs including the three
no spine role occupies. A user agent's `Role.slot` is therefore only a
LABEL, and `""` for those three; its identity is `Role.slug`, its own file's.
Anything listing vori's own team goes through `ordered()`, which filters to
the spine, so a user agent can never displace one of the six.

Nothing here changes the backend. This is the naming layer on top of
`models.py`'s tiers and `workers.py`'s spawn/permission plumbing.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from typing import Any

from . import models, primer

# -- the spine: fixed, universal, never named directly by a workspace ------
#
# Every vocabulary word has to land on exactly one of these six slots. The
# slot is where the tier and the mandate actually live — a vocabulary only
# ever supplies a WORD and, optionally, how to say it out loud.

MECHANICAL = "mechanical"
STANDARD = "standard"
HARD = "hard"
DIAGNOSE = "diagnose"
VERIFY = "verify"
WRITEUP = "writeup"

SLOTS = (MECHANICAL, STANDARD, HARD, DIAGNOSE, VERIFY, WRITEUP)

# Mandates: what the slot's hands are allowed to do.
CODE = "code"            # touches the deliverable — mechanically or not
TESTS = "tests"           # verifies the deliverable; doesn't produce it
READ_ONLY = "read_only"  # investigates or writes ABOUT it; never touches it


@dataclass(frozen=True)
class _Slot:
    tier: str      # a vori.models tier
    mandate: str
    work: str       # one-line, domain-neutral description of the work


_SPINE: dict[str, _Slot] = {
    MECHANICAL: _Slot(
        models.LIGHT, CODE,
        "mechanical: applying a known change, running a known routine — no "
        "judgement calls"),
    STANDARD: _Slot(
        models.STANDARD, CODE,
        "ordinary production work: build or write the thing, solve the "
        "immediate problem"),
    HARD: _Slot(
        models.DEEP, CODE,
        "hard judgement work: subtle problems, real design or creative "
        "decisions"),
    DIAGNOSE: _Slot(
        models.DEEP, READ_ONLY,
        "diagnosing a live problem: read, correlate, explain what's wrong "
        "and why"),
    VERIFY: _Slot(
        models.STANDARD, TESTS,
        "verification: prove a fix or claim holds by checking it directly"),
    WRITEUP: _Slot(
        models.STANDARD, READ_ONLY,
        "writing up specs, notes, or decisions — describing the change "
        "precisely enough for someone else to make it"),
}

# Tier collisions happen (three slots run at STANDARD, two at DEEP) — this
# says which slot a bare tier, with no role attached, should be read as.
# CODE wins over READ_ONLY/TESTS at the same tier: a plain `--model opus`
# spawn with no `--role` is far more often "hard code work" than "on-call".
_TIER_TO_SLOT = {
    models.LIGHT: MECHANICAL,
    models.STANDARD: STANDARD,
    models.DEEP: HARD,
    models.APEX: HARD,
}


def slot_for(tier: str, mandate: str) -> str:
    """The spine slot whose fixed `(tier, mandate)` pair matches, or `""`.

    Decision 7: a user agent may take any of the nine tier×mandate pairs,
    but only six of them are one of the six fixed slots above — the other
    three (`light`+`tests`, `deep`+`tests`, `light`+`read_only`) are a
    deliberate step off the spine. This is the reverse lookup the Agents
    create form's computed slot label (decision 7a) needs; it never returns
    a slug for one of those three, on purpose. Empty, never `None`: a user
    agent's own `Role.slot` already spells "no slot" that way, and a caller
    that has to remember which of two absent values it is holding is a bug
    waiting to happen."""
    for slot, s in _SPINE.items():
        if s.tier == tier and s.mandate == mandate:
            return slot
    return ""


@dataclass(frozen=True)
class Role:
    word: str        # the vocabulary's own spelling, e.g. "senior SDE"
    slot: str
    tier: str
    mandate: str
    work: str          # copied from the slot, for callers that never touch _SPINE
    brief: str          # appended to the worker's own system prompt
    spoken: str          # how the orchestrator names one out loud
    # -- the vault definition behind the word (task 11, `agentspawn`) -------
    # `slug` is the IDENTITY decision 6 pins: the slot for one of the six,
    # the agent's own file slug for a user agent. `slot` on a user agent is
    # only ever a LABEL — the spine pair its tier×mandate happens to land
    # on, or `""` for the three pairs no spine role occupies (decision 7).
    slug: str = ""
    system: bool = False
    body: str = ""                    # inlined into the worker's system prompt
    tools: tuple[str, ...] = ()        # allow-list; `()` = no extra restriction
    products: tuple[str, ...] = ()     # whose declared context gets inlined
    # The widest Ginu permission mode this role may run under (permission-
    # modes design §3.2). Empty = the default for its mandate
    # (`ceiling_of`). Only a user agent stores one; spine roles are fixed.
    ceiling: str = ""


def ceiling_of(role: "Role | None") -> str:
    """A role's permission ceiling: its own, else by mandate — read-only
    roles `read_only`, everyone else `full_auto` (the user's mode is then
    the real limit). No role at all is `full_auto`."""
    from . import permissions
    if role is None:
        return permissions.FULL_AUTO
    own = permissions.normalize_mode(role.ceiling) if role.ceiling else None
    if own:
        return own
    return (permissions.READ_ONLY if role.mandate == READ_ONLY
            else permissions.FULL_AUTO)


def effective_mode(user_mode: str, role: "Role | None") -> str:
    """The mode a worker actually runs under: the narrower of the user's
    mode and its role's ceiling (§3.1) — never wider than the user.

    One exception, by design (§3.2): a READ_ONLY-mandate role whose ceiling
    is the mandate's own default. Its narrowing is the mandate, enforced
    by the gate ahead of the policy, which still lets it write its own
    docs/notes/decisions; running it under Read only would refuse those
    too and take away the role's whole job. So it runs under the user's
    mode, and the mandate does the narrowing. The ceiling shown for it in
    Settings stays `read_only`, which is what it is in effect."""
    from . import permissions
    user = permissions.normalize_mode(user_mode) or permissions.ASK_MODE
    if role is not None and role.mandate == READ_ONLY and not role.ceiling:
        return user
    return permissions.min_mode(user, ceiling_of(role))


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def _mandate_note(mandate: str) -> str:
    """What a mandate means in the second person — the half of a brief that
    is about the hands, not the name. Kept apart from `_brief` because a
    seeded agent's stored body must say this WITHOUT naming the role: the
    user may rename the role, and a body that opens "You are an analyst"
    would then be a lie on disk.

    Keyed on the mandate rather than the slot because a USER agent has a
    mandate and no slot (decision 7 allows all nine tier×mandate pairs,
    three of which no spine role occupies).
    """
    if mandate == TESTS:
        return ("Don't change the thing you're checking — if it's wrong, "
                "say so in the handover instead of fixing it yourself.")
    if mandate == READ_ONLY:
        return ("You do NOT make the change yourself — no edits to the "
                "deliverable, however small or obvious it looks. You MAY "
                "write documentation: notes, specs, or decisions as files "
                "under docs/, decisions/, notes/, or scratch/ in your "
                "workspace (.md/.txt/.rst) — for the writeup role that IS "
                "the job, don't just describe the file in the handover, "
                "actually write it. Anything else you found — and anything "
                "that isn't a write-up file — goes in the handover for "
                "someone else to act on.")
    return ""


def _brief(spoken: str, s: _Slot) -> str:
    text = f"You are {spoken} on this team: {s.work}."
    note = _mandate_note(s.mandate)
    return f"{text} {note}" if note else text


def _brief_from_body(spoken: str, body: str, mandate: str, work: str) -> str:
    """The prompt segment for an agent that HAS a stored body (design §3.1.4,
    task 11): the identity line, composed fresh from whatever the agent is
    called right now, then the body verbatim.

    The body is the authored half and the only half the user can edit, so it
    is never paraphrased. The mandate note is appended only when the body
    does not already carry it — the six seeded system bodies do (they are
    built from this same string in `system_agent_seeds`), a hand-written user
    agent almost never will, and a read-only worker that was never told it is
    read-only meets the harness gate as a surprise.
    """
    parts = [f"You are {spoken} on this team."]
    text = (body or "").strip() or (f"The work: {work}." if work else "")
    if text:
        parts.append(text)
    note = _mandate_note(mandate)
    if note and note not in text:
        parts.append(note)
    return "\n\n".join(parts)


def _vocabulary(words: dict[str, tuple[str, str | None]]) -> dict[str, Role]:
    """`word -> (slot, spoken-or-None)` into a validated role table.
    Loud failure, on purpose : a word naming
    a slot outside the fixed six raises immediately, and so does a
    vocabulary that leaves a slot uncovered — either one means an agent
    could get spawned with no real tier or mandate behind its label, which
    is exactly the drift the whole design exists to rule out. This is the
    ONE place that check lives, so both the built-ins below and a
    janitor-authored primer go through it.
    """
    out: dict[str, Role] = {}
    seen_slots: dict[str, str] = {}
    for word, (slot, spoken) in words.items():
        if slot not in _SPINE:
            raise ValueError(
                f"role {word!r} names an unknown slot {slot!r} — must be "
                f"one of {', '.join(SLOTS)}")
        if slot in seen_slots:
            raise ValueError(
                f"roles {seen_slots[slot]!r} and {word!r} both claim the "
                f"{slot!r} slot — a vocabulary needs exactly one word per slot")
        seen_slots[slot] = word
        s = _SPINE[slot]
        spoken = spoken or f"{_article(word)} {word}"
        out[word.strip().lower()] = Role(
            word=word, slot=slot, tier=s.tier, mandate=s.mandate,
            work=s.work, spoken=spoken, brief=_brief(spoken, s),
            slug=slot, system=True)
    missing = set(SLOTS) - set(seen_slots)
    if missing:
        raise ValueError(
            f"vocabulary is missing a role for: {', '.join(sorted(missing))}")
    return out


def from_spec(spec: dict) -> dict[str, Role]:
    """A raw table spec: word -> slot name, or word -> {"slot": ...,
    "spoken": "..."} for a hand-phrased opener. The one door for a caller
    supplying its own table outright; it goes through the same validation
    as everything else — see `_vocabulary`."""
    words: dict[str, tuple[str, str | None]] = {}
    for word, entry in spec.items():
        if isinstance(entry, str):
            words[word] = (entry, None)
        else:
            words[word] = (entry.get("slot", ""), entry.get("spoken"))
    return _vocabulary(words)


# -- seed presets: the words a BRAND-NEW vault's six files are created with --
#
# Not a runtime fallback and not an override: once the vault holds the six
# system agents, the vault is the only source of names (decision 6). These
# exist so a fresh vault in a workspace vori has already classified starts
# with words that fit it, instead of the user renaming six agents by hand.

SOFTWARE = "software"
CONTENT = "content"
GENERIC = "generic"

# The generic-preset rule matters here: it must never invent a job title
# for a domain nobody has looked at yet, which is why it stays deliberately
# bland rather than guessing "SDE" for an unknown workspace.
_PRESET_WORDS: dict[str, dict[str, tuple[str, str | None]]] = {
    SOFTWARE: {
        "intern": (MECHANICAL, "the intern"),
        "SDE": (STANDARD, "an SDE"),
        "senior SDE": (HARD, "a senior SDE"),
        "on-call": (DIAGNOSE, "someone on-call"),
        "SDET": (VERIFY, "an SDET"),
        "PM": (WRITEUP, "a PM"),
    },
    CONTENT: {
        "assistant": (MECHANICAL, "the assistant"),
        "writer": (STANDARD, "a writer"),
        "producer": (HARD, "a producer"),
        "researcher": (DIAGNOSE, "a researcher"),
        "reviewer": (VERIFY, "a reviewer"),
        "editor": (WRITEUP, "an editor"),
    },
    GENERIC: {
        "assistant": (MECHANICAL, "the assistant"),
        "specialist": (STANDARD, "a specialist"),
        "lead": (HARD, "a lead"),
        "analyst": (DIAGNOSE, "an analyst"),
        "reviewer": (VERIFY, "a reviewer"),
        "planner": (WRITEUP, "a planner"),
    },
}

DEFAULT_PRESET = GENERIC

#: Built once: the words a vault with no system agents on disk falls back to,
#: and the same words a fresh vault is ordinarily seeded with.
_GENERIC_TABLE: dict[str, Role] = _vocabulary(_PRESET_WORDS[GENERIC])

#: One line per slot for the shared index's `name — use_when` row (task 5).
#: Domain-neutral on purpose: the user renames the agent, not this.
_SEED_USE_WHEN: dict[str, str] = {
    MECHANICAL: "a known change or a known routine — no judgement calls",
    STANDARD: "ordinary production work: build or write the thing",
    HARD: "subtle problems, real design or creative decisions",
    DIAGNOSE: "a live problem to read, correlate and explain — never fixed here",
    VERIFY: "proving a fix or a claim holds by checking it directly",
    WRITEUP: "writing up a spec, a note or a decision for someone else to act on",
}


def default_vocabulary() -> dict[str, Role]:
    """The domain-neutral table: what role names mean before a vault exists
    to say otherwise. Never raises."""
    return _GENERIC_TABLE


# -- seeding the vault's six system agents (once, at vault creation) --------

def seed_preset(workspace: str = "") -> str:
    """Which preset a fresh vault's six agents take their words from.
    The janitor's own classification of the workspace (`kind` 's per-workspace
    JSON) when it has made one, otherwise the domain-neutral preset. Read ONCE,
    at vault creation: after that the vault holds the names and this is never consulted
    again, so re-classifying a workspace later does not silently rename
    anything the user can see.
    """
    data = primer.load(workspace) or {}
    kind = str(data.get("kind") or "").strip().lower()
    return kind if kind in _PRESET_WORDS else DEFAULT_PRESET


def system_agent_seeds(preset: str | None = None) -> list[dict[str, Any]]:
    """The six system agents a vault is created holding — one per slot, in
    spine order, as `vori.extensions.agents` field dicts.

    `slug` is the slot, and it is the identity: `system: true` locks
    `tier`, `mandate`, `tools` and `slug` (AG-6), leaving the user free to
    rename the agent and extend its body. The body deliberately never names
    the role, so a rename cannot make it stale.
    """
    if preset is None:
        from .config import CFG
        preset = seed_preset(CFG.WORKDIR or os.getcwd())
    words = _PRESET_WORDS.get(preset) or _PRESET_WORDS[DEFAULT_PRESET]
    by_slot = {slot: (word, spoken) for word, (slot, spoken) in words.items()}
    out: list[dict[str, Any]] = []
    for slot in SLOTS:
        word, spoken = by_slot[slot]
        s = _SPINE[slot]
        note = _mandate_note(s.mandate)
        out.append({
            "slug": slot,
            "name": word,
            "use_when": _SEED_USE_WHEN[slot],
            "system": True,
            "enabled": True,
            "tier": s.tier,
            "mandate": s.mandate,
            "spoken": spoken or f"{_article(word)} {word}",
            "body": f"The work: {s.work}." + (f"\n\n{note}" if note else ""),
        })
    return out


# -- resolving the ACTIVE table: the vault's six system agents --------------

_cached: tuple[Any, dict[str, Role]] | None = None


#: "the assistant", "an SDE" — the shape a spoken phrase takes when it is
#: just the agent's name said out loud, as opposed to one the user wrote.
_BARE_SPOKEN = re.compile(r"^(?:the|a|an)\s+(.+)$", re.IGNORECASE)


def _spoken_for(name: str, stored: str) -> str | None:
    """The agent's stored `spoken` phrase, or `None` to let `_vocabulary`
    derive one from the name.

    Renaming an agent is allowed to leave `spoken` behind (AG-6 makes them
    two editable fields), and a worker briefed "You are an analyst" by an
    agent the user renamed to "detective" is the kind of stale label this
    whole design exists to rule out. So a phrase that is just a determiner
    plus some OTHER word is treated as left over from the old name; a
    phrase the user actually composed ("someone on-call") is never
    second-guessed.
    """
    stored = (stored or "").strip()
    if not stored:
        return None
    m = _BARE_SPOKEN.match(stored)
    if m and m.group(1).strip().lower() != name.strip().lower():
        return None
    return stored


def _tuple_of(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(v).strip() for v in value if str(v).strip())


def _with_definition(role: Role, row: dict[str, Any]) -> Role:
    """A spine role, plus the parts of its vault file that only the SPAWN
    path reads (task 11): the body it inlines, the tools it may use, the
    products whose declared context comes with it. Tier and mandate are
    deliberately NOT re-read here — `_vault_table` takes those from the
    spine so a file that somehow disagrees cannot move them."""
    body = str(row.get("body") or "")
    return replace(
        role,
        body=body,
        tools=_tuple_of(row.get("tools")),
        products=_tuple_of(row.get("products")),
        brief=_brief_from_body(role.spoken, body, role.mandate, role.work),
    )


def _user_role(row: dict[str, Any]) -> Role | None:
    """One non-system agent as a role. `slug` is the file's own slug — the
    identity — and `slot` is only the label its tier×mandate pair happens to
    land on, `""` for the three pairs no spine role occupies (decision 7).

    A tier or mandate the spine does not recognise is refused rather than
    guessed: the agent's own area module already validates both on write, so
    a row that fails here has been hand-edited on disk, and a spawn at a tier
    nobody chose is worse than a word that does not resolve.
    """
    from .extensions import agents as ext_agents

    slug = str(row.get("slug") or "").strip()
    name = str(row.get("name") or "").strip()
    if not slug or not name:
        return None
    tier = str(row.get("tier") or ext_agents.DEFAULT_TIER)
    mandate = str(row.get("mandate") or ext_agents.DEFAULT_MANDATE)
    if tier not in ext_agents.TIERS or mandate not in (CODE, TESTS, READ_ONLY):
        return None
    slot = slot_for(tier, mandate)
    work = str(row.get("use_when") or "").strip() or (
        _SPINE[slot].work if slot else "")
    spoken = (_spoken_for(name, str(row.get("spoken") or ""))
              or f"{_article(name)} {name}")
    body = str(row.get("body") or "")
    return Role(
        word=name, slot=slot, tier=tier, mandate=mandate, work=work,
        spoken=spoken, brief=_brief_from_body(spoken, body, mandate, work),
        slug=slug, system=False, body=body,
        tools=_tuple_of(row.get("tools")),
        products=_tuple_of(row.get("products")),
        ceiling=_ceiling_field(row.get("ceiling")))


def _ceiling_field(value: Any) -> str:
    """A stored ceiling, validated; anything that is not a Ginu mode id is
    no ceiling at all (the mandate default), never a guess."""
    from . import permissions
    v = str(value or "").strip()
    return v if v in permissions.MODES else ""


def _vault_table() -> dict[str, Role] | None:
    """The role table the vault's agents describe, or `None` when the vault
    has no SYSTEM agents on disk yet (no vault, or one created before the
    Agents area existed) — the caller falls back to the generic words, which
    is exactly what the vault would have been seeded with.

    The six spine agents first, then the user's own on top (task 11): one
    merged table, because `--role <word>` is one namespace and a person
    saying "give it to the code reviewer" does not know or care which half
    of the table the word came from. Agent names are already unique
    case-insensitively across every file (`agents._collision`), so the merge
    cannot collide; if one ever did, the spine wins — the six must stay
    spawnable whatever else is on disk.

    A system role's tier and mandate come from `_SPINE[slot]`, never from
    the file: the file's copies are locked to the same values, but reading
    the slot makes "a rename never moves the tier" structural rather than
    merely enforced. A user agent has no slot to read from, so its own
    (validated) fields are the source.

    A slot with no file on disk takes the generic word rather than leaving
    the table short — a table missing a slot means a spawn with no tier
    behind its label, and half a team is worse than a default one.
    """
    from .extensions import agents as ext_agents

    words: dict[str, tuple[str, str | None]] = {}
    by_slot: dict[str, dict[str, Any]] = {}
    users: list[Role] = []
    taken: set[str] = set()
    found = False
    rows = ext_agents.list_agents()
    # The spine first, in its own pass, so that "the six win a collision" is
    # true of the code and not just of the docstring — `list_agents` is in
    # slug order, and a user agent whose slug sorts earlier would otherwise
    # take a name one of the six needs.
    for row in rows:
        slug = str(row.get("slug") or "")
        name = str(row.get("name") or "").strip()
        if row.get("system") is not True or slug not in _SPINE:
            continue
        if not name or name.lower() in taken:
            continue
        found = True
        taken.add(name.lower())
        by_slot[slug] = row
        words[name] = (slug, _spoken_for(name, str(row.get("spoken") or "")))
    if not found:
        return None
    for row in rows:
        if row.get("system") is True:
            continue
        name = str(row.get("name") or "").strip()
        if not name or name.lower() in taken:
            continue
        # A disabled agent is a paused one: it stays on the screen and keeps
        # its file, but it is not a word `--role` answers to. The six are
        # never filtered this way — the table has to cover every slot.
        if row.get("enabled") is False:
            continue
        role = _user_role(row)
        if role is not None:
            taken.add(name.lower())
            users.append(role)
    covered = {slot for slot, _ in words.values()}
    for slot in SLOTS:
        if slot in covered:
            continue
        # `slot` and `<slot>-role` are the escape hatches for the one case
        # that would otherwise raise: the generic word for a missing slot
        # is already some other agent's name.
        for candidate in (_generic_word(slot), slot, f"{slot}-role"):
            if candidate.lower() not in taken:
                words[candidate] = (slot, None)
                taken.add(candidate.lower())
                break
    table = _vocabulary(words)
    for key, role in list(table.items()):
        row = by_slot.get(role.slot)
        if row is not None:
            table[key] = _with_definition(role, row)
    for role in users:
        table.setdefault(role.word.strip().lower(), role)
    return table


def disabled_agent(word: str) -> str | None:
    """The name of a DISABLED user agent matching `word`, or `None`. Only so
    a spawn refused for an unknown role can say the true reason when there is
    a better one than "unknown"."""
    from .extensions import agents as ext_agents

    wanted = (word or "").strip().lower()
    if not wanted:
        return None
    try:
        rows = ext_agents.list_agents()
    except Exception:
        return None
    for row in rows:
        if row.get("system") is True or row.get("enabled") is not False:
            continue
        name = str(row.get("name") or "").strip()
        if name.lower() == wanted or str(row.get("slug") or "").lower() == wanted:
            return name or str(row.get("slug") or "")
    return None


def _generic_word(slot: str) -> str:
    for r in _GENERIC_TABLE.values():
        if r.slot == slot:
            return r.word
    return slot


def from_vault() -> dict[str, Role] | None:
    """`_vault_table()`, memoised against the agent files' own timestamps.

    Role resolution runs on every spawn AND on every status read of every
    task, so re-parsing six YAML frontmatters per record is worth avoiding;
    the fingerprint changes the instant any agent file does, so a rename is
    still visible immediately.
    """
    global _cached
    from .extensions import agents as ext_agents

    try:
        fingerprint = ext_agents.fingerprint()
        if _cached is not None and _cached[0] == fingerprint:
            return _cached[1]
        table = _vault_table()
    except Exception:
        # Deliberately not loud, and the ONE place in this module that
        # isn't. `_vocabulary`'s loud failure protects a WRITE — a bad
        # table must never be saved. This is the read on the spawn path,
        # where the alternative to a domain-neutral default is that
        # nothing on this machine can be delegated at all.
        return None
    if table is not None:
        _cached = (fingerprint, table)
    return table


def for_workspace(workspace: str, override: str | dict | None = None
                   ) -> dict[str, Role]:
    """The role table to use right now.

    The vault's six system agents plus the user's own enabled agents, all by
    name, in one namespace (decision 6, task 11). `workspace` no
    longer selects anything — the vault is one per user, not one per
    workspace — but every call site still says which workspace it means,
    and the janitor's classification of it still chooses the words a fresh
    vault is seeded with.

    `override` is a raw table spec (`from_spec`) for a caller supplying its
    own table outright. A preset NAME is refused: a preset is a seed-time
    default, and honouring one here would be a second source of names that
    silently disagrees with what the Agents tab shows.
    """
    if override is not None:
        if isinstance(override, str):
            raise ValueError(
                f"{override!r} is a seed preset, not a runtime table — the "
                f"vault's agents are the source of role names; rename them "
                f"in Extensions → Agents")
        return from_spec(override)
    return from_vault() or default_vocabulary()


def ordered(table: dict[str, Role]) -> list[Role]:
    """The table's SPINE roles in spine order (cheap/mechanical to
    read-only), for anything rendering the whole team rather than looking up
    one word.

    User agents are excluded on purpose (task 11): decision 7 lets one take
    any tier×mandate pair, including the six the spine already occupies, so
    a user agent at deep+read_only carries `slot == "diagnose"` as a label —
    and a `{slot: role}` map built without this filter would let that label
    quietly replace vori's own analyst in every list of the team."""
    by_slot = {r.slot: r for r in table.values() if r.system}
    return [by_slot[s] for s in SLOTS if s in by_slot]


def user_agents(table: dict[str, Role]) -> list[Role]:
    """The other half of `ordered`: the user's own agents, by name. Their
    slot is a label, so they sort alphabetically rather than by spine."""
    return sorted((r for r in table.values() if not r.system),
                  key=lambda r: r.word.lower())


# -- per-role lookups, all against a supplied table --------------------------
# No function here defaults to a hidden global vocabulary; the caller always
# says which table it means; `default_vocabulary()` is available when the
# caller genuinely wants the fallback.

def get(word: str, table: dict[str, Role]) -> Role | None:
    """Resolve a spawn/edit door's role key against `table` — the word
    first, the slug second (task-core step 9a). A binding minted by a door
    that already has the id (the board, per decision 0035) submits the
    slug; a person or a script still says the word, and the word must keep
    meaning what it always has. So the word match runs first and wins on
    any tie — a slug that happens to spell the same as somebody else's word
    must never steal what that word resolves to. Built fresh each call: the
    table is a handful of rows, not worth a second index kept in sync."""
    key = (word or "").strip().lower()
    if not key:
        return None
    role = table.get(key)
    if role is not None:
        return role
    for r in table.values():
        if r.slug.strip().lower() == key:
            return r
    return None


def tier_for(word: str, table: dict[str, Role]) -> str | None:
    r = get(word, table)
    return r.tier if r else None


def is_read_only(word: str, table: dict[str, Role]) -> bool:
    r = get(word, table)
    return r is not None and r.mandate == READ_ONLY


def _tier_of_spec(model_spec: str) -> str:
    """The tier a spawn-time `model` spec resolves to. `models.tier_for_spec`
    now owns the logic — kept here as the name every caller in this module
    already uses."""
    return models.tier_for_spec(model_spec)


def infer(model_spec: str, table: dict[str, Role]) -> str:
    """A role word for a record that has none — the tier its `model` field
    resolves to, mapped back to the slot that ordinarily runs there, then to
    whichever word this table uses for that slot.

    Spine roles only, for `ordered`'s reason: a user agent may share a slot
    label, and a record with no role of its own belongs to vori's own team,
    not to whichever agent the user happened to build at that tier."""
    slot = _TIER_TO_SLOT.get(_tier_of_spec(model_spec), STANDARD)
    for r in table.values():
        if r.system and r.slot == slot:
            return r.word
    # A table that passed `_vocabulary` always covers every slot; this is
    # only reachable with a hand-built table that skipped validation.
    return next(iter(table.values())).word if table else ""
