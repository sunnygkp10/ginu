"""The `runtime-rules` stage: behaviour corrections → per-engine runtime
rules.

Extraction hands this stage `correction` observations — the user telling the
brain to change how it works, each tagged with the engine that was the brain
at the time. Nothing a model says is taken on trust:

1. **verify** — the observation's quote must appear in a *user* row of this
   pass's window whose `engine` matches. The row, not the model, supplies
   the turn's identity. A draft rule the guard refuses drops the whole
   observation, so an unsafe correction never accumulates towards anything.
2. **ledger** — verified observations are kept across passes
   (`observations.json`), one per (engine, session, turn).
3. **threshold** — a behaviour key qualifies at `THRESHOLD` distinct user
   turns not yet folded into a rule. Only then is a model called, once per
   engine, to return the engine's whole new rule list.
4. **apply** — `runtime_prompt.replace`, where code has the last word: the
   guard, the cap, and the user's own rules kept verbatim.

Every pass also tidies every engine (code only, no model): duplicates,
guard, cap. A failed model call consumes nothing; the next pass retries.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterator

from ... import runtime_prompt as rp
from ...storage import logs, paths
from ...storage.schema import utcnow

#: distinct user turns before a correction becomes a rule
THRESHOLD = 2
#: an unrepeated correction this old is not a pattern; drop it
_UNCONSUMED_DAYS = 60
#: consumed observations are kept a while as the record behind a rule
_CONSUMED_DAYS = 90
_MAX_LEDGER = 500
_REBALANCE_TIMEOUT_S = 120.0

#: The rebalance call's prompt. A literal, so the build can veil it
#: (scripts/runtime_tree.py VEILED_CONSTANTS).
_REBALANCE_PROMPT = """# Runtime rules — rebalance

You maintain a short list of behaviour rules for one engine ({engine}). The
list is pasted VERBATIM, as bullets, into that engine's system prompt, after
everything else, in every conversation from now on. Whatever you write, the
model will read as an instruction.

Write rules that are:
- terse and imperative, one behaviour each, under 30 words;
- durable: a way of working that still holds next month, in a conversation
  about something else;
- never an anecdote, a quote, a name, a date, a file, a project or a task;
- never about permissions, confirmations, consent, pushing, merging,
  deleting, money, credentials or anything that reaches the outside world.
  Those are fixed elsewhere, and code refuses any rule that touches them.

You are given the current rules (with ids and sources) and the user's
repeated corrections. Return the WHOLE new list:
- fold each correction into a rule; tighten an existing rule rather than
  adding a near-duplicate;
- merge rules that say the same thing, keeping the id of the one you keep;
- where a correction contradicts a rule, the correction wins: rewrite or
  drop the rule;
- keep every rule whose source is "user" exactly as it is, same id, same
  text;
- stay well under {cap} tokens in total. Fewer, sharper rules beat more.

Output strict JSON and nothing else:
[{{"id": "<existing id, or null for a new rule>", "text": "...", "keys": ["<behaviour key>"]}}]

## Current rules
{rules}

## Repeated corrections
{corrections}
"""


def _ledger_path():
    return paths.runtime_prompt_dir() / "observations.json"


def load_ledger() -> list[dict[str, Any]]:
    try:
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("observations") if isinstance(data, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def save_ledger(rows: list[dict[str, Any]]) -> None:
    from ...state.disk import write_json_atomic
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(str(path), {"observations": rows[-_MAX_LEDGER:]})


def known_keys() -> dict[str, list[str]]:
    """engine → behaviour keys already in use (ledger and rules), so the
    extractor names a repeated behaviour the same way twice."""
    out: dict[str, set[str]] = {}
    for o in load_ledger():
        out.setdefault(str(o.get("engine")), set()).add(str(o.get("key")))
    for eng in rp.engines():
        try:
            for r in rp.load(eng):
                out.setdefault(eng, set()).update(r["keys"])
        except Exception:
            continue
    return {k: sorted(v - {""}) for k, v in out.items() if v - {""}}


# ── verify ───────────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s']", " ", str(text).casefold()).split())


def _key(raw: Any) -> str:
    k = re.sub(r"[^a-z0-9]+", "-", str(raw or "").casefold()).strip("-")
    return k[:40]


def _user_rows(lines: list[str]) -> list[dict[str, Any]]:
    rows = []
    for ln in lines:
        try:
            row = json.loads(ln)
        except (ValueError, TypeError):
            continue
        if isinstance(row, dict) and row.get("who") == "user" \
                and row.get("engine") and row.get("text"):
            rows.append(row)
    return rows


def verify(obs: dict[str, Any], rows: list[dict[str, Any]],
           taken: set | frozenset = frozenset(),
           ) -> tuple[dict[str, Any] | None, str]:
    """`(observation, "")` when the correction is real, `(None, why)` when
    it is not. Real means: a known engine, a usable key, a draft rule the
    guard admits, and a quote found in a user row of that engine.

    `taken` holds `(engine, session, at)` turns already claimed, so the same
    words said twice match two turns rather than one turn twice."""
    engine = str(obs.get("engine") or "")
    if engine not in rp.engines():
        return None, "unknown engine"
    key = _key(obs.get("key"))
    if not key:
        return None, "no behaviour key"
    rule = " ".join(str(obs.get("rule") or "").split())
    why = rp.check_rule(rule)
    if why:
        return None, f"rule refused: {why}"
    quote = _norm(obs.get("quote") or "")
    if len(quote.split()) < 2:
        return None, "quote too short to find"
    for row in rows:
        ident = (engine, str(row.get("session") or ""), str(row.get("at") or ""))
        if ident in taken:
            continue
        if row.get("engine") == engine and quote in _norm(row["text"]):
            return {"engine": engine, "key": key, "rule": rule,
                    "quote": str(obs.get("quote"))[:200],
                    "at": str(row.get("at") or ""),
                    "session": str(row.get("session") or ""),
                    "seen": utcnow(), "consumed": ""}, ""
    return None, "quote not found in a user row for that engine"


# ── the stage ────────────────────────────────────────────────────────────

def _default_model(prompt: str) -> str:
    from ... import models, oneshot
    return oneshot.run(prompt, role=models.SUMMARY,
                       timeout=_REBALANCE_TIMEOUT_S,
                       caller="dreamer-runtime-rules")


def _age_days(stamp: str) -> float:
    from datetime import datetime, timezone
    try:
        t = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return 0.0
    return (datetime.now(timezone.utc) - t).total_seconds() / 86400.0


def _prune(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keep = []
    for o in rows:
        limit = _CONSUMED_DAYS if o.get("consumed") else _UNCONSUMED_DAYS
        if _age_days(str(o.get("seen") or "")) <= limit:
            keep.append(o)
    return keep


def qualifying(rows: list[dict[str, Any]], engine: str,
               ) -> dict[str, list[dict[str, Any]]]:
    """key → its unconsumed observations, for keys seen in at least
    `THRESHOLD` distinct user turns on `engine`."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for o in rows:
        if o.get("engine") == engine and not o.get("consumed"):
            groups.setdefault(str(o.get("key")), []).append(o)
    return {k: v for k, v in groups.items()
            if len({(o.get("session"), o.get("at")) for o in v}) >= THRESHOLD}


