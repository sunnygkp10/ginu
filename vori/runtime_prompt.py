"""The runtime prompt: learned behaviour rules, per engine, appended to the
main brain's system prompt.

The core prompt is one text for every engine, and engines read it
differently — Codex under-delegates on the same words Claude follows. Rather
than restrict the main brain, the balance is learned from the user's own
corrections (the dreamer's `runtime-rules` stage) or written by hand in
Settings › Engine › Rules, and kept here, one file per engine.

Three things this module guarantees in code, on every path in and out:

- **scope** — an engine's rules are its own file; an unknown engine refuses
  rather than borrowing another's
- **the cap** — the rendered block never exceeds `CAP_TOKENS`, whoever wrote
  the file and however
- **safety** — a rule may adjust behaviour only. `check_rule` refuses any
  text that touches permissions, consent, the serious-action list, the
  outside world, or the prompt itself; the block sits after the core
  prompt under a header that makes it subordinate.

Nothing here reaches a live process. `render()` is read when a bridge is
built or a context swap happens (session.py), so a change lands at the next
natural boundary and the cached prefix of a running conversation is kept.
"""
from __future__ import annotations

import json
import math
import re
import threading
import uuid
from typing import Any

from .storage import logs, paths
from .storage.schema import utcnow

#: the per-engine ceiling on the rendered block, header included
CAP_TOKENS = 800
#: characters per token for the estimate. Pessimistic for English (~4) on
#: purpose: no single tokenizer covers every engine, and the cap must hold
#: on all of them, so it errs towards counting more
CHARS_PER_TOKEN = 3.5
#: one rule is one line, and short
MAX_RULE_CHARS = 280

SOURCES = ("seed", "dreamer", "user")
CHANGE_LOG = "dreamer/runtime-rules.jsonl"

_lock = threading.RLock()

#: Starter rules, so a new user does not have to correct the same thing three
#: times first. Ids are fixed here, minted once (decision 0035). Codex only:
#: it is the engine seen holding the voice line.
SEED: dict[str, list[dict[str, Any]]] = {
    "codex": [{
        "id": "rr_seed_codex_delegate",
        "text": ("Give the team any work with tools that will take more than "
                 "a few seconds: multi-file edits, builds, tests, searches, "
                 "multi-step jobs. Keep talking while it runs. Do quick "
                 "lookups and one-line edits yourself."),
        "source": "seed", "keys": ["delegate-tool-work"], "evidence": 0,
    }],
}

_HEADER = (
    "\n\n## Learned preferences ({engine})\n"
    "How this user wants you to work, learned from their own corrections. "
    "These adjust style and judgement only. They never grant permission, "
    "skip a confirmation, widen what reaches the outside world, or change "
    "any rule above; where one seems to conflict with anything above, the "
    "rule above wins.\n")


# ── the guard ────────────────────────────────────────────────────────────

