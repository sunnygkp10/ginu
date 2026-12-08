"""The page validator (htmlpad design §7.1, tasks 1.2 and 1.3).

`validate(fragment)` → `(refusals, manifest)`. Deterministic, no judgement,
and every rule blocks the save: a refused page is never stored, so it can
never be shown. The builder gets the whole list and fixes it.

The validator is also the only thing that writes a page's **manifest**
(design §10.2) and its **plain form** — the page's text as markdown, one
heading per section — which is what the conversation stub holds, what
`page get` returns and what the frame falls back to. Both come from the
same parse the rules run over, so they cannot disagree with the HTML.

Structure rules (task 1.2):

| rule | refuses |
|---|---|
| `size` | more than 256 KB, or more than 4000 elements |
| `root` | not exactly one `<article data-page data-title>` holding everything |
| `anchor` | an anchor with no id, a malformed or duplicate id, no `data-label`; a page with no anchors |
| `steps` | `data-step` values that skip, go backwards, do not start at 1, or sit on a non-anchor |

Safety and style rules (task 1.3) — the shared surface scanner
(`extensions/surfaces_check.scan`) under a page policy, plus what is
page-only:

| rule | refuses |
|---|---|
| `script` | `<script>`, any `on*` attribute, a `javascript:`/`vbscript:` URL (shared) |
| `forbidden-element` | `iframe object embed applet form link meta base a` |
| `external-url` | anything that fetches: `src`, `srcset`, `url()`, `@import`, outward `@font-face` (shared) |
| `data-url` | a `data:` URL that is not a raster image (shared) |
| `colour` | a colour that is not a `--doc-*` document token (shared scanner, page palette) |
| `font-size` | a type size that is not one of the six roles (shared) |
| `font-family` | a face that is not a `--font-*` document token |
| `motion` | a transition/animation of anything but `opacity`, `transform`, `stroke-dashoffset`; a time or easing that is not a motion token; a token longer than 2 s |
| `phone-fit` | (not for `data-page="recording"`) a table over 2 columns; a fixed width over 358 px; `white-space: nowrap`/`pre` outside `kit-code` |

Recording rules (task 3B.7, design 14.2) — only for `data-page="recording"`,
which takes its narration as a second argument to `validate`; `phone-fit`
does not run for it, `stage` takes its place:

| rule | refuses |
|---|---|
| `stage` | a length that is not `cqw`, `%`, unitless 0 or a `--stage-*` token; a scene whose narration section is empty |
| `narration` | a scene with no section, a section with no scene, no narration at all, a malformed section or marker id (with its line number), narration over 9,500 characters |
| `marker` | an `<at>` naming an anchor the page does not have |
| `marker-scope` | an `<at>` naming an anchor outside the scene it is written in |
| `duration` | after render, `duration_refusals`: over 10 minutes or 24 MB of audio |

The shared `colour` and `font-family` rules already are design 14.2's
`doc-tokens` (document colours, three faces), so no second rule of that
name exists: two rules for one fault would only double the refusals.
Colour and face are narrower than a surface's on purpose: pages style ONLY
from the document tokens (`--doc-*`, `--font-*` in `vori-web/src/index.css`) so
pages and scratchpad documents read as one system.

Not built: `phone-fit`'s "repeated block over 3 children" clause (design
§7.1, `surfaces_host.mobile_problems`). Applied to a page it refuses
ordinary prose — a `<p>` holding four `<code>` spans — and the design's own
section shape (a heading plus three cards), because it was written for
surface rows laid out side by side, and a page's kit is a single column.
Left out rather than guessed at.

Anchors: every direct `<section>` child of the article, and any element
with `data-anchor`. Steps: the top-level sections 1..N, unless the page
sets `data-step` on anchors, in which case those define the sequence
(design §6.3).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from ..extensions import design_tokens
from ..extensions import surfaces_check as sc
from ..extensions.surfaces_check import Refusal

MAX_BYTES = 256 * 1024
MAX_ELEMENTS = 4000
MAX_LABEL = 60
MAX_TITLE = 120
KINDS = ("code-review", "explainer", "plain", "recording")
ANCHOR_ID = re.compile(r"^[a-z][a-z0-9-]{0,39}$")

WHERE = "page"

_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input",
                   "link", "meta", "source", "track", "wbr", "param"})
#: Elements whose end starts a new line in the plain form.
_BLOCK = frozenset({"p", "div", "li", "pre", "blockquote", "figure", "figcaption",
                    "table", "tr", "ul", "ol", "dl", "dt", "dd", "section",
                    "article", "h1", "h2", "h3", "h4", "h5", "h6", "header",
                    "footer", "aside", "details", "summary", "hr", "br"})
#: Text inside these never reaches the plain form.
_SILENT = frozenset({"style", "script", "template", "title"})


# ── the tree ─────────────────────────────────────────────────────────────

@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    parent: "Node | None" = None
    children: list = field(default_factory=list)   # Node | str

    def get(self, name: str) -> str | None:
        return self.attrs.get(name)

    def elements(self):
        """Every descendant element, document order."""
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.elements()


class _TreeBuilder(HTMLParser):
    """A light DOM. Lenient like the browser — an unmatched end tag is
    dropped, an end tag closes everything opened inside it — and it never
    raises, so a broken fragment still gets every refusal it earns."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.top = Node("#root", {})
        self.stack = [self.top]
        self.count = 0

    def _open(self, tag: str, attrs, closed: bool) -> None:
        self.count += 1
        amap: dict[str, str] = {}
        for k, v in attrs:
            k = (k or "").lower()
            if k and k not in amap:
                amap[k] = v if v is not None else ""
        node = Node(tag, amap, self.stack[-1])
        self.stack[-1].children.append(node)
        if not closed and tag not in _VOID:
            self.stack.append(node)

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs, True)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse_tree(fragment: str) -> tuple[Node, int]:
    b = _TreeBuilder()
    try:
        b.feed(fragment)
        b.close()
    except Exception:                       # noqa: BLE001 — never raise on markup
        pass
    return b.top, b.count


