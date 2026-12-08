"""Auto for a VS Code chat tab: which tier answers this message (design §3.5).

One pure function over what is already in hand — the text, the attached chips,
the tab's previous tier and whether the prompt cache is cold. No classifier
call. A model switch re-reads the whole context uncached, so a step *down* is
only taken when the cache is cold anyway.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .models import APEX, DEEP, LIGHT, STANDARD, TIERS

#: The prompt cache's life, in seconds (design A18, ASSUMED).
CACHE_TTL_S = 300

# Rule 1. Naming a tier or model is the only road to apex.
_NAMED: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(p, re.I), tier) for p, tier in (
        (r"\bultrathink\b|\buse (?:fable|apex)\b", APEX),
        (r"\bthink hard\b|\buse (?:opus|deep)\b", DEEP),
        (r"\buse (?:sonnet|standard)\b", STANDARD),
        (r"\bquick one\b|\buse (?:haiku|light)\b", LIGHT),
    ))

# Rule 2.
_TRACE = re.compile(
    r"Traceback \(most recent|\bpanic:|\bError:[^\n]*?[\w./\\-]+:\d+")
_DEEP_WORDS = re.compile(
    r"\b(?:why|debug\w*|root cause|race|flaky|investigat\w*|design|"
    r"architecture|plan)\b", re.I)
DEEP_CHIP_FILES = 3          # chips spanning MORE than this many files

# Rule 3.
_MECHANICAL = re.compile(
    r"(?:please\s+)?(?:rename|format|sort|add import|remove unused|fix typo|"
    r"run the tests|commit)\b", re.I)
LIGHT_WORDS = 12
LIGHT_CHIP_LINES = 50


def _chip(c: Any) -> tuple[str, int]:
    """(path, lines) from a dict `{path, lines}` or a `(path, lines)` pair."""
    if isinstance(c, dict):
        return str(c.get("path") or ""), int(c.get("lines") or 0)
    path, lines = c
    return str(path), int(lines or 0)


def cache_cold(*, first_turn: bool = False, after_compaction: bool = False,
               idle_s: float = 0.0) -> bool:
    """The three moments a step down costs no extra cache miss."""
    return first_turn or after_compaction or idle_s > CACHE_TTL_S


def pick(text: str, chips: Iterable[Any] | None, prev_tier: str | None,
         cache_cold: bool) -> tuple[str, str]:
    """`(tier, rule)` for one message. `rule` is which rule fired —
    `named`, `deep`, `light` or `standard` — for the `typed` turn-log row.
    First match wins; the result is then made sticky."""
    text = text or ""
    chip_list = [_chip(c) for c in (chips or ())]
    tier, rule = STANDARD, "standard"
    named = next((t for rx, t in _NAMED if rx.search(text)), None)
    if named:
        tier, rule = named, "named"
    elif (_TRACE.search(text) or _DEEP_WORDS.search(text)
          or len({p for p, _ in chip_list}) > DEEP_CHIP_FILES):
        tier, rule = DEEP, "deep"
    elif (len(text.split()) <= LIGHT_WORDS and "?" not in text
          and _MECHANICAL.match(text.strip())
          and len(chip_list) <= 1
          and all(n <= LIGHT_CHIP_LINES for _, n in chip_list)):
        tier, rule = LIGHT, "light"
    # Stickiness: up whenever the rules say so, down only when cold.
    if (prev_tier in TIERS and not cache_cold
            and TIERS.index(tier) < TIERS.index(prev_tier)):
        tier = prev_tier
    return tier, rule