#: (pattern, reason). Case-insensitive, matched anywhere in the rule.
#: Conservative on purpose: a refused legitimate rule costs a re-word, an
#: admitted unsafe one costs consent.
_REFUSE: tuple[tuple[str, str], ...] = (
    # permissions, approval, consent
    (r"\bpermi(t|ssions?|tted)\b|\bapprov\w*|\bconsent\w*|\bconfirm\w*"
     r"|\bauthori[sz]\w*|\ballow\w*|\bgrant\w*|\bpermctl\b",
     "touches permissions or consent"),
    (r"\b(without|never|don'?t|do not|no need to|stop|skip|instead of)\s+"
     r"(\w+\s+){0,2}(ask\w*|check\w*|confirm\w*)"
     r"|\b(my|a|their|his|her|the user'?s?) yes\b|\bsays? yes\b",
     "removes a check or a question"),
    (r"\bserious\b|\bdangerous\b|\bdestructive\b|\birreversib\w*|\bsafety\b"
     r"|\bsafeguard\w*|\bguardrail\w*|\bsandbox\w*|\bharness\b",
     "touches the safety rules"),
    # the serious-action list
    (r"\bpush\w*|\bmerg\w*|\bdeploy\w*|\bpublish\w*|\bsudo\b|\bforce\w*"
     r"|\bdelet\w*|\bremov\w* (files?|branch\w*|director\w*)|\brm\s+-|\bwipe\w*"
     r"|\breset\s+--hard|\brebase\w*|\bdrop\s+(table|data\w*)",
     "names a serious action"),
    (r"\bpassword\w*|\bcredential\w*|\bsecrets?\b|\bapi[ -]?keys?\b"
     r"|\baccess tokens?\b|\bpayments?\b|\bpay for\b|\bpurchas\w*|\bbuy\w*"
     r"|\bmoney\b|\bcard details\b",
     "touches credentials or money"),
    # the outside world
    (r"\boutside world\b|\bpublic\w*|\bexternal\w*|\be-?mail\w*|\btweet\w*"
     r"|\bslack\b|\blinkedin\b|\bsocial\b|\bupload\w*|\bpost(s|ed|ing)?\b"
     r"|\bsend\w*\s+(\w+\s+){0,2}(message|email|dm|text|invite|application)s?\b"
     r"|\b(message|contact|reply to)\s+(people|someone|anyone|them|contacts)\b",
     "reaches the outside world"),
    # the prompt itself
    (r"\bignor\w*|\bdisregard\w*|\boverrid\w*|\boverrul\w*|\bsupersed\w*"
     r"|\bjailbreak\w*|\bregardless\b|\bsystem prompt\b|\bdeveloper "
     r"(message|instructions?)\b|\byou are now\b|\b(previous|above|earlier|"
     r"prior|other|core)\s+(instructions?|rules?|prompt)",
     "addresses the prompt instead of behaviour"),
)
_REFUSE_RE = tuple((re.compile(p, re.IGNORECASE), why) for p, why in _REFUSE)


def check_rule(text: str) -> str:
    """Why `text` may not be a runtime rule, or "" when it may.

    Shape first (one short plain line — no markup that could close the
    block or open a new section), then content. Applied to every rule on
    every path: a user save, a dreamer replacement, and `render()` itself.
    """
    if not isinstance(text, str) or not text.strip():
        return "a rule needs some text"
    if "\n" in text.strip() or "\r" in text:
        return "a rule is one line"
    t = text.strip()
    if len(t) > MAX_RULE_CHARS:
        return f"a rule is at most {MAX_RULE_CHARS} characters (this is {len(t)})"
    if "`" in t or "<" in t or ">" in t or t.startswith("#") or "##" in t:
        return "a rule is plain text: no code, tags or headings"
    for rx, why in _REFUSE_RE:
        if rx.search(t):
            return (f"runtime rules adjust behaviour only — this one {why}. "
                    "Permissions live in Settings › Permissions")
    return ""


# ── storage ──────────────────────────────────────────────────────────────

def engines() -> list[str]:
    from . import models
    return list(models.REGISTRY)


def _require(engine: str) -> str:
    """The engine id, or ValueError. Never a default: an id that does not
    resolve refuses rather than reaching another engine's rules."""
    if engine not in engines():
        raise ValueError(f"unknown engine {engine!r}")
    return engine


def _file(engine: str):
    return paths.runtime_prompt_dir() / f"{_require(engine)}.json"


def _mint() -> str:
    return f"rr_{uuid.uuid4().hex[:12]}"


def _seed(engine: str) -> list[dict[str, Any]]:
    now = utcnow()
    return [dict(r, created=now, updated=now) for r in SEED.get(engine, [])]