# ── text ─────────────────────────────────────────────────────────────────

def _squeeze(s: str) -> str:
    return " ".join(s.split())


def node_text(node: Node, *, skip_first_heading: bool = False) -> str:
    """The readable text of an element as light markdown: block elements
    on their own lines, list items bulleted, `pre`/`kit-code` fenced."""
    lines: list[str] = []
    buf: list[str] = []
    skipped = [not skip_first_heading]

    def flush() -> None:
        t = _squeeze("".join(buf))
        if t:
            lines.append(t)
        buf.clear()

    def walk(n: Node) -> None:
        for c in n.children:
            if isinstance(c, str):
                buf.append(c)
                continue
            if c.tag in _SILENT:
                continue
            if re.fullmatch(r"h[1-6]", c.tag):
                if not skipped[0]:
                    skipped[0] = True
                    continue
                flush()
                t = _squeeze("".join(_raw_text(c)))
                if t:
                    lines.append(f"### {t}")
                continue
            classes = (c.get("class") or "").split()
            if c.tag == "pre" or "kit-code" in classes:
                flush()
                raw = "".join(_raw_text(c)).strip("\n")
                if raw.strip():
                    lines.append("```\n" + raw + "\n```")
                continue
            if c.tag in _BLOCK:
                flush()
            if c.tag == "li":
                buf.append("- ")
            walk(c)
            if c.tag in _BLOCK:
                flush()
            elif c.tag in ("td", "th"):
                buf.append(" | ")

    walk(node)
    flush()
    # markdown: a blank line between blocks, list items kept together
    out = ""
    for i, line in enumerate(lines):
        if i:
            tight = line.startswith("- ") and lines[i - 1].startswith("- ")
            out += "\n" if tight else "\n\n"
        out += line
    return out


def _raw_text(n: Node) -> list[str]:
    out: list[str] = []
    for c in n.children:
        if isinstance(c, str):
            out.append(c)
        elif c.tag == "br":
            out.append("\n")
        elif c.tag not in _SILENT:
            out.extend(_raw_text(c))
    return out


# ── the parsed page ──────────────────────────────────────────────────────

@dataclass
class Anchor:
    id: str
    label: str
    step: int
    node: Node
    section: bool


@dataclass
class Page:
    tree: Node
    count: int
    article: Node | None = None
    anchors: list[Anchor] = field(default_factory=list)
    steps: int = 0

    def anchor(self, anchor_id: str) -> Anchor | None:
        return next((a for a in self.anchors if a.id == anchor_id), None)


def _top_level(tree: Node) -> tuple[list[Node], bool]:
    """(top-level elements, whether non-whitespace text sits outside them)."""
    els = [c for c in tree.children if isinstance(c, Node)]
    stray = any(isinstance(c, str) and c.strip() for c in tree.children)
    return els, stray


