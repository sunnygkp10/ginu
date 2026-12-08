#!/usr/bin/env python3
"""extensions/21 — the save-time mechanical reject-list
(`vori/extensions/surfaces_check.py`, Extensions design §3.6.5, task 21
`surfacecheck`).

Everything here is asserted through the behaviour a person meets: the save
either happens or it does not, the refusal names the specific thing, and
nothing is written to the vault when it does not. `check()` is called
directly only where the point is the shape of the returned list.

Guards, the spec's own list:
  - one case per rejected category, each blocking a `create` and an `update`
  - a compliant surface saves clean and round-trips
  - the drift guard: the colour tokens, the six type roles and the motion
    tokens the checker enforces are re-read from `tailwind.config.ts` and
    `index.css` by this test, independently of the generated JSON — and
    then exercised, so a list that drifted would both mismatch and stop
    refusing the right things
  - `problems()` never blocks a save

Run:  python scripts/test_extensions_surface_check.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_TS = os.path.join(REPO, "vori-web", "tailwind.config.ts")
INDEX_CSS = os.path.join(REPO, "vori-web", "src", "index.css")

FAILED = 0

# A surface that obeys every rule: theme tokens for colour, a type role as a
# class rather than a size, no motion, no fetch, one outbound link.
CLEAN_TEMPLATE = """
<section class="report">
  <h2 class="text-title">{{ title }}</h2>
  <p class="text-body muted">{{ window }}</p>
  <ul data-vori-each="tickets" data-vori-as="t">
    <li class="row">
      <span class="text-subhead">{{ t.title }}</span>
      <a href="https://example.com/tickets">open</a>
    </li>
  </ul>
  <style>.row { border-bottom: 1px solid var(--line); }</style>