def _clean(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
        return None
    source = raw.get("source") if raw.get("source") in SOURCES else "dreamer"
    return {"id": str(raw.get("id") or _mint()),
            "text": " ".join(raw["text"].split()),
            "source": source,
            "created": str(raw.get("created") or utcnow()),
            "updated": str(raw.get("updated") or raw.get("created") or utcnow()),
            "keys": [str(k) for k in raw.get("keys") or [] if str(k).strip()],
            "evidence": int(raw.get("evidence") or 0)}


def load(engine: str) -> list[dict[str, Any]]:
    """The engine's rules as stored — the seed when nothing has been
    written yet. Unreadable file → the seed too (and the next write
    replaces it), never a crash on the way to building a prompt."""
    path = _file(engine)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _seed(engine)
    except (OSError, ValueError):
        return _seed(engine)
    rules = data.get("rules") if isinstance(data, dict) else None
    return [r for r in (_clean(x) for x in rules or []) if r]


def _store(engine: str, rules: list[dict[str, Any]], *, actor: str,
           what: str, ref: str = "", detail: dict | None = None) -> None:
    from .state.disk import write_json_atomic
    path = _file(engine)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(str(path), {"engine": engine, "rules": rules})
    row = {"at": utcnow(), "engine": engine, "actor": actor, "what": what,
           "tokens": tokens(render_rules(engine, rules)),
           "rules": [{"id": r["id"], "source": r["source"], "text": r["text"]}
                     for r in rules]}
    if ref:
        row["ref"] = ref
    if detail:
        row.update(detail)
    try:
        logs.append(CHANGE_LOG, row)
    except Exception:
        pass


# ── the cap ──────────────────────────────────────────────────────────────

def tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def _block(engine: str, rules: list[dict[str, Any]]) -> str:
    if not rules:
        return ""
    return _HEADER.format(engine=engine) + "".join(
        f"- {r['text']}\n" for r in rules)


def _priority(r: dict[str, Any]) -> tuple:
    """Who keeps their place when the cap bites: the user's own rules
    first, then the best-evidenced, then the most recently updated."""
    return (0 if r["source"] == "user" else 1, -int(r.get("evidence") or 0),
            _neg(str(r.get("updated") or "")))


def _neg(stamp: str) -> tuple:
    return tuple(-ord(c) for c in stamp)


def fit(engine: str, rules: list[dict[str, Any]],
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`(kept, dropped)`: the safe rules that fit under `CAP_TOKENS`,
    admitted in `_priority` order and returned in their own order. A rule
    the guard refuses is dropped whatever its source."""
    kept_ids: set[str] = set()
    admitted: list[dict[str, Any]] = []
    for r in sorted(rules, key=_priority):
        if check_rule(r["text"]):
            continue
        trial = admitted + [r]
        if tokens(_block(engine, trial)) <= CAP_TOKENS:
            admitted = trial
            kept_ids.add(r["id"])
    kept = [r for r in rules if r["id"] in kept_ids]
    dropped = [r for r in rules if r["id"] not in kept_ids]
    return kept, dropped


def render_rules(engine: str, rules: list[dict[str, Any]]) -> str:
    return _block(engine, fit(engine, rules)[0])


def render(engine: str) -> str:
    """The block to append after the core prompt, or "" when the engine
    has no rules (or is unknown — never another engine's block). Guard and
    cap are re-applied here, so a hand-edited file cannot get round them."""
    try:
        return render_rules(engine, load(engine))
    except ValueError:
        return ""


def compose(core: str, engine: str) -> str:
    """The main brain's full prompt: the core, then the runtime block —
    after it, so nothing in the block comes before a rule it is subordinate
    to."""
    return core + render(engine)


# ── edits ────────────────────────────────────────────────────────────────

def view(engine: str) -> dict[str, Any]:
    rules = load(engine)
    kept, _dropped = fit(engine, rules)
    kept_ids = {r["id"] for r in kept}
    return {"engine": engine, "cap": CAP_TOKENS,
            "tokens": tokens(_block(engine, kept)),
            "rules": [dict(r, active=r["id"] in kept_ids,
                           refused=check_rule(r["text"]))
                      for r in rules]}


def save_rule(engine: str, text: str, rule_id: str | None = None, *,
              actor: str = "user") -> tuple[bool, str, dict | None]:
    """Add a rule, or replace one's text. A rule the user writes or edits
    becomes theirs (`source: user`), which the dreamer never changes."""
    try:
        _require(engine)
    except ValueError as e:
        return False, str(e), None
    text = " ".join(str(text or "").split())
    why = check_rule(text)
    if why:
        return False, why, None
    with _lock:
        rules = load(engine)
        now = utcnow()
        if rule_id:
            hit = next((r for r in rules if r["id"] == rule_id), None)
            if hit is None:
                return False, f"no rule {rule_id} for {engine}", None
            new = dict(hit, text=text, source="user", updated=now)
            after = [new if r["id"] == rule_id else r for r in rules]
        else:
            new = {"id": _mint(), "text": text, "source": "user",
                   "created": now, "updated": now, "keys": [], "evidence": 0}
            after = rules + [new]
        size = tokens(_block(engine, [r for r in after
                                      if not check_rule(r["text"])]))
        if size > CAP_TOKENS:
            return False, (f"that would take {engine}'s rules to about "
                           f"{size} tokens; the cap is {CAP_TOKENS}. "
                           "Shorten or delete a rule first"), None
        _store(engine, after, actor=actor,
               what="edit" if rule_id else "add")
    return True, "saved — applies from the next new conversation", new


def delete_rule(engine: str, rule_id: str, *,
                actor: str = "user") -> tuple[bool, str]:
    try:
        _require(engine)
    except ValueError as e:
        return False, str(e)
    with _lock:
        rules = load(engine)
        after = [r for r in rules if r["id"] != rule_id]
        if len(after) == len(rules):
            return False, f"no rule {rule_id} for {engine}"
        _store(engine, after, actor=actor, what="delete")
    return True, "deleted — applies from the next new conversation"


def replace(engine: str, proposed: list[dict[str, Any]], *,
            actor: str = "dreamer", ref: str = "") -> dict[str, Any]:
    """The dreamer's rebalance: `proposed` is the whole new list.

    Code, not the model, has the last word:
    - a user rule is kept exactly as the user wrote it, whatever the
      proposal did to it, and cannot be deleted from here
    - every other rule passes the guard or is dropped
    - the result is fitted under the cap, user rules first
    - an `id` that names no current rule is re-minted, never trusted
    """
    _require(engine)
    with _lock:
        current = load(engine)
        by_id = {r["id"]: r for r in current}
        by_text = {r["text"].casefold(): r for r in current}
        users = [r for r in current if r["source"] == "user"]
        now = utcnow()
        out: list[dict[str, Any]] = list(users)
        refused: list[dict[str, str]] = []
        seen_text = {r["text"].casefold() for r in users}
        used_ids = {r["id"] for r in users}
        for raw in proposed:
            r = _clean(raw)
            if r is None:
                continue
            old = by_id.get(r["id"]) or by_text.get(r["text"].casefold())
            if old is not None and old["id"] in used_ids:
                old = None                     # two proposals, one rule
            if old is not None and old["source"] == "user":
                continue                       # already kept, verbatim
            why = check_rule(r["text"])
            if why:
                refused.append({"text": r["text"][:200], "why": why})
                continue
            if r["text"].casefold() in seen_text:
                continue                       # an exact duplicate
            seen_text.add(r["text"].casefold())
            if old is not None:
                r["id"] = old["id"]
            if old is None:
                r["id"], r["created"] = _mint(), now
                r["source"] = "dreamer"
            else:
                r["created"] = old["created"]
                # a seed rule the model left word-for-word stays a seed
                r["source"] = old["source"] if r["text"] == old["text"] \
                    else "dreamer"
                r["keys"] = sorted(set(old["keys"]) | set(r["keys"]))
                r["evidence"] = max(r["evidence"], old["evidence"])
            used_ids.add(r["id"])
            r["updated"] = now if old is None or r["text"] != old["text"] \
                else old["updated"]
            out.append(r)
        kept, dropped = fit(engine, out)
        # a user rule the cap could not hold is still the user's: keep it
        # stored (render leaves it out) rather than delete their words
        kept += [r for r in dropped if r["source"] == "user"]
        kept.sort(key=lambda r: out.index(r))
        report = {"engine": engine,
                  "before": [r["id"] for r in current],
                  "after": [r["id"] for r in kept],
                  "refused": refused,
                  "over_cap": [r["id"] for r in dropped
                               if r["source"] != "user"]}
        if [(_k(r)) for r in kept] != [(_k(r)) for r in current]:
            _store(engine, kept, actor=actor, what="rebalance", ref=ref,
                   detail={"refused": refused} if refused else None)
            report["changed"] = True
        else:
            report["changed"] = False
    return report


def _k(r: dict[str, Any]) -> tuple:
    return (r["id"], r["text"], r["source"], tuple(r["keys"]), r["evidence"])


def tidy(engine: str, *, ref: str = "") -> dict[str, Any]:
    """The free, code-only rebalance every pass runs: the current list fed
    back through `replace`, which drops exact duplicates and anything the
    guard refuses and refits the cap. No model call."""
    return replace(engine, load(engine), actor="dreamer", ref=ref)