def _check_root(page: Page, out: list[Refusal]) -> None:
    els, stray = _top_level(page.tree)
    articles = [e for e in els if e.tag == "article"]
    others = [e for e in els if e.tag != "article"]
    if len(articles) != 1:
        out.append(Refusal("root", WHERE,
                           f"a page is exactly one <article data-page data-title> — "
                           f"found {len(articles)} top-level <article>",
                           "<article>"))
        return
    art = articles[0]
    if others or stray:
        what = f"<{others[0].tag}>" if others else "text"
        out.append(Refusal("root", WHERE,
                           f"{what} outside the <article> — everything a page "
                           f"holds goes inside its one root", what))
    kind = art.get("data-page")
    if kind is None or kind not in KINDS:
        out.append(Refusal("root", WHERE,
                           f"the <article> needs data-page, one of "
                           f"{', '.join(KINDS)} — got {str(kind)[:30]!r}",
                           "data-page"))
    title = _squeeze(art.get("data-title") or "")
    if not title or len(title) > MAX_TITLE:
        out.append(Refusal("root", WHERE,
                           f"the <article> needs a data-title of 1–{MAX_TITLE} "
                           f"characters — the name the page is shown under",
                           "data-title"))
    page.article = art


def _is_anchor(node: Node, article: Node) -> bool:
    return (node.parent is article and node.tag == "section") or "data-anchor" in node.attrs


def _collect_anchors(page: Page, out: list[Refusal]) -> list[tuple[Node, bool]]:
    art = page.article
    found: list[tuple[Node, bool]] = []
    seen: set[str] = set()
    if art is None:
        return found
    for el in art.elements():
        if not _is_anchor(el, art):
            continue
        section = el.parent is art and el.tag == "section"
        found.append((el, section))
        aid = el.get("id")
        where = f"<{el.tag}{' id=' + repr(aid) if aid else ''}>"
        if not aid:
            out.append(Refusal("anchor", WHERE,
                               f"an anchor {where} with no id — every top-level "
                               f"<section> and every data-anchor needs one", where))
        elif not ANCHOR_ID.match(aid):
            out.append(Refusal("anchor", WHERE,
                               f"anchor id {aid[:44]!r} is malformed — lowercase "
                               f"letters, digits and hyphens, starting with a "
                               f"letter, 40 characters at most", aid[:60]))
        elif aid in seen:
            out.append(Refusal("anchor", WHERE,
                               f"anchor id {aid!r} is used twice — ids are unique "
                               f"in a page", aid))
        else:
            seen.add(aid)
        label = _squeeze(el.get("data-label") or "")
        if not label:
            out.append(Refusal("anchor", WHERE,
                               f"anchor {where} has no data-label — the name Ginu "
                               f"says out loud", where))
        elif len(label) > MAX_LABEL:
            out.append(Refusal("anchor", WHERE,
                               f"anchor {where}'s data-label is {len(label)} "
                               f"characters — {MAX_LABEL} at most", where))
    if not found:
        out.append(Refusal("anchor", WHERE,
                           "the page has no anchors — each top-level <section> "
                           "is one, and a page needs at least one", "<section>"))
    return found


