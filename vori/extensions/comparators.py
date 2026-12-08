"""The one closed comparator set (Extensions design §3.6.3, §3.5.2 kind 4).

Two places in Extensions ask "does this condition hold?" — a surface's
`{% if %}` (task 20) and a workflow's `branch` step (task 57) — and the
design is explicit that they share **one** vocabulary rather than two that
drift, and one that reads aloud:

    is · is not · contains · matches · is empty · is not empty · > < >= <=

This module is that vocabulary. It holds no Jinja, no workflow and no
storage: a name, an arity, and a total evaluator. Task 57 imports
`evaluate` rather than reimplementing it.

**Total over values, by design.** Comparing a number to a word, a list to
`None`, a missing field to anything — every one of those answers `True` or
`False` and none of them raises. A surface render must never die because a
pushed field arrived as the wrong shape (design §3.6.3: "the evaluator is
total … nothing raises"). The one thing that *does* raise is an unknown
comparator name, which is an authoring bug in the caller and not something
data can cause.

**Loose, spoken-language semantics**, because both call sites are things a
person dictates: text compares case-insensitively and stripped, a numeric
string compares as its number, and `contains` means what it sounds like on
a string, a list and a map alike.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

#: Every comparator, in the design's order. `is empty` / `is not empty`
#: are unary — they take no right-hand side.
NAMES: tuple[str, ...] = (
    "is", "is not", "contains", "matches",
    "is empty", "is not empty", ">", "<", ">=", "<=",
)

#: The two that take a left-hand side only.
UNARY: frozenset[str] = frozenset({"is empty", "is not empty"})

#: Longest a `matches` pattern may be. A pack-supplied regex runs against
#: pack-supplied data in-process and Python's `re` has no timeout, so the
#: only cheap brake on a catastrophic pattern is refusing a long one.
MAX_PATTERN = 200

_TRUE_WORDS = {"true", "yes", "on", "1"}
_FALSE_WORDS = {"false", "no", "off", "0", ""}


# ── coercion helpers ─────────────────────────────────────────────────────

def _text(value: Any) -> str:
    """The comparable text form of a value: stripped and case-folded, so
    `Open` and `open ` are the same word."""
    if value is None:
        return ""
    return str(value).strip().casefold()


def _number(value: Any) -> float | None:
    """`value` as a number, or `None` if it is not one. Booleans are not
    numbers here — `true > 0` is a category error, not an arithmetic one."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", ""))
        except ValueError:
            return None
    return None


#: The same coercion the `number` filter needs (task 20), exported so
#: there is one answer to "is this a number?" across Extensions.
as_number = _number


def _truth(value: Any) -> bool | None:
    """`value` read as a yes/no, or `None` if it is not one."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        word = value.strip().casefold()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    return None


def is_empty(value: Any) -> bool:
    """Nothing, blank text, or an empty list/map. A `0` and a `False` are
    values, not emptiness — a count of zero should read as zero, not as an
    absent field."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (bool, int, float)):
        return False
    try:
        return len(value) == 0
    except TypeError:
        return False


# ── the comparators ──────────────────────────────────────────────────────

def _cmp_is(left: Any, right: Any) -> bool:
    if left is None and right is None:
        return True
    lb, rb = _truth(left), _truth(right)
    if isinstance(left, bool) or isinstance(right, bool):
        return lb is not None and rb is not None and lb == rb
    ln, rn = _number(left), _number(right)
    if ln is not None and rn is not None:
        return ln == rn
    if isinstance(left, (Mapping, list, tuple, set)) or isinstance(right, (Mapping, list, tuple, set)):
        return bool(left == right)
    return _text(left) == _text(right)


def _cmp_contains(left: Any, right: Any) -> bool:
    """Does `left` contain `right`? A string contains a substring, a list
    contains an item (compared with `is`), a map contains a key."""
    if left is None:
        return False
    if isinstance(left, str):
        return _text(right) in _text(left) if _text(right) else False
    if isinstance(left, Mapping):
        return any(_cmp_is(key, right) for key in left)
    if isinstance(left, (list, tuple, set, frozenset)):
        return any(_cmp_is(item, right) for item in left)
    if isinstance(left, Sequence):
        return any(_cmp_is(item, right) for item in left)
    return False


def _cmp_matches(left: Any, right: Any) -> bool:
    pattern = right if isinstance(right, str) else str(right or "")
    if not pattern or len(pattern) > MAX_PATTERN:
        return False
    try:
        return re.search(pattern, str(left if left is not None else ""),
                         re.IGNORECASE) is not None
    except re.error:
        return False


def _ordered(left: Any, right: Any) -> tuple[float, float] | tuple[str, str] | None:
    ln, rn = _number(left), _number(right)
    if ln is not None and rn is not None:
        return ln, rn
    if left is None or right is None:
        return None
    if isinstance(left, (str, int, float)) and isinstance(right, (str, int, float)):
        return _text(left), _text(right)
    return None


def _cmp_order(left: Any, right: Any, op: str) -> bool:
    pair = _ordered(left, right)
    if pair is None:
        return False
    a, b = pair
    if op == ">":
        return a > b
    if op == "<":
        return a < b
    if op == ">=":
        return a >= b
    return a <= b


def evaluate(left: Any, op: str, right: Any = None) -> bool:
    """Does `left <op> right` hold? Total over values, never raises for
    data. Raises `ValueError` for a comparator name outside `NAMES`, which
    is a caller bug — both call sites validate the name before they get
    here."""
    if op == "is":
        return _cmp_is(left, right)
    if op == "is not":
        return not _cmp_is(left, right)
    if op == "contains":
        return _cmp_contains(left, right)
    if op == "matches":
        return _cmp_matches(left, right)
    if op == "is empty":
        return is_empty(left)
    if op == "is not empty":
        return not is_empty(left)
    if op in (">", "<", ">=", "<="):
        return _cmp_order(left, right, op)
    raise ValueError(
        f"{op!r} is not a comparator — the set is: " + " · ".join(NAMES))


# ── the Jinja adapter (used by task 20's surface fill) ───────────────────

#: Which spoken comparator each Jinja comparison operator means, and
#: whether the operands swap. `{% if "urgent" in tags %}` is the spoken
#: `tags contains "urgent"`, so its operands are the other way round.
JINJA_COMPARE_OPS: dict[str, tuple[str, bool]] = {
    "eq": ("is", False),
    "ne": ("is not", False),
    "gt": (">", False),
    "lt": ("<", False),
    "gteq": (">=", False),
    "lteq": ("<=", False),
    "in": ("contains", True),
    "notin": ("contains", True),
}

#: The Jinja operators that mean the negation of what they map to.
_JINJA_NEGATED = frozenset({"notin"})


def evaluate_jinja(left: Any, jinja_op: str, right: Any) -> bool:
    """`evaluate`, addressed by Jinja's operator token rather than the
    spoken name. Every `{% if %}` a surface renders comes through here, so
    a surface and a workflow branch answer the same question the same way."""
    if jinja_op not in JINJA_COMPARE_OPS:
        raise ValueError(f"{jinja_op!r} is not an allowed comparison")
    name, swap = JINJA_COMPARE_OPS[jinja_op]
    a, b = (right, left) if swap else (left, right)
    result = evaluate(a, name, b)
    return not result if jinja_op in _JINJA_NEGATED else result
