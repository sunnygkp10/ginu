#!/usr/bin/env python3
"""extensions/20 — the surface fill engine (`vori/extensions/surfaces_fill.py`
and `vori/extensions/comparators.py`, Extensions design §3.6.3,
implementation task 20 `surfacefill`).

Guards, the spec's own list:
  - HTML and attribute escaping
  - a missing optional input resolves to empty; a missing required input
    refuses, naming the field
  - a for-loop repeats correctly
  - if / elif / else branches render correctly
  - each of the eight filters works
  - a templated `{{ ''.__class__ }}`-style escape is blocked or renders
    inert, and never executes
  - an `href` with a scheme that is not http/https/mailto degrades to its
    label as plain text

Plus the two things the spec asks for that only show up next door: the
closed comparator set lives in `comparators.py` so task 57's workflow
`branch` step imports it rather than growing a second copy, and a surface
only ever sees the fields its `inputs` declared.

Everything asserted here is what a person would see on screen or hear
read back — rendered markup and refusal messages — not the shape of the
AST walk or the environment that produced them.

Run:  python scripts/test_extensions_surface_fill.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def surface(template: str, inputs: dict | None = None, slug: str = "demo") -> dict:
    return {"slug": slug, "name": slug, "inputs": inputs or {}, "template": template,
            "styles": "", "sample": {}, "notes": ""}


def refused(fn) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        return e.message or "(empty message)"
    return ""


class Canary:
    """A value that records the moment anything reads an attribute off it.
    Handed to a template as data: if the engine ever falls back to real
    Python attribute access instead of a dict-key lookup, this notices."""

    def __init__(self) -> None:
        self.touched: list[str] = []

    def __getattr__(self, name: str):  # only called for names not set above
        self.touched.append(name)
        return "REACHED"


def main() -> int:
    from vori.extensions import comparators
    from vori.extensions.surfaces_fill import fill

    # ── escaping ────────────────────────────────────────────────────────
    print("a pushed value is text, never markup")
    out = fill(surface("<p>{{ title }}</p>", {"title": {"type": "string"}}),
               {"title": "<script>alert(1)</script>"})
    check("markup in a value renders as text", "<script>" not in out, out)
    check("the words survive", "alert(1)" in out, out)
    check("it is escaped, not deleted", "&lt;script&gt;" in out, out)

    print("a pushed value in an attribute cannot break out of the quotes")
    out = fill(surface('<p title="{{ t }}">x</p>', {"t": {"type": "string"}}),
               {"t": '" onmouseover="alert(1)'})
    check("the closing quote is escaped away", '&#34;' in out, out)
    check("no second attribute is created", out.count('="') == 1, out)
    check("no live handler attribute appears", 'onmouseover="alert' not in out, out)
    check("the paragraph still renders", ">x</p>" in out, out)

    print("a value that produces a handler attribute in an unquoted position is dropped")
    out = fill(surface("<p {{ attr }}>hello</p>", {"attr": {"type": "string"}}),
               {"attr": "onclick=alert(1)"})
    check("no onclick reaches the document", "onclick" not in out, out)
    check("the content survives", "hello" in out, out)

    # ── required / optional ─────────────────────────────────────────────
    print("a missing required input refuses, naming the field")
    msg = refused(lambda: fill(
        surface("<h1>{{ headline }}</h1>",
                {"headline": {"type": "string", "required": True}}, slug="report"),
        {}))
    check("it refuses", msg != "", "rendered instead of refusing")
    check("the refusal names the field", "headline" in msg, msg)
    check("the refusal names the surface", "report" in msg, msg)

    print("a missing optional input resolves to empty")
    out = fill(surface("<p>[{{ window }}]</p>", {"window": {"type": "string"}}), {})
    check("the gap is empty, not the word None", out == "<p>[]</p>", out)

    out = fill(surface('<p>[{{ window | default("—") }}]</p>',
                       {"window": {"type": "string"}}), {})
    check("default is how a dash gets there instead", out == "<p>[—]</p>", out)

    out = fill(surface("<ul>{% for t in tickets %}<li>x</li>{% endfor %}</ul>",
                       {"tickets": {"type": "array"}}), {})
    check("a missing optional list loops zero times", out == "<ul></ul>", out)

    print("only the declared inputs reach the template")
    out = fill(surface("<p>[{{ declared }}][{{ sneaked }}]</p>",
                       {"declared": {"type": "string"}}),
               {"declared": "yes", "sneaked": "no"})
    check("a field inputs did not declare is dropped", out == "<p>[yes][]</p>", out)

    print("a pushed value of the wrong shape refuses, naming the field")
    msg = refused(lambda: fill(
        surface("{% for t in tickets %}{{ t }}{% endfor %}",
                {"tickets": {"type": "array"}}),
        {"tickets": "not a list"}))
    check("a string where a list was declared refuses", msg != "")
    check("the refusal names the field", "tickets" in msg, msg)

    # ── the for-loop ────────────────────────────────────────────────────
    print("a for-loop repeats its block once per item")
    tmpl = ("<ul>{% for t in tickets %}<li>{{ t.title }} — {{ t['owner'] }}</li>"
            "{% else %}<li>nothing open</li>{% endfor %}</ul>")
    inputs = {"tickets": {"type": "array", "required": True}}
    out = fill(surface(tmpl, inputs),
               {"tickets": [{"title": "Roof leak", "owner": "Sam"},
                            {"title": "Boiler", "owner": "Ada"}]})
    check("both rows rendered",
          out == "<ul><li>Roof leak — Sam</li><li>Boiler — Ada</li></ul>", out)

    out = fill(surface(tmpl, inputs), {"tickets": []})
    check("an empty list renders the else block",
          out == "<ul><li>nothing open</li></ul>", out)

    out = fill(surface(tmpl, inputs), {"tickets": [{"title": "<b>Roof</b>"}]})
    check("a value inside a loop is escaped too", "<b>Roof</b>" not in out, out)
    check("a field the row does not have is empty",
          out == "<ul><li>&lt;b&gt;Roof&lt;/b&gt; — </li></ul>", out)

    # ── if / elif / else ────────────────────────────────────────────────
    print("if / elif / else picks exactly one branch")
    tmpl = ("{% if count is empty %}<p>none</p>"
            "{% elif count > 5 %}<p>lots</p>"
            "{% elif count > 1 %}<p>a few</p>"
            "{% else %}<p>one</p>{% endif %}")
    inputs = {"count": {"type": "number"}}
    check("the if branch", fill(surface(tmpl, inputs), {}) == "<p>none</p>")
    check("the first elif", fill(surface(tmpl, inputs), {"count": 9}) == "<p>lots</p>")
    check("the second elif", fill(surface(tmpl, inputs), {"count": 3}) == "<p>a few</p>")
    check("the else", fill(surface(tmpl, inputs), {"count": 1}) == "<p>one</p>")

    print("every comparator reads the same in a template as in a workflow branch")
    cases = [
        ('{% if s == "open" %}y{% else %}n{% endif %}', {"s": "Open"}, "y", "is"),
        ('{% if s != "open" %}y{% else %}n{% endif %}', {"s": "shut"}, "y", "is not"),
        ('{% if "urgent" in tags %}y{% else %}n{% endif %}', {"tags": ["urgent"]}, "y",
         "contains"),
        ('{% if "urgent" not in tags %}y{% else %}n{% endif %}', {"tags": ["calm"]},
         "y", "not contains"),
        ('{% if s is containing("ur") %}y{% else %}n{% endif %}', {"s": "urgent"}, "y",
         "is containing"),
        ('{% if s is matching("^ur") %}y{% else %}n{% endif %}', {"s": "URGENT"}, "y",
         "is matching"),
        ('{% if s is empty %}y{% else %}n{% endif %}', {"s": "   "}, "y", "is empty"),
        ('{% if s is not empty %}y{% else %}n{% endif %}', {"s": "x"}, "y",
         "is not empty"),
        ('{% if n > 3 %}y{% else %}n{% endif %}', {"n": 4}, "y", ">"),
        ('{% if n < 3 %}y{% else %}n{% endif %}', {"n": 2}, "y", "<"),
        ('{% if n >= 3 %}y{% else %}n{% endif %}', {"n": 3}, "y", ">="),
        ('{% if n <= 3 %}y{% else %}n{% endif %}', {"n": 3}, "y", "<="),
    ]
    all_inputs = {"s": {"type": "string"}, "n": {"type": "number"},
                  "tags": {"type": "array"}}
    for tmpl, data, want, label in cases:
        got = fill(surface(tmpl, all_inputs), data)
        check(f"{label} holds", got == want, f"{tmpl} with {data} gave {got!r}")

    print("a comparison between mismatched types is false, not a crash")
    out = fill(surface('{% if n > "words" %}y{% else %}n{% endif %}',
                       {"n": {"type": "number"}}), {"n": 5})
    check("a number against a word answers no", out == "n", out)

    print("the comparator set is one shared module, importable by Workflows")
    check("all ten comparators are named",
          comparators.NAMES == ("is", "is not", "contains", "matches", "is empty",
                                "is not empty", ">", "<", ">=", "<="),
          str(comparators.NAMES))
    check("`is` compares text loosely",
          comparators.evaluate("Open ", "is", "open"))
    check("`is not` is its negation",
          comparators.evaluate("shut", "is not", "open"))
    check("`contains` reads a list", comparators.evaluate(["a", "b"], "contains", "b"))
    check("`contains` reads a string", comparators.evaluate("urgent", "contains", "GEN"))
    check("`matches` is a pattern", comparators.evaluate("ABC-12", "matches", r"^abc-\d+"))
    check("`is empty` on nothing", comparators.evaluate(None, "is empty"))
    check("`is empty` is not true of zero",
          not comparators.evaluate(0, "is empty"))
    check("`is not empty` on a list", comparators.evaluate([1], "is not empty"))
    check("`>` on numeric strings", comparators.evaluate("10", ">", "9"))
    check("`<=` on numbers", comparators.evaluate(3, "<=", 3))
    check("comparing a list to a number is false, not an error",
          comparators.evaluate([1, 2], ">", 3) is False)
    bad = ""
    try:
        comparators.evaluate(1, "roughly", 2)
    except ValueError as e:
        bad = str(e)
    check("a comparator outside the set is rejected by name", "roughly" in bad, bad)

    # ── the eight filters ───────────────────────────────────────────────
    print("the eight filters, one at a time")
    f_inputs = {"v": {"type": "string"}, "n": {"type": "number"},
                "l": {"type": "array"}, "d": {"type": "string"}}
    filters = [
        ('{{ missing | default("—") }}', {}, "—", "default fills a gap"),
        ('{{ v | default("—") }}', {"v": "here"}, "here", "default leaves a value alone"),
        ("{{ v | upper }}", {"v": "on call"}, "ON CALL", "upper"),
        ("{{ v | lower }}", {"v": "On Call"}, "on call", "lower"),
        ("{{ n | number }}", {"n": 1234567}, "1,234,567", "number groups thousands"),
        ("{{ n | number(2) }}", {"n": 3.14159}, "3.14", "number takes decimal places"),
        ("{{ d | date }}", {"d": "2026-09-07T10:30:00Z"}, "7 Sep 2026", "date"),
        ('{{ d | date("%Y") }}', {"d": "2026-09-07"}, "2026", "date takes a format"),
        ('{{ d | date(fmt="%Y") }}', {"d": "2026-09-07"}, "2026",
         "a filter argument can be named"),
        ("{{ v | truncate(8) }}", {"v": "a very long headline"}, "a very…",
         "truncate shortens"),
        ("{{ v | truncate(8) }}", {"v": "short"}, "short", "truncate leaves short text"),
        ('{{ l | join(" and ") }}', {"l": ["Sam", "Ada"]}, "Sam and Ada", "join"),
        ("{{ l | count }}", {"l": ["a", "b", "c"]}, "3", "count"),
    ]
    for tmpl, data, want, label in filters:
        got = fill(surface(tmpl, f_inputs), data)
        check(label, got == want, f"{tmpl} gave {got!r}, wanted {want!r}")

    print("a filter on the wrong type passes its input through")
    check("upper on a list", fill(surface("{{ l | upper }}", f_inputs),
                                  {"l": ["a"]}) == "[&#39;a&#39;]")
    check("number on a word", fill(surface("{{ v | number }}", f_inputs),
                                   {"v": "abc"}) == "abc")
    check("date on a word", fill(surface("{{ v | date }}", f_inputs),
                                 {"v": "someday"}) == "someday")
    check("join on a string", fill(surface("{{ v | join }}", f_inputs),
                                   {"v": "abc"}) == "abc")

    print("there is no ninth filter")
    msg = refused(lambda: fill(surface("{{ v | safe }}", f_inputs), {"v": "<b>x</b>"}))
    check("`safe` does not exist", msg != "", "safe was accepted")
    check("the refusal lists what does exist", "default" in msg and "count" in msg, msg)

    # ── the sandbox ─────────────────────────────────────────────────────
    print("a template cannot climb out through Python's object model")
    check("{{ ''.__class__ }} renders empty",
          fill(surface("[{{ ''.__class__ }}]"), {}) == "[]")
    check("{{ ''.__class__.__mro__ }} renders empty",
          fill(surface("[{{ ''.__class__.__mro__ }}]"), {}) == "[]")
    check("a chain over __subclasses__ never yields a class",
          fill(surface("[{% for c in ''.__class__.__mro__ %}{{ c }}{% endfor %}]"),
               {}) == "[]")
    msg = refused(lambda: fill(surface("{{ ''.__class__.__mro__[1].__subclasses__() }}"), {}))
    check("calling anything is refused outright", msg != "", "a call was compiled")
    check("the refusal says so in words", "function call" in msg, msg)
    for hostile, why in [
        ("{% set x = ''.__class__ %}{{ x }}", "{% set %}"),
        ("{% import 'os' as os %}{{ os }}", "{% import %}"),
        ("{% include 'secrets.yaml' %}", "{% include %}"),
        ("{% extends 'other' %}", "{% extends %}"),
        ("{% macro m() %}{% endmacro %}", "{% macro %}"),
        ("{% filter upper %}x{% endfilter %}", "{% filter %} block"),
        ("{{ self._TemplateReference__context }}", None),
    ]:
        got_msg = refused(lambda h=hostile: fill(surface(h), {}))
        rendered = "" if got_msg else fill(surface(hostile), {})
        check(f"{why or hostile} is refused or inert",
              got_msg != "" or rendered.strip() == "",
              f"rendered {rendered!r}")

    print("nothing reaches a real Python attribute — a canary proves it")
    canary = Canary()
    out = fill(surface("[{{ thing.boom }}][{{ thing['boom'] }}]",
                       {"thing": {"type": "string"}}), {"thing": canary})
    check("attribute access on a pushed object renders empty", out == "[][]", out)
    check("the object was never touched", canary.touched == [], str(canary.touched))

    print("the environment's own names give a surface nothing")
    for name in ("config", "self", "namespace", "range", "lipsum", "cycler"):
        src = f"[{{{{ {name} }}}}]"
        got_msg = refused(lambda s=src: fill(surface(s), {}))
        rendered = "" if got_msg else fill(surface(src), {})
        check(f"{{{{ {name} }}}} is refused or empty",
              got_msg != "" or rendered == "[]", f"rendered {rendered!r}")

    print("a template that is not part of the language refuses in plain words")
    msg = refused(lambda: fill(surface("{{ 2 + 2 }}"), {}))
    check("arithmetic is refused", "arithmetic" in msg, msg)
    msg = refused(lambda: fill(surface("{% if a %}x")))
    check("unfinished markup refuses rather than rendering half", msg != "", msg)

    # ── the URL scheme check ────────────────────────────────────────────
    print("an href degrades to its label unless it is http, https or mailto")
    a_inputs = {"link": {"type": "string"}, "label": {"type": "string"}}
    tmpl = '<a href="{{ link }}">{{ label }}</a>'
    out = fill(surface(tmpl, a_inputs), {"link": "https://vori.dev", "label": "Docs"})
    check("https survives whole", out == '<a href="https://vori.dev">Docs</a>', out)
    out = fill(surface(tmpl, a_inputs), {"link": "http://vori.dev", "label": "Docs"})
    check("http survives", "<a href=" in out, out)
    out = fill(surface(tmpl, a_inputs), {"link": "mailto:sam@example.com",
                                         "label": "Email Sam"})
    check("mailto survives", "<a href=" in out, out)

    for scheme in ("javascript:alert(1)", "data:text/html,<b>x</b>", "vbscript:x",
                   "file:///etc/passwd", "/relative/path", "#anchor"):
        out = fill(surface(tmpl, a_inputs), {"link": scheme, "label": "Click me"})
        check(f"{scheme.split(':')[0]} degrades to plain text",
              out == "Click me", out)

    out = fill(surface(tmpl, a_inputs),
               {"link": "java\tscript:alert(1)", "label": "Click me"})
    check("a scheme broken up by a control character still degrades",
          out == "Click me", out)

    out = fill(surface('<a href="{{ link }}"><b>bold</b> label</a>', a_inputs),
               {"link": "javascript:alert(1)"})
    check("the label's own markup survives the degrade",
          out == "<b>bold</b> label", out)

    out = fill(surface('<p><a href="{{ a }}">one</a> and <a href="{{ b }}">two</a></p>',
                       {"a": {"type": "string"}, "b": {"type": "string"}}),
               {"a": "javascript:x", "b": "https://vori.dev"})
    check("only the bad anchor degrades",
          out == '<p>one and <a href="https://vori.dev">two</a></p>', out)

    print("other URL-valued attributes lose the attribute, not the element")
    out = fill(surface('<img src="{{ u }}" alt="chart">', {"u": {"type": "string"}}),
               {"u": "http://evil.test/track.gif"})
    check("a remote http image is allowed through the fill",
          'src="http://evil.test/track.gif"' in out, out)
    out = fill(surface('<img src="{{ u }}" alt="chart">', {"u": {"type": "string"}}),
               {"u": "javascript:alert(1)"})
    check("a javascript src is dropped", "javascript" not in out, out)
    check("the image element and its alt text survive", 'alt="chart"' in out, out)
    out = fill(surface('<img src="{{ u }}" alt="chart">', {"u": {"type": "string"}}),
               {"u": "data:image/png;base64,iVBORw0KGgo="})
    check("an inline data: image is kept — the CSP allows exactly that",
          "data:image/png" in out, out)
    out = fill(surface('<img src="{{ u }}" alt="chart">', {"u": {"type": "string"}}),
               {"u": "data:image/svg+xml;base64,PHN2Zz4="})
    check("an inline SVG is not — it is a document, not a bitmap",
          "svg" not in out, out)

    print("the author's own markup is returned untouched when nothing is wrong")
    original = ('<section class="wrap">\n  <h2>Report</h2>\n'
                '  <p>Plain &amp; simple &mdash; no changes.</p>\n</section>\n')
    check("a clean document comes back byte for byte",
          fill(surface(original), {}) == original,
          repr(fill(surface(original), {})))

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