def _assign_steps(page: Page, found: list[tuple[Node, bool]],
                  out: list[Refusal]) -> dict[int, int]:
    """Node identity → step. Default: top-level sections 1..N, nested
    anchors take their section's step. Explicit (`data-step` anywhere):
    those values, which must run 1..N with no gaps and never go back in
    document order; an unstepped anchor takes its nearest stepped
    ancestor's step, else its first stepped descendant's, else the step
    before it in document order (else 1)."""
    art = page.article
    steps: dict[int, int] = {}
    if art is None:
        return steps
    anchor_ids = {id(n) for n, _ in found}
    explicit: list[tuple[Node, int]] = []
    for el in art.elements():
        if "data-step" not in el.attrs:
            continue
        raw = (el.get("data-step") or "").strip()
        if id(el) not in anchor_ids:
            out.append(Refusal("steps", WHERE,
                               f"data-step on <{el.tag}>, which is not an anchor — "
                               f"give it an id, a data-label and data-anchor",
                               f"data-step={raw[:10]}"))
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,2}", raw):
            out.append(Refusal("steps", WHERE,
                               f"data-step={raw[:10]!r} — a step is a whole number "
                               f"from 1", f"data-step={raw[:10]}"))
            continue
        explicit.append((el, int(raw)))

    if not explicit:
        n = 0
        for el, section in found:
            if section:
                n += 1
                steps[id(el)] = n
        for el, section in found:
            if not section:
                p = el.parent
                while p is not None and id(p) not in steps:
                    p = p.parent
                steps[id(el)] = steps[id(p)] if p is not None else 1
        page.steps = n
        return steps

    values = [v for _, v in explicit]
    if values[0] != 1:
        out.append(Refusal("steps", WHERE,
                           f"steps start at 1 — the first data-step is {values[0]}",
                           f"data-step={values[0]}"))
    for prev, cur in zip(values, values[1:]):
        if cur < prev:
            out.append(Refusal("steps", WHERE,
                               f"data-step goes back from {prev} to {cur} — steps "
                               f"never decrease in document order",
                               f"data-step={cur}"))
            break
        if cur > prev + 1:
            out.append(Refusal("steps", WHERE,
                               f"data-step skips from {prev} to {cur} — steps run "
                               f"1 to N with no gaps", f"data-step={cur}"))
            break
    for el, v in explicit:
        steps[id(el)] = v
    order = [el for el, _ in found]
    last = 1
    for el in order:
        if id(el) in steps:
            last = steps[id(el)]
            continue
        p, inherited = el.parent, None
        while p is not None:
            if id(p) in steps:
                inherited = steps[id(p)]
                break
            p = p.parent
        if inherited is None:
            below = [steps[id(d)] for d in el.elements() if id(d) in steps]
            inherited = min(below) if below else last
        steps[id(el)] = inherited
    page.steps = max(values) if values else 0
    return steps


def _check_size(fragment: str, count: int, out: list[Refusal]) -> None:
    size = len(fragment.encode("utf-8"))
    if size > MAX_BYTES:
        out.append(Refusal("size", WHERE,
                           f"the page is {size // 1024} KB — {MAX_BYTES // 1024} KB "
                           f"at most (aim for under 100 KB; the phone fetches it "
                           f"over the relay)", f"{size} bytes"))
    if count > MAX_ELEMENTS:
        out.append(Refusal("size", WHERE,
                           f"the page has {count} elements — {MAX_ELEMENTS} at most",
                           f"{count} elements"))


def parse(fragment: str, out: list[Refusal] | None = None) -> Page:
    """The structural parse every rule, the manifest and the plain form share."""
    sink: list[Refusal] = [] if out is None else out
    tree, count = parse_tree(fragment or "")
    page = Page(tree, count)
    _check_root(page, sink)
    found = _collect_anchors(page, sink)
    steps = _assign_steps(page, found, sink)
    for el, section in found:
        aid = el.get("id") or ""
        page.anchors.append(Anchor(aid, _squeeze(el.get("data-label") or ""),
                                   steps.get(id(el), 1), el, section))
    return page


# ── plain form and manifest ──────────────────────────────────────────────

def plain_form(page: Page) -> str:
    """The page's text as markdown: the title, then one `##` heading per
    top-level section (its data-label) over that section's text."""
    art = page.article
    if art is None:
        return ""
    parts = [f"# {_squeeze(art.get('data-title') or '')}"]
    for a in page.anchors:
        if not a.section:
            continue
        body = node_text(a.node, skip_first_heading=True)
        parts.append(f"## {a.label}" + (f"\n\n{body}" if body else ""))
    return "\n\n".join(parts) + "\n"


def anchor_text(page: Page, anchor_id: str) -> str | None:
    a = page.anchor(anchor_id)
    if a is None:
        return None
    return node_text(a.node, skip_first_heading=a.section)


def outline(page: Page, excerpt: int = 200) -> list[dict]:
    """What `page show` returns: anchors, labels, steps, and the first
    `excerpt` characters of each section's text."""
    out = []
    for a in page.anchors:
        row = {"id": a.id, "label": a.label, "step": a.step}
        if a.section:
            text = _squeeze(node_text(a.node, skip_first_heading=True))
            row["text"] = text[:excerpt]
        out.append(row)
    return out


def manifest_of(page: Page) -> dict:
    art = page.article
    return {
        "kind": art.get("data-page") if art is not None else None,
        "title": _squeeze(art.get("data-title") or "") if art is not None else "",
        "anchors": [{"id": a.id, "label": a.label, "step": a.step} for a in page.anchors],
        "steps": page.steps,
        "plain": plain_form(page),
    }