</section>
""".strip()

CLEAN_STYLES = """
.report { background: var(--bg-raised); color: var(--fg); padding: 12px; }
.muted { color: var(--fg-muted); }
.row { display: flex; gap: 8px; align-items: baseline; }
""".strip()

CLEAN_INPUTS = {
    "title": {"type": "string", "required": True},
    "window": {"type": "string"},
    "tickets": {"type": "array", "required": True, "of": {"title": {"type": "string"}}},
}
CLEAN_SAMPLE = {"title": "On call", "window": "last 24h",
                "tickets": [{"title": "disk full"}]}


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the rejected categories, one case each ───────────────────────────────
#
# (label, template, styles, a word the refusal must name)

CASES: list[tuple[str, str, str, str]] = [
    ("a <script> element",
     '<div><script>alert(1)</script></div>', "", "script"),
    ("a <script type=module>",
     '<script type="module">export {}</script>', "", "script"),
    ("JSON-LD, which is still a <script>",
     '<script type="application/ld+json">{"a":1}</script>', "", "script"),
    ("an on* handler attribute",
     '<div onclick="go()">tap</div>', "", "onclick"),
    ("an on* handler nobody enumerated",
     '<div onpointerenter="go()">tap</div>', "", "onpointerenter"),
    ("a javascript: URL in href",
     '<a href="javascript:alert(1)">x</a>', "", "javascript:"),
    ("a javascript: URL split by whitespace",
     '<a href="java\nscript:alert(1)">x</a>', "", "javascript:"),
    ("a javascript: URL in CSS",
     "", 'a { background: url("javascript:alert(1)"); }', "javascript:"),
    ("an <iframe>", '<iframe></iframe>', "", "iframe"),
    ("an <object>", '<object data="x"></object>', "", "object"),
    ("an <embed>", '<embed>', "", "embed"),
    ("an <applet>", '<applet></applet>', "", "applet"),
    ("a <form>", '<form><input></form>', "", "form"),
    ("an external src in HTML",
     '<img src="https://cdn.example.com/a.png">', "", "fetches"),
    ("a protocol-relative src",
     '<img src="//cdn.example.com/a.png">', "", "fetches"),
    ("an external url() in CSS",
     "", '.a { background: url(https://cdn.example.com/a.png); }', "fetches"),
    ("an @import", "", '@import "https://cdn.example.com/x.css";', "@import"),
    ("an @font-face pointing outward",
     "", '@font-face { font-family: X; src: url(https://x/f.woff2); }', "font"),
    ("a link that is neither http, https nor mailto",
     '<a href="ftp://files.example.com">x</a>', "", "mailto"),
    ("a data: URL that is not an image",
     '<img src="data:text/html,<b>x</b>">', "", "data:"),
    ("a data:image/svg+xml URL, which is markup",
     '<img src="data:image/svg+xml,<svg/>">', "", "svg"),
    ("a blob: URL", '<img src="blob:https://x/abc">', "", "blob:"),
    ("an external <link rel>",
     '<link rel="stylesheet" href="https://cdn.example.com/x.css">', "", "link"),
    ("a font-size in a stylesheet", "", ".a { font-size: 13px; }", "font-size"),
    ("a font-size in an inline style",
     '<p style="font-size: 0.8rem">x</p>', "", "font-size"),
    ("a font-size in em", "", ".a { font-size: 1.2em; }", "font-size"),
    ("a font-size keyword", "", ".a { font-size: x-large; }", "font-size"),
    ("a font shorthand carrying a size",
     "", ".a { font: 12px/1.4 Lexend, sans-serif; }", "font"),
    ("a hex colour", "", ".a { color: #c0392b; }", "#c0392b"),
    ("a hex colour in an inline style",
     '<p style="color:#fff">x</p>', "", "colour"),
    ("an rgb() colour", "", ".a { background: rgb(12, 34, 56); }", "rgb()"),
    ("an hsl() colour", "", ".a { border-color: hsl(200 50% 40%); }", "hsl()"),
    ("a named CSS colour", "", ".a { color: tomato; }", "tomato"),
    ("a colour on an SVG presentation attribute",
     '<svg><circle fill="#abc" /></svg>', "", "colour"),
    ("a var() on a presentation attribute that is not a token",
     '<svg><circle fill="var(--brand)" /></svg>', "", "--brand"),
    ("a var() that is not a design token",
     "", ".a { color: var(--brand-purple); }", "--brand-purple"),
    ("a transition", "", ".a { transition: opacity 200ms ease; }", "animate"),
    ("a transition using only tokens, which is still a transition",
     "", ".a { transition: opacity var(--dur-enter) var(--ease-enter); }", "animate"),
    ("an animation", "", ".a { animation: pulse 1s infinite; }", "animate"),
    ("an @keyframes rule", "", "@keyframes pulse { to { opacity: 1; } }", "keyframes"),
    ("a duration that is not a token", "", ".a { animation-delay: 300ms; }", "animate"),
    ("an easing that is not a token",
     "", ".a { offset-rotate: 0deg; transition-timing-function: cubic-bezier(0,0,1,1); }",
     "animate"),
    ("a bare cubic-bezier outside a transition",
     "", ".a { --curve: cubic-bezier(0.1, 0, 0.9, 1); }", "easing"),
    ("a motion variable index.css does not define",
     "", ".a { --pause: var(--dur-invented); }", "--dur-invented"),
]


# ── the drift guard's own reading of the two source files ────────────────

def _brace_block(text: str, label: str) -> str:
    """The body of `label: { … }`, read line by line — deliberately a
    different method from the character scan in `design-tokens.mjs`, so the
    two agreeing means something."""
    lines = text.split("\n")
    start = next(i for i, line in enumerate(lines) if f"{label}: {{" in line)
    depth = 0
    started = False
    body: list[str] = []
    for line in lines[start:]:
        delta = line.count("{") - line.count("}")
        if started:
            if depth + delta <= 0:
                break
            body.append(line)
        depth += delta
        if not started and depth > 0:
            started = True
    return "\n".join(body)


def config_color_vars() -> set[str]:
    body = _brace_block(open(CONFIG_TS, encoding="utf-8").read(), "colors")
    return set(re.findall(r"'var\((--[\w-]+)\)'", body))


def config_type_role_vars() -> set[str]:
    body = _brace_block(open(CONFIG_TS, encoding="utf-8").read(), "fontSize")
    return set(re.findall(r"^\s*[\w-]+:\s*\['var\((--fs-[\w-]+)\)'", body, re.M))


def css_motion_vars() -> tuple[set[str], set[str]]:
    css = open(INDEX_CSS, encoding="utf-8").read()
    durations = set(re.findall(r"^\s*(--dur-[\w-]+)\s*:", css, re.M))
    easings = set(re.findall(r"^\s*(--ease-[\w-]+)\s*:", css, re.M))
    return durations, easings


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import design_tokens, surfaces, surfaces_check
        from vori.state.registry import HandlerError
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        def save(slug: str, template: str, styles: str, **extra):
            """Create a surface. Returns the HandlerError message, or '' when
            the save went through."""
            fields = {"name": slug, "slug": slug, "use_when": "showing a report",
                      "inputs": CLEAN_INPUTS, "sample": CLEAN_SAMPLE,
                      "template": template, "styles": styles}
            fields.update(extra)
            try:
                surfaces.create_surface(fields, writer=w, actor="test")
            except HandlerError as e:
                return f"[{e.code}] {e.message}"
            return ""

        # -- a compliant surface saves ------------------------------------
        print("a compliant surface saves clean")
        msg = save("clean-report", CLEAN_TEMPLATE, CLEAN_STYLES)
        check("no refusal", msg == "", msg)
        stored = surfaces.get_surface("clean-report")
        check("it is on disk", stored is not None)
        check("the template is stored verbatim",
              stored and stored["template"] == CLEAN_TEMPLATE)
        check("check() returns nothing for it",
              surfaces_check.check(CLEAN_TEMPLATE, CLEAN_STYLES) == [],
              str(surfaces_check.check(CLEAN_TEMPLATE, CLEAN_STYLES)))

        # -- one case per rejected category -------------------------------
        print(f"\nevery rejected category blocks the save ({len(CASES)} cases)")
        for i, (label, template, styles, wanted) in enumerate(CASES):
            slug = f"case-{i:02d}"
            msg = save(slug, template, styles)
            if not msg:
                check(label, False, "the save was allowed")
                continue
            check(label, wanted.lower() in msg.lower(), f"message was: {msg}")
            check(f"    ↳ nothing written for {label}",
                  surfaces.get_surface(slug) is None)

        # -- an update is gated by the same check -------------------------
        print("\nan update is checked against the envelope it will become")
        try:
            surfaces.update_surface("clean-report", {"styles": ".a { color: #fff; }"},
                                    writer=w, actor="test")
            check("a bad patch is refused", False, "the update was allowed")
        except HandlerError as e:
            check("a bad patch is refused", "#fff" in e.message, e.message)
        check("the stored styles are untouched",
              surfaces.get_surface("clean-report")["styles"] == CLEAN_STYLES)

        print("a patch touching only the CSS is checked against the stored template")
        try:
            surfaces.update_surface(
                "clean-report", {"template": '<p onmouseover="x()">y</p>'},
                writer=w, actor="test")
            check("a bad template patch is refused", False, "the update was allowed")
        except HandlerError as e:
            check("a bad template patch is refused", "onmouseover" in e.message, e.message)

        try:
            good = surfaces.update_surface(
                "clean-report",
                {"styles": CLEAN_STYLES + "\n.hi { color: var(--accent); }"},
                writer=w, actor="test")
            check("a compliant patch still saves", "var(--accent)" in good["styles"])
        except HandlerError as e:
            check("a compliant patch still saves", False, e.message)

        # -- the drift guard ----------------------------------------------
        print("\ndrift guard: the enforced lists are the ones in the source files")
        want_colors = config_color_vars()
        want_roles = config_type_role_vars()
        want_dur, want_ease = css_motion_vars()
        check("tailwind.config.ts still has colours to read", len(want_colors) > 5,
              str(want_colors))
        check("tailwind.config.ts still has the six type roles", len(want_roles) == 6,
              str(want_roles))

        check("the checker's colour tokens are tailwind.config.ts's",
              design_tokens.color_vars() == want_colors,
              f"checker={sorted(design_tokens.color_vars())} config={sorted(want_colors)}")
        check("the checker's type roles are tailwind.config.ts's",
              design_tokens.type_role_vars() == want_roles,
              f"checker={sorted(design_tokens.type_role_vars())} config={sorted(want_roles)}")
        check("the checker's durations are index.css's",
              design_tokens.duration_vars() == want_dur,
              f"checker={sorted(design_tokens.duration_vars())} css={sorted(want_dur)}")
        check("the checker's easings are index.css's",
              design_tokens.easing_vars() == want_ease,
              f"checker={sorted(design_tokens.easing_vars())} css={sorted(want_ease)}")

        print("drift guard: and each of those lists actually decides a refusal")
        rejected_colors = [v for v in sorted(want_colors)
                           if surfaces_check.check("", f".a {{ color: var({v}); }}")]
        check("every colour token in the config is accepted",
              rejected_colors == [], f"refused: {rejected_colors}")
        check("a colour variable that is not in the config is refused",
              [r.rule for r in surfaces_check.check("", ".a { color: var(--bg-invented); }")]
              == ["colour"])

        rejected_roles = [v for v in sorted(want_roles)
                          if surfaces_check.check("", f".a {{ font-size: var({v}); }}")]
        check("every type role in the config is accepted as a font-size",
              rejected_roles == [], f"refused: {rejected_roles}")
        check("a size variable that is not a role is refused",
              [r.rule for r in surfaces_check.check("", ".a { font-size: var(--fs-tiny); }")]
              == ["font-size"])
        check("a raw font size is refused whatever the unit",
              all(surfaces_check.check("", f".a {{ font-size: 13{unit}; }}")
                  for unit in ("px", "pt", "rem", "em", "%", "vh")))

        rejected_motion = [v for v in sorted(want_dur | want_ease)
                           if surfaces_check.check("", f".a {{ --pause: var({v}); }}")]
        check("every motion token in index.css is accepted",
              rejected_motion == [], f"refused: {rejected_motion}")
        check("a motion variable index.css does not define is refused",
              [r.rule for r in
               surfaces_check.check("", ".a { --pause: var(--ease-invented); }")]
              == ["motion"])
        check("a raw duration is refused wherever it is written",
              all(surfaces_check.check("", f".a {{ --pause: {t}; }}")
                  for t in ("200ms", "0.3s", "1s")))

        node = shutil.which("node")
        if node:
            gen = os.path.join(REPO, "vori-web", "scripts", "design-tokens.mjs")
            done = subprocess.run([node, gen, "--check"], capture_output=True, text=True)
            check("the generated token file is current (node --check)",
                  done.returncode == 0, (done.stderr or done.stdout).strip())
        else:
            print("  ..    node not on PATH — skipping the generator's own --check")

        # -- the non-blocking tier ----------------------------------------
        print("\nproblems() is advisory: none of it blocks a save")
        msg = save("thin-surface", "<p>{{ undeclared_thing }}</p>", "",
                   use_when="", inputs={"title": {"type": "string", "required": True}},
                   sample={"title": 7})
        check("a surface with problems still saves", msg == "", msg)
        found = surfaces_check.problems(surfaces.get_surface("thin-surface"))
        joined = " | ".join(found)
        check("it names the undeclared placeholder", "undeclared_thing" in joined, joined)
        check("it names the missing use-when", "use-when" in joined, joined)
        check("it names the sample that does not satisfy inputs",
              "sample" in joined and "title" in joined, joined)
        check("a clean surface has no problems",
              surfaces_check.problems(surfaces.get_surface("clean-report")) == [],
              str(surfaces_check.problems(surfaces.get_surface("clean-report"))))

        print("problems() also flags a template that renders to nothing")
        save("empty-surface", "   ", "", inputs={}, sample={})
        check("an empty template is a problem, not a refusal",
              any("nothing" in p for p in
                  surfaces_check.problems(surfaces.get_surface("empty-surface"))),
              str(surfaces_check.problems(surfaces.get_surface("empty-surface"))))

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
