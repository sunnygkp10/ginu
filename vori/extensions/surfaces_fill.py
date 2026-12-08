"""The surface fill engine — sandboxed Jinja2 (implementation task 20
`surfacefill`, Extensions design §3.6.3, superseded in syntax by
decision 3).

A surface's `template` is **literal, restricted Jinja2**, not the design's
`data-vori-each` / `data-vori-when` attribute mini-language: decision 3
("use a template library, filled in Python; run it sandboxed and restrict
the syntax") replaces that entirely. What a template may contain:

| construct | notes |
|---|---|
| `{{ path }}` / `{{ a.b }}` | always HTML-escaped; a dotted path is a **dict-key lookup**, never a real attribute |
| `{{ path \\| filter }}` | the closed eight: `default upper lower number date truncate join count` |
| `{% for x in list %}…{% else %}…{% endfor %}` | the repeat; `{% else %}` is the design's `data-vori-empty` |
| `{% if %}/{% elif %}/{% else %}` | the design's `data-vori-when` / `data-vori-else` |

**`if`/`elif`/`else` is an inference, not decision 3's literal words**
(flag 2 of the task list). Decision 3 named "value placeholders and a
for-loop"; the design's own requirements (§3.6.3, SU-10) need
`data-vori-when`, `data-vori-else` and `data-vori-empty`, and once the
attribute mini-language is gone, `{% if %}` is the only thing left that
can carry them. Conditionals add no capability the design did not already
ask for, and — unlike attribute access or a function call — nothing a
conditional can express reaches outside the pushed data.

Everything else is refused. Not sanitised, not ignored: `fill` raises and
names the construct, because a template doing something outside this list
was written against a different engine and rendering half of it would be
worse than saying so.

## Why this holds

A generated surface is code someone else wrote running in the user's app.
Three independent layers, any one of which would do on its own:

1. **The AST allow-list.** The template is parsed and every node checked
   against `_ALLOWED_NODES` before anything is compiled. A `{% set %}`, a
   function call, an `{% import %}`, a `{% macro %}` — refused at parse,
   never compiled, so never executed.
2. **Dict-key-only lookup.** `SandboxedEnvironment.getattr`/`getitem` are
   replaced with a lookup that reads a `Mapping` key or a list index and
   returns undefined for **everything else**. `{{ ''.__class__ }}` parses
   (it is a `Getattr`) and resolves to undefined — it renders empty. There
   is no path from a template to a Python attribute at all, so the usual
   `__class__ → __mro__ → __subclasses__` walk has no first step.
3. **The sandbox itself**, with `is_safe_attribute` hard-denied and only
   one callable trusted (the comparator bridge this module injects).

Then the rendered output gets one more pass (`_scrub`): every URL-valued
attribute is scheme-checked (`http`/`https`/`mailto` only) and an anchor
that fails degrades to its label as plain text.

## What this module does not do

No save-time markup scan (task 21 `surfacecheck`), no iframe, no CSP and
no plain-text form (task 22 `surfacesandbox`), no sample generation
(task 23). `fill` takes a definition and data and returns markup.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, timezone
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any

from jinja2 import Undefined, nodes
from jinja2.sandbox import SandboxedEnvironment

from ..state.registry import HandlerError
from . import comparators

#: The closed filter set (design §3.6.3). No `safe`, no `raw`, and no way
#: to add one — the environment's filter table is exactly this map.
FILTER_NAMES: tuple[str, ...] = (
    "default", "upper", "lower", "number", "date", "truncate", "join", "count",
)

#: The `is …` tests that carry the comparators with no natural Jinja
#: operator. Everything they do routes through `comparators.evaluate`.
TEST_NAMES: tuple[str, ...] = ("empty", "containing", "matching")

#: The only schemes a URL-valued attribute may carry (design §3.6.3). A
#: relative or scheme-less URL is *not* on the list: the filled document
#: is rendered inside an opaque-origin `srcdoc` iframe (task 22), where a
#: relative URL resolves against `about:srcdoc` and cannot work anyway.
ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto"})

#: Attributes whose value is a URL and therefore gets scheme-checked.
URL_ATTRS: frozenset[str] = frozenset({
    "href", "src", "srcset", "action", "formaction", "poster", "cite",
    "background", "ping", "manifest", "longdesc", "xlink:href",
})

#: The one carve-out: an **inline image**. The save-time reject-list
#: (task 21) permits "a `data:` URL that is an image" and the sandbox's
#: CSP (task 22) permits `img-src data:`, so refusing it here would make a
#: capability the rest of the design grants unreachable. It is narrow on
#: purpose — `src` on an image element only, never `href`, and never
#: `svg+xml`, which is a document that can carry script rather than a
#: bitmap.
_IMAGE_TAGS = frozenset({"img", "source"})
_INLINE_IMAGE_RE = re.compile(r"^data:image/(?!svg)[a-z0-9.+-]+[;,]", re.IGNORECASE)

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*)\s*:")
_CONTROL_RE = re.compile(r"[\x00-\x20\x7f]")
_ON_ATTR_RE = re.compile(r"^on[a-z]+$", re.IGNORECASE)


# ── the undefined that renders as nothing ────────────────────────────────

class _Empty(Undefined):
    """A missing path is empty, never an error (design §3.6.3: "a missing
    path resolves to empty … nothing raises"). Jinja's default `Undefined`
    already prints as `''`; this one also survives iteration and `len`, so
    `{% for x in nothing %}` renders its `{% else %}` instead of raising."""

    __slots__ = ()

    def __iter__(self):
        return iter(())

    def __len__(self) -> int:
        return 0

    def __bool__(self) -> bool:
        return False


# ── the sandbox ──────────────────────────────────────────────────────────

def _lookup(obj: Any, key: Any) -> Any:
    """The **only** way a template reaches into a value. A map gives up a
    key, a list gives up an index, and anything else — a string, a
    function, a module, an exception, a Python object of any kind — gives
    up nothing. This is what makes `{{ ''.__class__ }}` render empty
    rather than hand a template the type system."""
    if isinstance(obj, Mapping):
        try:
            if key in obj:
                return obj[key]
        except TypeError:
            pass
        return _Empty(name=str(key))
    if isinstance(obj, (list, tuple)) and isinstance(key, int) and not isinstance(key, bool):
        try:
            return obj[key]
        except IndexError:
            return _Empty(name=str(key))
    return _Empty(name=str(key))


class _SurfaceSandbox(SandboxedEnvironment):
    """`SandboxedEnvironment` with attribute access removed rather than
    filtered. The base class allows "safe" attributes and blocks the
    dangerous ones by name; here there is no allowed attribute at all, so
    there is no list to keep up to date and no new dunder to miss."""

    def getattr(self, obj: Any, attribute: str) -> Any:  # noqa: N802 (jinja API)
        return _lookup(obj, attribute)

    def getitem(self, obj: Any, argument: Any) -> Any:
        return _lookup(obj, argument)

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        return False

    def is_safe_callable(self, obj: Any) -> bool:
        # The comparator bridge is the one callable a compiled surface
        # template ever invokes, and this module puts it there itself.
        return obj is _compare


def _compare(left: Any, jinja_op: str, right: Any) -> bool:
    """Every `{% if %}` comparison in every surface lands here, so a
    surface and a workflow `branch` answer the same question the same way
    — and a comparison between mismatched types answers `False` instead of
    taking the render down with a `TypeError`."""
    return comparators.evaluate_jinja(left, jinja_op, right)


# ── the closed filter set ────────────────────────────────────────────────

def _missing(value: Any) -> bool:
    if isinstance(value, Undefined) or value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (bool, int, float)):
        return False
    try:
        return len(value) == 0
    except TypeError:
        return False


def _f_default(value: Any, fallback: Any = "") -> Any:
    """`{{ window | default("—") }}` — how a dash gets into the gap a
    missing optional input leaves (design §3.6.3)."""
    return fallback if _missing(value) else value


def _f_upper(value: Any) -> Any:
    return value.upper() if isinstance(value, str) else _unchanged(value)


def _f_lower(value: Any) -> Any:
    return value.lower() if isinstance(value, str) else _unchanged(value)


def _f_number(value: Any, places: Any = None) -> Any:
    n = comparators.as_number(value)
    if n is None:
        return _unchanged(value)
    try:
        digits = int(places) if places is not None else (0 if n == int(n) else 2)
    except (TypeError, ValueError):
        digits = 0 if n == int(n) else 2
    return f"{n:,.{max(0, min(digits, 10))}f}"


_ISO_TRAIL = re.compile(r"(Z|[+-]\d{2}:?\d{2})$")


def _f_date(value: Any, fmt: Any = None) -> Any:
    dt = _as_datetime(value)
    if dt is None:
        return _unchanged(value)
    if isinstance(fmt, str) and fmt:
        try:
            return dt.strftime(fmt)
        except (ValueError, TypeError):
            return _unchanged(value)
    # `%-d` is not portable; build the day without padding by hand.
    return f"{dt.day} {dt.strftime('%b %Y')}"


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            pass
        for pattern in ("%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%b %d %Y"):
            try:
                return datetime.strptime(text, pattern)
            except ValueError:
                continue
    return None


def _f_truncate(value: Any, length: Any = 80, suffix: str = "…") -> Any:
    if not isinstance(value, str):
        return _unchanged(value)
    try:
        limit = int(length)
    except (TypeError, ValueError):
        limit = 80
    if limit < 1 or len(value) <= limit:
        return value
    cut = max(0, limit - len(suffix))
    return value[:cut].rstrip() + suffix


def _f_join(value: Any, separator: Any = ", ") -> Any:
    if isinstance(value, str) or isinstance(value, Mapping):
        return _unchanged(value)
    try:
        items = list(value)
    except TypeError:
        return _unchanged(value)
    sep = separator if isinstance(separator, str) else ", "
    return sep.join(str(i) for i in items if not _missing(i))


def _f_count(value: Any) -> Any:
    try:
        return len(value)
    except TypeError:
        return _unchanged(value)


def _unchanged(value: Any) -> Any:
    """A filter on the wrong type returns its input unchanged (design
    §3.6.3) — except that an undefined input returns empty text, so a
    filtered missing field still renders as nothing rather than as the
    word `Undefined`."""
    return "" if isinstance(value, Undefined) else value


_FILTERS = {
    "default": _f_default, "upper": _f_upper, "lower": _f_lower,
    "number": _f_number, "date": _f_date, "truncate": _f_truncate,
    "join": _f_join, "count": _f_count,
}
assert set(_FILTERS) == set(FILTER_NAMES)


# ── the tests that carry the spoken comparators ──────────────────────────

_TESTS = {
    "empty": lambda value: comparators.evaluate(value, "is empty"),
    "containing": lambda value, item: comparators.evaluate(value, "contains", item),
    "matching": lambda value, pattern: comparators.evaluate(value, "matches", pattern),
}
assert set(_TESTS) == set(TEST_NAMES)


# ── the environment ──────────────────────────────────────────────────────

def _environment() -> _SurfaceSandbox:
    env = _SurfaceSandbox(autoescape=True, undefined=_Empty,
                          keep_trailing_newline=True)
    env.filters = dict(_FILTERS)   # replaces Jinja's table — `safe` is gone
    env.tests = dict(_TESTS)
    env.globals = {"__vori_cmp": _compare}
    return env


_ENV = _environment()


# ── the allow-list ───────────────────────────────────────────────────────

_ALLOWED_NODES: frozenset[type] = frozenset({
    nodes.Template, nodes.Output, nodes.TemplateData,
    nodes.For, nodes.If,
    nodes.Name, nodes.Const, nodes.Tuple,
    nodes.Getattr, nodes.Getitem,
    nodes.Filter, nodes.Test, nodes.Keyword,
    nodes.Compare, nodes.Operand,
    nodes.And, nodes.Or, nodes.Not,
})

#: How a refused construct is named back to the author. Jinja's class
#: names are not what a person wrote.
_NODE_WORDS: dict[str, str] = {
    "Call": "a function call",
    "Assign": "a {% set %} assignment",
    "AssignBlock": "a {% set %} block",
    "Macro": "a {% macro %}",
    "CallBlock": "a {% call %} block",
    "FilterBlock": "a {% filter %} block",
    "Block": "a {% block %}",
    "Extends": "template inheritance ({% extends %})",
    "Include": "including another template",
    "Import": "importing another template",
    "FromImport": "importing from another template",
    "With": "a {% with %} block",
    "Scope": "a scope block",
    "CondExpr": "an inline if expression",
    "Dict": "a dictionary literal",
    "List": "a list literal",
    "Slice": "a slice",
    "Add": "arithmetic", "Sub": "arithmetic", "Mul": "arithmetic",
    "Div": "arithmetic", "FloorDiv": "arithmetic", "Mod": "arithmetic",
    "Pow": "arithmetic", "Neg": "arithmetic", "Pos": "arithmetic",
    "Concat": "the ~ concatenation operator",
    "MarkSafe": "marking markup safe",
    "MarkSafeIfAutoescape": "marking markup safe",
}


#: Names Jinja puts in the render context itself. They cannot be climbed
#: (`_lookup` sees a non-Mapping and gives up), but `{{ self }}` printing
#: `<TemplateReference None>` into a person's screen is a wart, so the
#: name is refused rather than rendered.
_RESERVED_NAMES: frozenset[str] = frozenset({"self"})


def _word_for(node: nodes.Node) -> str:
    name = type(node).__name__
    return _NODE_WORDS.get(name, f"{name} is not part of a surface template")


def _check_node(node: nodes.Node, problems: list[str]) -> None:
    if type(node) not in _ALLOWED_NODES:
        problems.append(f"line {node.lineno}: {_word_for(node)} is not allowed "
                        f"in a surface template")
        return

    if isinstance(node, nodes.Filter):
        if node.name not in _FILTERS:
            problems.append(
                f"line {node.lineno}: there is no {node.name!r} filter — the set is "
                + " ".join(FILTER_NAMES))
        _check_static_args(node, "filter", node.name, problems)
    elif isinstance(node, nodes.Test):
        if node.name not in _TESTS:
            problems.append(
                f"line {node.lineno}: there is no {node.name!r} test — a surface "
                f"template has: is empty, is containing(…), is matching(…)")
        _check_static_args(node, "test", node.name, problems)
    elif isinstance(node, nodes.Compare):
        if len(node.ops) != 1:
            problems.append(f"line {node.lineno}: a chained comparison is not "
                            f"allowed — write one comparison per {{% if %}}")
        for operand in node.ops:
            if operand.op not in comparators.JINJA_COMPARE_OPS:
                problems.append(f"line {node.lineno}: {operand.op!r} is not one of "
                                f"the comparators: " + " ".join(comparators.NAMES))
    elif isinstance(node, nodes.For):
        if node.test is not None:
            problems.append(f"line {node.lineno}: a filtered loop "
                            f"({{% for x in y if … %}}) is not allowed — put the "
                            f"condition in an {{% if %}} inside the loop")
        if node.recursive:
            problems.append(f"line {node.lineno}: a recursive loop is not allowed")
    elif isinstance(node, nodes.Name):
        if node.name in _RESERVED_NAMES:
            problems.append(f"line {node.lineno}: {node.name!r} is Jinja's own name "
                            f"for the template, not one of this surface's inputs")
    elif isinstance(node, nodes.Getitem):
        if not isinstance(node.arg, nodes.Const):
            problems.append(f"line {node.lineno}: a lookup key must be written out "
                            f"({{{{ row['title'] }}}}), not computed")

    for child in node.iter_child_nodes():
        _check_node(child, problems)


def _check_static_args(node: nodes.Node, what: str, name: str,
                       problems: list[str]) -> None:
    """A filter's or test's arguments come from the template, never from
    the data — `{{ x | truncate(n) }}` where `n` is a pushed field is a
    computed argument and is refused."""
    if node.dyn_args is not None or node.dyn_kwargs is not None:
        problems.append(f"line {node.lineno}: * / ** arguments are not allowed")
    for arg in list(node.args) + [kw.value for kw in node.kwargs]:
        if not isinstance(arg, nodes.Const):
            problems.append(
                f"line {node.lineno}: the {what} {name!r} takes written-out "
                f"arguments only, not a value from the data")


# ── compare rewriting ────────────────────────────────────────────────────

def _rewrite(node: nodes.Node) -> nodes.Node:
    """Replace every `Compare` with a call to `__vori_cmp`, so a `{% if %}`
    goes through the shared comparator set rather than Python's operators.
    Runs *after* the allow-list, which is why it may introduce the one
    `Call` node a surface template is ever compiled with."""
    for field in node.fields:
        value = getattr(node, field, None)
        if isinstance(value, nodes.Node):
            setattr(node, field, _rewrite(value))
        elif isinstance(value, list):
            setattr(node, field, [_rewrite(v) if isinstance(v, nodes.Node) else v
                                  for v in value])
    if isinstance(node, nodes.Compare) and len(node.ops) == 1:
        operand = node.ops[0]
        call = nodes.Call(
            nodes.Name("__vori_cmp", "load"),
            [node.expr, nodes.Const(operand.op), operand.expr], [], None, None)
        call.set_lineno(node.lineno)
        return call
    return node


@lru_cache(maxsize=128)
def _compile(source: str):
    """Parse, check, rewrite, compile — cached, because the same surface
    renders many times and none of these steps depend on the data."""
    try:
        ast = _ENV.parse(source)
    except Exception as exc:  # jinja2.TemplateSyntaxError and friends
        raise HandlerError("invalid", f"template: {exc}") from None

    problems: list[str] = []
    _check_node(ast, problems)
    if problems:
        raise HandlerError("invalid", "template: " + "; ".join(problems))

    return _ENV.from_string(_rewrite(ast))


# ── data against `inputs` ────────────────────────────────────────────────

_LIST_TYPES = {"array", "list"}
_MAP_TYPES = {"object", "map", "dict", "record"}

#: What a declared-but-absent optional field resolves to. Empty means
#: empty in the shape the template will iterate or print (design §3.6.3).
_EMPTY_FOR = {"array": [], "list": [], "object": {}, "map": {}, "dict": {},
              "record": {}}


def _declared_type(spec: Any) -> str:
    if isinstance(spec, Mapping):
        return str(spec.get("type") or "").strip().lower()
    return ""


def bind(inputs: Mapping[str, Any], data: Mapping[str, Any], *,
         where: str = "this surface") -> dict[str, Any]:
    """The render context: **only** what `inputs` declared, validated.

    Three rules, all from SU-11 / design §3.6.3:

    - a **missing required** field refuses, naming the field, so the
      sender learns now rather than two turns later from "it did not
      render";
    - a **missing optional** field resolves to empty (`default:` is how a
      dash gets there instead);
    - a field the surface did **not declare** is dropped. A push cannot
      introduce a name the template was not written against, which is why
      the template never needs to guard what it reads.
    """
    if not isinstance(inputs, Mapping):
        inputs = {}
    if not isinstance(data, Mapping):
        raise HandlerError("invalid", f"data: {where} takes a map of field name "
                                      f"to value")

    context: dict[str, Any] = {}
    for name, spec in inputs.items():
        if not isinstance(name, str) or not name:
            continue
        declared = _declared_type(spec)
        required = bool(spec.get("required")) if isinstance(spec, Mapping) else False
        present = name in data and data[name] is not None

        if not present:
            if required:
                raise HandlerError(
                    "invalid",
                    f"{name}: required by {where}, and the pushed data has no "
                    f"{name}")
            empty = _EMPTY_FOR.get(declared, "")
            context[name] = list(empty) if isinstance(empty, list) else (
                dict(empty) if isinstance(empty, dict) else empty)
            continue

        value = data[name]
        if declared in _LIST_TYPES and not isinstance(value, (list, tuple)):
            raise HandlerError(
                "invalid",
                f"{name}: {where} declares {name} as a list, and the pushed "
                f"value is {type(value).__name__}")
        if declared in _MAP_TYPES and not isinstance(value, Mapping):
            raise HandlerError(
                "invalid",
                f"{name}: {where} declares {name} as a map, and the pushed "
                f"value is {type(value).__name__}")
        context[name] = list(value) if isinstance(value, tuple) else value

    return context


# ── the URL scheme check ─────────────────────────────────────────────────

def _scheme_ok(value: str | None) -> bool:
    """`http`, `https`, `mailto` and nothing else — including nothing at
    all. Control characters are stripped first, so `java&#9;script:` does
    not sneak past by breaking the word up."""
    if not value:
        return False
    cleaned = _CONTROL_RE.sub("", value)
    match = _SCHEME_RE.match(cleaned)
    return bool(match) and match.group(1).lower() in ALLOWED_SCHEMES


def _one_url_ok(value: str | None, *, inline_image: bool) -> bool:
    if inline_image and value and _INLINE_IMAGE_RE.match(_CONTROL_RE.sub("", value)):
        return True
    return _scheme_ok(value)


def _attr_ok(name: str, value: str | None, tag: str) -> bool:
    if _ON_ATTR_RE.match(name):
        return False
    inline_image = name in ("src", "srcset") and tag in _IMAGE_TAGS
    if name == "srcset":
        if not value:
            return False
        # `srcset` is comma-separated `url descriptor` pairs; each URL is
        # checked on its own.
        return all(_one_url_ok(candidate.strip().split()[0], inline_image=inline_image)
                   for candidate in value.split(",") if candidate.strip())
    return _one_url_ok(value, inline_image=inline_image)


class _Scrub(HTMLParser):
    """One pass over the *rendered* document. It edits only the spans it
    has a reason to touch and copies everything else through byte for
    byte, so an author's markup is never re-serialised behind their back.

    Two edits, both from design §3.6.3:

    - an `<a>` whose `href` is not `http`/`https`/`mailto` loses its tags
      and **degrades to its label as plain text** — the words survive, the
      link does not;
    - any other URL-valued attribute that fails the same check is dropped
      from its tag, as is any `on*` handler a pushed value managed to
      produce in an unquoted attribute position.
    """

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self.source = source
        self.edits: list[tuple[int, int, str]] = []
        self._line_starts = [0]
        for line in source.splitlines(keepends=True):
            self._line_starts.append(self._line_starts[-1] + len(line))
        self._anchors: list[bool] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        if line - 1 >= len(self._line_starts):
            return len(self.source)
        return self._line_starts[line - 1] + col

    def _bad_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> list[str]:
        return [name for name, value in attrs
                if (name.lower() in URL_ATTRS or _ON_ATTR_RE.match(name))
                and not _attr_ok(name.lower(), value, tag.lower())]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        bad = self._bad_attrs(tag, attrs)
        start = self._offset()
        raw = self.get_starttag_text() or ""
        if tag == "a":
            degrade = "href" in [b.lower() for b in bad]
            self._anchors.append(degrade)
            if degrade:
                self.edits.append((start, start + len(raw), ""))
                return
        if bad:
            self.edits.append((start, start + len(raw), _strip_attrs(raw, bad)))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        bad = self._bad_attrs(tag, attrs)
        if bad:
            start = self._offset()
            raw = self.get_starttag_text() or ""
            self.edits.append((start, start + len(raw), _strip_attrs(raw, bad)))

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or not self._anchors:
            return
        if self._anchors.pop():
            start = self._offset()
            close = self.source.find(">", start)
            end = len(self.source) if close < 0 else close + 1
            self.edits.append((start, end, ""))

    def apply(self) -> str:
        if not self.edits:
            return self.source
        out: list[str] = []
        cursor = 0
        for start, end, replacement in sorted(self.edits):
            if start < cursor:
                continue
            out.append(self.source[cursor:start])
            out.append(replacement)
            cursor = end
        out.append(self.source[cursor:])
        return "".join(out)


def _strip_attrs(raw_tag: str, names: list[str]) -> str:
    """Remove named attributes from a raw start tag, leaving the rest of
    the author's text — spacing, casing, quoting — exactly as written."""
    out = raw_tag
    for name in names:
        pattern = re.compile(
            r"\s+" + re.escape(name) + r"\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]*)",
            re.IGNORECASE)
        out = pattern.sub("", out)
    return out


def _scrub(html: str) -> str:
    parser = _Scrub(html)
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        # A parse that cannot finish means the scheme check did not run,
        # and a document the check did not see must not be shown.
        raise HandlerError("invalid", "template: the filled document is not "
                                      "markup the URL check could read")
    return parser.apply()


# ── the entry point ──────────────────────────────────────────────────────

def fill(surface_def: Mapping[str, Any], data: Mapping[str, Any] | None = None) -> str:
    """Fill `surface_def["template"]` with `data`, returning the markup.

    Raises `HandlerError("invalid", …)` naming what was wrong — a missing
    required field, a construct the template is not allowed to use, a
    pushed value of the wrong shape. Everything else renders: a missing
    optional is empty, a filter on the wrong type passes its input
    through, a comparison between mismatched types is `False`.

    The `styles` block is not touched here — assembling the document
    (trusted preamble, the surface's `<style>`, the CSP) is task 22's
    iframe host, which is where the theme tokens live.
    """
    if not isinstance(surface_def, Mapping):
        raise HandlerError("invalid", "surface: expected a surface definition")

    template_text = surface_def.get("template")
    if not isinstance(template_text, str):
        raise HandlerError("invalid", "template: must be text")

    slug = str(surface_def.get("slug") or "").strip()
    where = f"surface {slug!r}" if slug else "this surface"

    context = bind(surface_def.get("inputs") or {}, data or {}, where=where)
    template = _compile(template_text)
    try:
        rendered = template.render(context)
    except HandlerError:
        raise
    except Exception as exc:
        raise HandlerError("invalid", f"template: {where} did not render — "
                                      f"{type(exc).__name__}: {exc}") from None
    return _scrub(rendered)