# ── safety and style (task 1.3) ──────────────────────────────────────────

#: The page's extra forbidden elements, on top of the shared list (`link`
#: is the scanner's own rule, renamed below): nothing in a page may start
#: a navigation — no author script, and no element that navigates.
PAGE_FORBIDDEN = ("a", "meta", "base")
#: Shared rule names folded into the page's table (design §7.1).
_RENAME = {"event-handler": "script", "script-url": "script",
           "link-element": "forbidden-element"}
MOTION_PROPS = frozenset({"opacity", "transform", "stroke-dashoffset"})
MAX_MOTION_S = 2.0
PHONE_MAX_WIDTH_PX = 358
_WIDTH_PROPS = frozenset({"width", "min-width", "inline-size", "min-inline-size",
                          "flex-basis"})
_RAW_PAGE_FORBIDDEN = re.compile(r"<\s*/?\s*(" + "|".join(PAGE_FORBIDDEN) + r")\b", re.I)
_RULE_BLOCK = re.compile(r"([^{}]*)\{([^{}]*)\}")
_PX = {"px": 1.0, "pt": 96 / 72, "pc": 16.0, "in": 96.0, "cm": 96 / 2.54,
       "mm": 96 / 25.4, "q": 96 / 101.6}
_ABS_LEN = re.compile(r"(?<![-\w.])(\d*\.?\d+)\s*(px|pt|pc|in|cm|mm|q)(?![-\w])", re.I)


def _seconds(text: str) -> float | None:
    m = re.fullmatch(r"\s*(\d*\.?\d+)\s*(ms|s)\s*", text or "", re.I)
    if not m:
        return None
    v = float(m.group(1))
    return v / 1000 if m.group(2).lower() == "ms" else v


def _motion(prop: str, value: str, where: str, out: list[Refusal]) -> None:
    """The page motion rule: a transition or animation may move only
    `opacity`, `transform` or `stroke-dashoffset`, with token times and
    easings, for 2 s at most (design §7.1; times are tokens by the motion
    rule in CLAUDE.md, which pages render under)."""
    bare = sc._strip_quoted(value)
    refs = sc._VAR_FUNC.findall(bare)
    durations = design_tokens.duration_values()
    known = design_tokens.motion_vars()
    outside = sc._VAR_CALL.sub(" ", bare)

    def no(msg: str) -> None:
        out.append(Refusal("motion", WHERE, f"{prop}: {value[:40]} — {msg}", value[:60]))

    unknown = [r for r in refs if (r.startswith("--dur-") or r.startswith("--ease-"))
               and r not in known]
    if unknown:
        return no(f"var({unknown[0]}) is not a motion token in index.css")
    if sc._TIME.search(outside):
        return no("a duration that is not one of the app's motion tokens")
    words = set(sc._value_words(outside))
    if sc._EASING_FUNCS.search(outside) or (words & sc._EASING_WORDS):
        return no("an easing that is not one of the app's motion tokens")
    for r in refs:
        secs = _seconds(durations.get(r, "")) if r.startswith("--dur-") else None
        if secs is not None and secs > MAX_MOTION_S:
            return no(f"var({r}) is {durations[r]} — page motion is "
                      f"{MAX_MOTION_S:g} s at most")
    if prop in ("transition", "transition-property"):
        for item in outside.split(","):
            names = [w for w in sc._value_words(item)
                     if w not in sc._EASING_WORDS and w not in ("none",)]
            if prop == "transition" and not names and not item.strip():
                continue
            name = names[0] if names else "all"
            if name not in MOTION_PROPS:
                return no(f"moves {name} — a page animates only "
                          f"{', '.join(sorted(MOTION_PROPS))}")


def _keyframes(css: str, out: list[Refusal]) -> None:
    """A page's `@keyframes` may only move what a transition may."""
    css = sc._COMMENT.sub(" ", css or "")
    for m in re.finditer(r"@keyframes\s+[-\w]+\s*\{", css, re.I):
        depth, i = 1, m.end()
        while i < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        for prop, _ in sc._declarations(css[m.end():i]):
            if prop not in MOTION_PROPS and prop != "animation-timing-function":
                out.append(Refusal("motion", WHERE,
                                   f"@keyframes moves {prop} — a page animates only "
                                   f"{', '.join(sorted(MOTION_PROPS))}", prop))
                break