def _parse(text: str) -> list[dict[str, Any]] | None:
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    return [d for d in data if isinstance(d, dict) and isinstance(d.get("text"), str)]


def _prompt(engine: str, rules: list[dict[str, Any]],
            groups: dict[str, list[dict[str, Any]]]) -> str:
    rule_lines = "\n".join(
        f"- id {r['id']} ({r['source']}): {r['text']}" for r in rules) or "(none)"
    corr = []
    for key, obs in sorted(groups.items()):
        drafts = sorted({o["rule"] for o in obs})
        quotes = [o["quote"] for o in obs][:4]
        corr.append(f"- key {key}, {len(obs)} times. Drafts: "
                    + " | ".join(drafts) + ". The user said: "
                    + " | ".join(f'"{q}"' for q in quotes))
    return _REBALANCE_PROMPT.format(engine=engine, cap=rp.CAP_TOKENS,
                                    rules=rule_lines, corrections="\n".join(corr))


def rebalance(engine: str, groups: dict[str, list[dict[str, Any]]], *,
              model: Callable[[str], str], ref: str = "",
              ) -> dict[str, Any] | None:
    """One model call for `engine`; the report from `replace`, or None when
    the model gave nothing usable (nothing changes, nothing is consumed)."""
    current = rp.load(engine)
    try:
        reply = model(_prompt(engine, current, groups)) or ""
    except Exception:
        reply = ""
    proposed = _parse(reply)
    if proposed is None:
        return None
    counts = {k: len({(o.get("session"), o.get("at")) for o in v})
              for k, v in groups.items()}
    by_id = {r["id"]: r for r in current}
    for p in proposed:
        # evidence is counted here, from the ledger — never the model's word
        keys = [_key(k) for k in p.get("keys") or [] if _key(k)]
        p["keys"] = keys
        old = by_id.get(str(p.get("id") or ""))
        p["evidence"] = (old["evidence"] if old else 0) + sum(
            counts.get(k, 0) for k in keys)
        p.pop("source", None)
    return rp.replace(engine, proposed, actor="dreamer", ref=ref)


def job(ctx, *, model: Callable[[str], str] | None = None,
        pass_id: str = "") -> Iterator[tuple]:
    """The stage. Yields one `("runtime_report", dict)` — bookkeeping for
    the pass record, not a vault action."""
    model = model or _default_model
    report: dict[str, Any] = {"observed": 0, "verified": 0, "rejected": [],
                              "rebalanced": {}, "failed": [], "tidied": []}
    rows = _user_rows(list((ctx.scope.log_records or {}).get("sessions", [])))
    ledger = load_ledger()
    have = {(o.get("engine"), o.get("session"), o.get("at")) for o in ledger}
    for c in list(getattr(ctx, "corrections", []) or []):
        report["observed"] += 1
        obs, why = verify(c, rows, have)
        if obs is None:
            if why.startswith("quote not found") and verify(c, rows)[0]:
                continue                        # a turn already counted
            report["rejected"].append({"key": _key(c.get("key")), "why": why})
            continue
        ident = (obs["engine"], obs["session"], obs["at"])
        if ident in have:
            continue
        have.add(ident)
        ledger.append(obs)
        report["verified"] += 1
    ledger = _prune(ledger)
    save_ledger(ledger)

    for engine in rp.engines():
        groups = qualifying(ledger, engine)
        if not groups:
            t = rp.tidy(engine, ref=pass_id)
            if t.get("changed"):
                report["tidied"].append(engine)
            continue
        rep = rebalance(engine, groups, model=model, ref=pass_id)
        if rep is None:
            report["failed"].append(engine)
            continue
        report["rebalanced"][engine] = {"keys": sorted(groups),
                                        "changed": rep.get("changed"),
                                        "refused": len(rep.get("refused") or [])}
        stamp = pass_id or utcnow()
        for obs in (o for v in groups.values() for o in v):
            obs["consumed"] = stamp
    save_ledger(ledger)
    if report["rejected"]:
        try:
            logs.append(rp.CHANGE_LOG, {"at": utcnow(), "what": "rejected",
                                        "ref": pass_id,
                                        "rejected": report["rejected"]})
        except Exception:
            pass
    yield ("runtime_report", report)
