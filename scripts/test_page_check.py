"""The page validator (htmlpad design §7.1, tasks 1.2 and 1.3).

Each rule gets fixtures that fail with that rule's name and nothing else,
so a refusal always points at the one thing wrong. The valid code-review
fixture must pass clean and yield the manifest the design describes.

Run:  python scripts/test_page_check.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from vori.pages import check  # noqa: E402

FIXTURES = HERE / "fixtures" / "pages"


def page(body: str, *, attrs: str = 'data-page="plain" data-title="T"', style: str = "") -> str:
    st = f"<style>{style}</style>" if style else ""
    return f"<article {attrs}>{st}{body}</article>"


OK_SECTION = '<section id="a" data-label="A"><h2>A</h2><p>x</p></section>'

#: rule → fragments that must fail with exactly that rule.
STRUCTURE: dict[str, list[str]] = {
    "root": [
        OK_SECTION,                                                  # no article
        page(OK_SECTION) + page('<section id="b" data-label="B"></section>'),
        page(OK_SECTION, attrs='data-title="T"'),                    # no data-page
        page(OK_SECTION, attrs='data-page="slides" data-title="T"'),
        page(OK_SECTION, attrs='data-page="plain"'),                 # no title
        page(OK_SECTION, attrs='data-page="plain" data-title="  "'),
        "<p>stray</p>" + page(OK_SECTION),
        "loose text " + page(OK_SECTION),
    ],
    "anchor": [
        page("<p>no sections at all</p>"),
        page('<section data-label="A"></section>'),                  # no id
        page('<section id="A" data-label="A"></section>'),           # uppercase
        page('<section id="1a" data-label="A"></section>'),
        page('<section id="a_b" data-label="A"></section>'),
        page('<section id="' + "a" * 41 + '" data-label="A"></section>'),
        page('<section id="a" data-label="A"></section><section id="a" data-label="B"></section>'),
        page('<section id="a"></section>'),                          # no label
        page('<section id="a" data-label="' + "x" * 61 + '"></section>'),
        page(OK_SECTION.replace("<p>x</p>", '<div id="sub" data-anchor>no label</div>')),
    ],
    "steps": [
        page('<section id="a" data-label="A" data-step="2"></section>'),
        page('<section id="a" data-label="A" data-step="1"></section>'
             '<section id="b" data-label="B" data-step="3"></section>'),
        page('<section id="a" data-label="A" data-step="2"></section>'
             '<section id="b" data-label="B" data-step="1"></section>'),
        page('<section id="a" data-label="A" data-step="one"></section>'),
        page('<section id="a" data-label="A"><p data-step="1">not an anchor</p></section>'),
    ],
    "size": [
        page(OK_SECTION + "<p>" + "x" * (257 * 1024) + "</p>"),
        page(OK_SECTION + "<i></i>" * 4000),
    ],
}


def sec(inner: str) -> str:
    return page(f'<section id="a" data-label="A"><h2>A</h2>{inner}</section>')


def styled(css: str) -> str:
    return page(OK_SECTION, style=css)


#: task 1.3 — the shared scanner under the page policy, and page-only rules.
SAFETY: dict[str, list[str]] = {
    "script": [
        sec("<script>alert(1)</script>"),
        sec('<p onclick="x()">tap</p>'),
        sec('<svg><circle onload="x()"/></svg>'),
        sec('<img alt="" src="javascript:alert(1)">'),
        sec('<img alt="" srcset="vb&#09;script:x">'),
    ],
    "forbidden-element": [
        sec('<a href="https://example.com">link</a>'),
        sec('<meta http-equiv="refresh" content="0">'),
        sec("<base>"),
        sec("<iframe></iframe>"),
        sec("<form></form>"),
        sec("<link>"),
        sec("<object></object>"),
    ],
    "external-url": [
        sec('<img alt="" src="https://example.com/x.png">'),
        sec('<img alt="" srcset="//cdn.example/x.png 2x">'),
        styled(".k { background-image: url(https://example.com/x.png) }"),
        styled("@import 'https://example.com/x.css';"),
        styled("@font-face { font-family: var(--font-label); src: url(https://example.com/f.woff) }"),
    ],
    "data-url": [
        sec('<img alt="" src="data:text/html,hi">'),
        sec('<img alt="" src="data:image/svg+xml,&lt;svg/&gt;">'),
    ],
    "colour": [
        styled(".k { color: #c00 }"),
        styled(".k { color: red }"),
        styled(".k { background: rgb(1, 2, 3) }"),
        styled(".k { color: var(--fg) }"),           # an app token, not a document one
        styled(".k { border-color: var(--accent) }"),
        sec('<svg><rect fill="var(--fg-muted)"/></svg>'),
        sec('<p style="color: var(--nope)">x</p>'),
    ],
    "font-size": [
        styled(".k { font-size: 14px }"),
        styled(".k { font-size: large }"),
        sec('<p style="font-size: 1.2em">x</p>'),
    ],
    "font-family": [
        styled(".k { font-family: Helvetica }"),
        styled(".k { font-family: var(--vori-font) }"),
        sec('<p style="font-family: \'Comic Sans MS\'">x</p>'),
    ],
    "motion": [
        styled(".k { transition: color var(--dur-enter) var(--ease-enter) }"),
        styled(".k { transition: all var(--dur-enter) }"),
        styled(".k { transition: opacity 200ms }"),
        styled(".k { transition: opacity var(--dur-enter) ease-in }"),
        styled(".k { transition: opacity var(--dur-meter-swell) }"),     # 3.2 s
        styled(".k { transition: opacity var(--dur-made-up) }"),
        styled(".k { transition-property: width }"),
        styled("@keyframes grow { from { width: 0 } to { width: 10px } }"
               " .k { animation: grow var(--dur-enter) var(--ease-enter) }"),
    ],
    "phone-fit": [
        sec("<table><tr><td>1</td><td>2</td><td>3</td></tr></table>"),
        styled(".k { width: 400px }"),
        styled(".k { min-width: 5in }"),
        sec('<div style="width: 600px">x</div>'),
        sec('<svg width="720" viewBox="0 0 10 10"></svg>'),
        styled(".k { white-space: nowrap }"),
        sec('<p style="white-space: pre">x</p>'),
    ],
}

#: Allowed by the page policy — each of these must pass clean.
CLEAN: list[str] = [
    styled(".k { color: var(--doc-ink); background: var(--doc-code-bg) }"),
    styled(".k { --mine: var(--doc-heading); border-color: var(--mine) }"),
    styled(".k { font-family: var(--font-label); font-size: var(--fs-label) }"),
    styled(".k { transition: opacity var(--dur-enter) var(--ease-enter), "
           "transform var(--dur-exit) var(--ease-move) }"),
    styled("@keyframes fade { from { opacity: 0 } to { opacity: 1 } }"
           " .k { animation: fade var(--dur-arrive) var(--ease-enter) both }"),
    styled(".kit-code { white-space: pre } .k { width: 300px; max-width: 900px }"),
    sec('<pre class="kit-code" style="white-space: pre">wide line</pre>'),
    sec('<svg viewBox="0 0 400 100" width="100%"><path stroke="var(--doc-rule)" '
        'fill="none" d="M0 0L10 10"/></svg>'),
    sec('<img alt="" src="data:image/png;base64,iVBORw0KGgo=">'),
    sec("<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table>"),
    sec("<p><code>a</code><code>b</code><b>c</b><i>d</i></p><p>x</p>"),
]

#: design §7.1's table. `marker`, `narration` and `extend` belong to layer 3
#: (narration, `page extend`) and have nothing to check in layer 1.
TABLE_7_1 = ("size", "script", "forbidden-element", "external-url", "data-url",
             "root", "anchor", "steps", "colour", "font-size", "motion", "phone-fit")
LATER = ("extend",)
#: design 14.2's recording rules. `doc-tokens` is the shared `colour` and
#: `font-family` rules (see check.py), not a rule of its own.
TABLE_14_2 = ("stage", "marker", "marker-scope", "narration", "duration")


def rules(fragment: str, narration: str | None = None) -> set[str]:
    return {r.rule for r in check.check(fragment, narration)}


REC_HTML = (FIXTURES / "recording.html").read_text()
REC_NARR = (FIXTURES / "recording.narration.md").read_text()


def rec(html: str | None = None, narr: str | None = None) -> tuple[str, str]:
    return (REC_HTML if html is None else html), (REC_NARR if narr is None else narr)


#: rule -> (html, narration) pairs that must fail with exactly that rule.
RECORDING: dict[str, list[tuple[str, str]]] = {
    "stage": [
        rec(REC_HTML.replace("padding: 4cqw", "padding: 20px")),
        rec(REC_HTML.replace("max-width: 60cqw", "max-width: 40rem")),
        rec(REC_HTML.replace("margin: 0 0 2cqw", "margin: 0 0 2vw")),
        rec(REC_HTML.replace('<pre class="kit-code">', '<pre class="kit-code" style="width: 300px">')),
        rec(narr=REC_NARR.replace("Nothing else to say.<at>end</at>", "")),     # empty scene
    ],
    "narration": [
        (REC_HTML, ""),                                                            # none at all
        rec(narr=REC_NARR.replace("## closing\n", "## closing-x\n")),             # scene unmatched both ways
        rec(narr=REC_NARR + "\n## extra\nNo scene for this.\n"),
        rec(narr=REC_NARR.replace("## closing", "## Closing")),                    # malformed id, line
        rec(narr=REC_NARR.replace("<at>delay</at>", "<at>Delay_1</at>")),
    ],
    "duration": [
        rec(narr=REC_NARR.replace("Nothing else to say.", "word " * 2000)),        # over 9,500
    ],
    "marker": [
        rec(narr=REC_NARR.replace("<at>delay</at>", "<at>nowhere</at>")),
    ],
    "marker-scope": [
        rec(narr=REC_NARR.replace("<at>risks</at>", "<at>delay</at>")),            # anchor in hunk-1
        rec(narr=REC_NARR.replace("<at>end</at>", "<at>summary</at>")),            # another scene
    ],
}


class StructureRules(unittest.TestCase):
    def test_each_fixture_fails_with_its_rule_only(self) -> None:
        for rule, fragments in STRUCTURE.items():
            for i, frag in enumerate(fragments):
                with self.subTest(rule=rule, i=i):
                    self.assertEqual(rules(frag), {rule})

    def test_minimal_page_is_clean(self) -> None:
        self.assertEqual(check.check(page(OK_SECTION)), [])

    def test_validate_withholds_manifest_on_refusal(self) -> None:
        refusals, man = check.validate(page("<p>none</p>"))
        self.assertTrue(refusals)
        self.assertIsNone(man)


class SafetyRules(unittest.TestCase):
    def test_each_fixture_fails_with_its_rule_only(self) -> None:
        for rule, fragments in SAFETY.items():
            for i, frag in enumerate(fragments):
                with self.subTest(rule=rule, i=i):
                    self.assertEqual(rules(frag), {rule})

    def test_allowed_styles_pass(self) -> None:
        for i, frag in enumerate(CLEAN):
            with self.subTest(i=i):
                self.assertEqual([(r.rule, r.message) for r in check.check(frag)], [])

    def test_every_table_rule_has_a_failing_fixture(self) -> None:
        covered = set(STRUCTURE) | set(SAFETY)
        self.assertEqual(sorted(set(TABLE_7_1) - covered), [])
        self.assertFalse(set(LATER) & covered)

    def test_messages_speak_of_pages(self) -> None:
        for frag in (sec("<script></script>"), styled(".k { color: red }")):
            for r in check.check(frag):
                self.assertNotIn("surface", r.message)


class CodeReviewFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.fragment = (FIXTURES / "review.html").read_text(encoding="utf-8")

    def test_no_refusals_and_five_steps(self) -> None:
        refusals, man = check.validate(self.fragment)
        self.assertEqual(refusals, [])
        self.assertEqual(man["kind"], "code-review")
        self.assertEqual(man["title"], "Review: token refresh")
        self.assertEqual(man["steps"], 5)
        sections = [(a["id"], a["label"], a["step"]) for a in man["anchors"]
                    if "-" not in a["id"] or a["id"] == "what-changed"]
        self.assertEqual(sections, [
            ("summary", "Summary", 1), ("what-changed", "What changed", 2),
            ("risks", "Risks", 3), ("attention", "Needs your call", 4),
            ("tests", "Tests", 5)])
        steps = {a["id"]: a["step"] for a in man["anchors"]}
        self.assertEqual(steps["hunk-2"], 2)
        self.assertEqual(steps["risk-retry"], 3)
        self.assertEqual(steps["ask-1"], 4)

    def test_plain_form(self) -> None:
        _, man = check.validate(self.fragment)
        plain = man["plain"]
        self.assertTrue(plain.startswith("# Review: token refresh\n\n## Summary\n"))
        for heading in ("## What changed", "## Risks", "## Needs your call", "## Tests"):
            self.assertIn(heading, plain)
        self.assertIn("```\nasync def token(self) -> str:", plain)   # entities decoded, fenced
        self.assertIn("- Cap the retries at five", plain)
        self.assertNotRegex(plain, r"<[a-z/]")                       # no markup survives
        self.assertNotIn("var(--doc", plain)                         # style text is silent
        self.assertEqual(plain.count("## Summary"), 1)               # h2 not doubled

    def test_outline_and_anchor_text(self) -> None:
        pg = check.parse(self.fragment)
        rows = {r["id"]: r for r in check.outline(pg)}
        self.assertTrue(rows["summary"]["text"].startswith("Moves the access-token"))
        self.assertLessEqual(len(rows["summary"]["text"]), 200)
        self.assertNotIn("text", rows["risk-retry"])
        self.assertIn("no attempt cap", check.anchor_text(pg, "risk-retry"))
        self.assertIsNone(check.anchor_text(pg, "nope"))


class ExplicitSteps(unittest.TestCase):
    def test_stepped_anchors_and_inheritance(self) -> None:
        frag = page(
            '<section id="intro" data-label="Intro">'
            '<div id="one" data-anchor data-label="One" data-step="1"><span id="in" data-anchor data-label="In"></span></div>'
            '<div id="two" data-anchor data-label="Two" data-step="2"></div>'
            '<div id="two-b" data-anchor data-label="Two b" data-step="2"></div></section>'
            '<section id="end" data-label="End"><div id="three" data-anchor data-label="Three" data-step="3"></div></section>')
        refusals, man = check.validate(frag)
        self.assertEqual(refusals, [])
        self.assertEqual(man["steps"], 3)
        self.assertEqual({a["id"]: a["step"] for a in man["anchors"]},
                         {"intro": 1, "one": 1, "in": 1, "two": 2, "two-b": 2,
                          "end": 3, "three": 3})


class RecordingRules(unittest.TestCase):
    def test_good_pair_is_clean(self) -> None:
        self.assertEqual([(r.rule, r.message) for r in check.check(REC_HTML, REC_NARR)], [])
        refusals, man = check.validate(REC_HTML, REC_NARR)
        self.assertEqual((refusals, man["kind"], man["steps"]), ([], "recording", 3))

    def test_each_fixture_fails_with_its_rule_only(self) -> None:
        for rule, pairs in RECORDING.items():
            for i, (html, narr) in enumerate(pairs):
                with self.subTest(rule=rule, i=i):
                    got = {(r.rule, r.message) for r in check.check(html, narr)}
                    self.assertEqual({r for r, _ in got}, {rule}, got)

    def test_narration_errors_carry_the_line(self) -> None:
        bad = REC_NARR.replace("## closing", "## Closing")
        line = bad.splitlines().index("## Closing") + 1
        msgs = [r.message for r in check.check(REC_HTML, bad)]
        self.assertTrue(any(f"line {line}" in m for m in msgs), msgs)

    def test_recording_without_narration_is_refused(self) -> None:
        self.assertEqual({r.rule for r in check.check(REC_HTML)}, {"narration"})

    def test_phone_fit_does_not_run_for_a_recording(self) -> None:
        wide = REC_HTML.replace("max-width: 60cqw", "max-width: 60cqw; white-space: nowrap")
        self.assertEqual(rules(wide, REC_NARR), set())
        # and a plain page with the same wording still fails phone-fit
        self.assertEqual(rules(styled(".k { white-space: nowrap }")), {"phone-fit"})

    def test_narration_is_ignored_for_other_kinds(self) -> None:
        self.assertEqual(check.check(page(OK_SECTION), "## nope\n<at>x</at>"), [])

    def test_duration_after_render(self) -> None:
        self.assertEqual(check.duration_refusals(372.0, 5_000_000), [])
        self.assertEqual({r.rule for r in check.duration_refusals(601.0, 1)}, {"duration"})
        self.assertEqual({r.rule for r in check.duration_refusals(10.0, 25 * 1024 * 1024)}, {"duration"})

    def test_every_recording_rule_has_a_failing_fixture(self) -> None:
        self.assertEqual(sorted(set(TABLE_14_2) - set(RECORDING)), [])


if __name__ == "__main__":
    unittest.main()