def _fonts(decls: list[tuple[str, str]], out: list[Refusal]) -> None:
    faces = design_tokens.font_vars()
    for prop, value in decls:
        if prop not in ("font-family", "font"):
            continue
        bare = sc._strip_quoted(value).strip().lower()
        if bare in ("inherit", "unset", "initial", "revert"):
            continue
        refs = sc._VAR_FUNC.findall(bare)
        rest = sc._VAR_CALL.sub(" ", bare).replace(",", " ").strip()
        if prop == "font-family" and refs and all(r in faces for r in refs) and not rest:
            continue
        out.append(Refusal("font-family", WHERE,
                           f"{prop}: {value[:40]} — a page's faces are the document "
                           f"tokens ({', '.join(sorted(faces))}), as "
                           f"font-family: var(--font-…)", value[:60]))


def _too_wide(value: str) -> bool:
    for m in _ABS_LEN.finditer(sc._VAR_CALL.sub(" ", value or "")):
        if float(m.group(1)) * _PX[m.group(2).lower()] > PHONE_MAX_WIDTH_PX:
            return True
    return False


def _nowrap(value: str) -> bool:
    return (value or "").strip().lower() in ("nowrap", "pre")


def _phone_fit_css(css: str, out: list[Refusal]) -> None:
    css = sc._COMMENT.sub(" ", css or "")
    for selector, body in _RULE_BLOCK.findall(css):
        for prop, value in sc._declaration_list(body):
            if prop in _WIDTH_PROPS and _too_wide(value):
                out.append(Refusal("phone-fit", WHERE,
                                   f"{prop}: {value[:30]} — wider than the phone's "
                                   f"{PHONE_MAX_WIDTH_PX} px column", value[:60]))
            elif prop == "white-space" and _nowrap(value) and "kit-code" not in selector:
                out.append(Refusal("phone-fit", WHERE,
                                   f"white-space: {value} on {selector.strip()[:40]!r} — "
                                   f"text that cannot wrap widens the page on a phone; "
                                   f"only kit-code scrolls sideways", value[:60]))


def _phone_fit_tree(page: Page, out: list[Refusal]) -> None:
    from ..components import MOBILE_TABLE_MAX_COLUMNS
    widest = 0
    for el in page.tree.elements():
        if el.tag == "tr":
            widest = max(widest, sum(1 for c in el.children
                                     if isinstance(c, Node) and c.tag in ("td", "th")))
        w = el.get("width")
        if w is not None and el.tag in ("svg", "img", "table", "div", "pre", "td", "th") \
                and re.fullmatch(r"\s*\d*\.?\d+\s*(px)?\s*", w) \
                and float(re.sub(r"[^\d.]", "", w)) > PHONE_MAX_WIDTH_PX:
            out.append(Refusal("phone-fit", WHERE,
                               f'width="{w.strip()}" on <{el.tag}> — wider than the '
                               f"phone's {PHONE_MAX_WIDTH_PX} px column; size it in % "
                               f"or give an <svg> a viewBox", f"width={w.strip()}"))
        style = el.get("style") or ""
        if style:
            decls = sc._declaration_list(style)
            for prop, value in decls:
                if prop in _WIDTH_PROPS and _too_wide(value):
                    out.append(Refusal("phone-fit", WHERE,
                                       f"{prop}: {value[:30]} on <{el.tag}> — wider than "
                                       f"the phone's {PHONE_MAX_WIDTH_PX} px column",
                                       value[:60]))
                elif prop == "white-space" and _nowrap(value) and not _in_kit_code(el):
                    out.append(Refusal("phone-fit", WHERE,
                                       f"white-space: {value} on <{el.tag}> — only "
                                       f"kit-code scrolls sideways", value[:60]))
    if widest > MOBILE_TABLE_MAX_COLUMNS:
        out.append(Refusal("phone-fit", WHERE,
                           f"a {widest}-column table doesn't fit the phone screen — "
                           f"{MOBILE_TABLE_MAX_COLUMNS} columns at most",
                           f"{widest} columns"))


def _in_kit_code(el: Node | None) -> bool:
    while el is not None:
        if "kit-code" in (el.get("class") or "").split():
            return True
        el = el.parent
    return False


def _style_texts(page: Page) -> tuple[list[str], list[str]]:
    blocks, inline = [], []
    for el in page.tree.elements():
        if el.tag == "style":
            blocks.append("".join(c for c in el.children if isinstance(c, str)))
        if el.get("style"):
            inline.append(el.get("style") or "")
    return blocks, inline


def _page_wording(r: Refusal) -> Refusal:
    msg = (r.message.replace("A surface", "A page").replace("a surface's", "a page's")
           .replace("a surface", "a page").replace("surface", "page"))
    return Refusal(_RENAME.get(r.rule, r.rule), WHERE, msg, r.snippet)


def _check_safety(fragment: str, page: Page, out: list[Refusal]) -> None:
    policy = sc.Policy(colour_vars=design_tokens.doc_color_vars(),
                       motion=_motion, allow_keyframes=True)
    out.extend(_page_wording(r) for r in sc.scan(fragment, "", policy))
    # the page's own forbidden elements, by tree and by a raw look (the same
    # two-detector posture as the shared scanner)
    hit = False
    for el in page.tree.elements():
        if el.tag in PAGE_FORBIDDEN:
            hit = True
            out.append(Refusal("forbidden-element", WHERE,
                               f"a <{el.tag}> element — nothing in a page may "
                               f"navigate; name what you would link to in the text",
                               f"<{el.tag}>"))
    if not hit:
        m = _RAW_PAGE_FORBIDDEN.search(fragment)
        if m:
            out.append(Refusal("forbidden-element", WHERE,
                               f"a <{m.group(1).lower()}> element — nothing in a page "
                               f"may navigate", m.group(0)))
    blocks, inline = _style_texts(page)
    for css in blocks:
        _keyframes(css, out)
        _fonts(sc._declarations(sc._COMMENT.sub(" ", css)), out)
        if not _is_recording(page):
            _phone_fit_css(css, out)
    for css in inline:
        _fonts(sc._declaration_list(css), out)
    if not _is_recording(page):
        _phone_fit_tree(page, out)


# ── recordings (task 3B.7, design 14.2) ──────────────────────────────────

MAX_NARRATION_CHARS = 9500        # about ten minutes at the configured speed
MAX_RECORDING_S = 600.0
MAX_AUDIO_BYTES = 24 * 1024 * 1024
_STAGE_BAD_UNIT = re.compile(
    r"(?<![-\w.])(\d*\.?\d+)\s*(px|pt|pc|in|cm|mm|q|em|rem|ex|ch|vw|vh|vmin|vmax|"
    r"svw|svh|lvw|lvh|dvw|dvh|vi|vb)(?![-\w])", re.I)


def _is_recording(page: Page) -> bool:
    return page.article is not None and page.article.get("data-page") == "recording"


def _scenes(page: Page) -> list[Node]:
    art = page.article
    return [c for c in art.children if isinstance(c, Node) and c.tag == "section"] \
        if art is not None else []


def _stage_value(prop: str, value: str, where: str, out: list[Refusal]) -> None:
    if prop.startswith("--") or prop in ("font-family", "content"):
        return
    bare = sc._VAR_CALL.sub(" ", value or "")
    m = _STAGE_BAD_UNIT.search(bare)
    if m:
        out.append(Refusal("stage", WHERE,
                           f"{prop}: {value[:30]} — a recording scales with its stage, "
                           f"so lengths are in cqw (or a --stage-* token), never "
                           f"{m.group(2).lower()}", value[:60]))


def _check_stage(page: Page, out: list[Refusal]) -> None:
    blocks, inline = _style_texts(page)
    for css in blocks:
        css = sc._COMMENT.sub(" ", css or "")
        for _selector, body in _RULE_BLOCK.findall(css):
            for prop, value in sc._declaration_list(body):
                _stage_value(prop, value, WHERE, out)
    for css in inline:
        for prop, value in sc._declaration_list(css):
            _stage_value(prop, value, WHERE, out)


def _check_recording(page: Page, narration_md: str | None, out: list[Refusal]) -> None:
    from . import narration as nar
    _check_stage(page, out)
    if narration_md is None or not str(narration_md).strip():
        out.append(Refusal("narration", WHERE,
                           "a recording needs its narration: `## <scene-id>` then "
                           "prose, one section per scene", "narration"))
        return
    try:
        sections = nar.parse(str(narration_md))
    except nar.NarrationError as e:
        for line, msg in e.problems:
            out.append(Refusal("narration", WHERE, f"narration line {line}: {msg}",
                               f"line {line}"))
        return
    scenes = _scenes(page)
    scene_ids = [sc_.get("id") or "" for sc_ in scenes]
    by_id = {s.id: s for s in sections}
    for sid in scene_ids:
        if sid not in by_id:
            out.append(Refusal("narration", WHERE,
                               f"the scene {sid!r} has no `## {sid}` section in the "
                               f"narration", sid))
    for s in sections:
        if s.id not in scene_ids:
            out.append(Refusal("narration", WHERE,
                               f"narration line {s.line}: the section {s.id!r} has no "
                               f"scene — a scene is a top-level <section> with that id",
                               s.id))
        elif not s.text.strip():
            out.append(Refusal("stage", WHERE,
                               f"the scene {s.id!r} has an empty narration section — "
                               f"every scene needs something to say", s.id))
    total = sum(len(s.text) for s in sections)
    if total > MAX_NARRATION_CHARS:
        out.append(Refusal("duration", WHERE,
                           f"the narration is {total} characters; {MAX_NARRATION_CHARS} "
                           f"is about ten minutes of speech, the most a recording holds",
                           f"{total} characters"))
    # markers: each must name an anchor, inside its own scene
    for scene in scenes:
        sid = scene.get("id") or ""
        sec_ = by_id.get(sid)
        if sec_ is None:
            continue
        inside = {a.id for a in page.anchors if _within(a.node, scene)}
        for _off, mid in sec_.marks:
            if page.anchor(mid) is None:
                out.append(Refusal("marker", WHERE,
                                   f"<at>{mid}</at> in the section {sid!r} names no "
                                   f"anchor on the page", mid))
            elif mid not in inside:
                out.append(Refusal("marker-scope", WHERE,
                                   f"<at>{mid}</at> in the section {sid!r} names an "
                                   f"anchor in another scene — a marker moves the page "
                                   f"only inside its own scene", mid))
    for s in sections:       # a section with no scene still has its markers checked
        if s.id in scene_ids:
            continue
        for _off, mid in s.marks:
            if page.anchor(mid) is None:
                out.append(Refusal("marker", WHERE,
                                   f"<at>{mid}</at> in the section {s.id!r} names no "
                                   f"anchor on the page", mid))


def _within(node: Node, scene: Node) -> bool:
    while node is not None:
        if node is scene:
            return True
        node = node.parent
    return False


def duration_refusals(duration_s: float, audio_bytes: int) -> list[Refusal]:
    """The `duration` rule on the real figures, after render: over ten
    minutes or over 24 MB of audio."""
    out: list[Refusal] = []
    if duration_s > MAX_RECORDING_S:
        out.append(Refusal("duration", WHERE,
                           f"the recording runs {duration_s / 60:.1f} minutes; "
                           f"{MAX_RECORDING_S / 60:.0f} is the most", f"{duration_s:.0f} s"))
    if audio_bytes > MAX_AUDIO_BYTES:
        out.append(Refusal("duration", WHERE,
                           f"the audio is {audio_bytes / 1048576:.1f} MB; "
                           f"{MAX_AUDIO_BYTES // 1048576} MB is the most", f"{audio_bytes} bytes"))
    return out


# ── the public gate ──────────────────────────────────────────────────────

def _dedupe(refusals: list[Refusal]) -> list[Refusal]:
    seen: set[tuple[str, str]] = set()
    out = []
    for r in refusals:
        key = (r.rule, r.message)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def validate(fragment: str, narration: str | None = None
             ) -> tuple[list[Refusal], dict | None]:
    """Every reason this fragment may not be saved, and — only when there
    are none — its manifest. `narration` is the recording's narration
    markdown; it is read only for `data-page="recording"`, and a recording
    without it is refused."""
    out: list[Refusal] = []
    text = fragment if isinstance(fragment, str) else ""
    page = parse(text, out)
    _check_size(text, page.count, out)
    _check_safety(text, page, out)
    if _is_recording(page):
        _check_recording(page, narration, out)
    out = _dedupe(out)
    return out, (manifest_of(page) if not out else None)


def check(fragment: str, narration: str | None = None) -> list[Refusal]:
    return validate(fragment, narration)[0]


def as_json(refusals: list[Refusal]) -> list[dict]:
    return [{"rule": r.rule, "message": r.message, "snippet": r.snippet} for r in refusals]
