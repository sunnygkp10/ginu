"""The surface push path (implementation task 22 `surfacesandbox`,
Extensions design §3.6.4 and §3.6.8).

Pushing a surface is not a `surface` verb. It goes through the door every
rich push already uses:

    taskctl show-component '{"type":"surface","surface":"ticket-report","data":{…}}'

`surface` is in `components.VOCABULARY`, and the `show-component` handler
hands that object here. What comes back is an ordinary component object —
`{"type":"surface","surface":…,"title":…,"text":…,"doc":…}` — so everything
downstream (the screen, the transcript stub, the browser publish) keeps
working with no change at all.

## The two halves of the document, and why the split is here

`doc` is the **untrusted** half: the surface's own `<style>` followed by its
filled markup. The trusted half — the CSP meta tag, `<base target="_blank">`
and the preamble carrying the active theme's resolved colour tokens, the six
type roles, the motion tokens and the app's font stack — is assembled in the
browser by `vori-web/src/extensions/surfaces/SurfaceFrame.tsx`, because those
values only exist there: a CSS custom property does not cross a document
boundary, and the theme that is on is a fact about the window, not about this
process. Splitting it any other way would mean re-pushing every surface on a
theme change.

## Where each failure lands (design §3.6.8's table, implemented here)

| failure | what happens |
|---|---|
| unknown (or disabled) slug | refused, naming the surfaces that exist |
| data fails the declared schema | refused, naming the input and what was wrong |
| the fill raises | rewritten to `{"type":"markdown"}` carrying the plain form, warning riding back |
| the fill yields an empty document | same |

The first two raise `HandlerError` and are refused at the verb socket before
anything renders. The last two never refuse: **every push carries the plain
form**, so a broken surface loses its layout and never its content.

Two failures are deliberately NOT here — an iframe that never loads and a
host component that throws are caught in the browser, on the `onload`
deadline and by the existing `RenderErrorBoundary` → `TextFallback` path
respectively. Both end where these do: the plain text of the same data.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any

from ..state.registry import HandlerError
from . import last_used
from . import surfaces
from . import surfaces_fill

#: The component `type` this module resolves.
KIND = "surface"

#: A repeated block (two or more siblings of the same tag — what a `{% for %}`
#: emits) with more than this many children of its own is a row that will not
#: fit a phone (design §3.6.8, the same rule the save-time check applies to
#: the sample). Its sibling constant is `components.MOBILE_TABLE_MAX_COLUMNS`;
#: change one only with the other and with.
MOBILE_REPEAT_MAX_CHILDREN = 3

#: Elements that never have children, so they are counted rather than entered.
_VOID = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})

#: A stylesheet cannot legitimately contain the sequence that ends its own
#: element. If one does, the file was hand-edited past the save-time check
#: and the "document" it would produce is markup of somebody else's choosing.
_STYLE_BREAKOUT = re.compile(r"</\s*style", re.IGNORECASE)


# ── the plain form ───────────────────────────────────────────────────────

def _scalar(value: Any) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    if value is None:
        return ""
    return str(value)


def _one_line(value: Any) -> str:
    """A row of a list, or a map, as one readable line. Nested structure is
    flattened rather than dropped — the plain form is the guarantee that no
    push loses content, so a nested list becomes `a / b`, never nothing."""
    if isinstance(value, Mapping):
        return ", ".join(f"{k}: {_one_line(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return " / ".join(_one_line(v) for v in value)
    return _scalar(value)


def plain_form(context: Mapping[str, Any]) -> str:
    """The pushed data as flowing text — SU-10's guarantee that choosing a
    surface can never lose content.

    Built from the **bound context** rather than the raw push, so it says
    exactly what the template was given: declaration order, missing
    optionals empty, undeclared extras dropped.
    """
    lines: list[str] = []
    for name, value in context.items():
        label = name.replace("_", " ")
        if isinstance(value, (list, tuple)):
            lines.append(f"{label}:")
            lines.extend(f"  - {_one_line(v)}" for v in value)
            if not value:
                lines.append("  (none)")
        elif isinstance(value, Mapping):
            lines.append(f"{label}:")
            lines.extend(f"  {k}: {_scalar(v)}" for k, v in value.items())
        else:
            text = _scalar(value)
            lines.append(f"{label}: {text}" if text else f"{label}: —")
    return "\n".join(lines)


# ── the document's untrusted half ────────────────────────────────────────

def document(surface_def: Mapping[str, Any], filled: str) -> str:
    """`<style>` + filled markup: what the iframe host drops into the body
    of its own document, after its trusted preamble.

    Raises if the stylesheet contains `</style`, which is the one way a
    stored surface could break out of its own style element and write
    markup the fill engine never scrubbed.
    """
    styles = str(surface_def.get("styles") or "").strip()
    if styles and _STYLE_BREAKOUT.search(styles):
        raise HandlerError("invalid",
                           "styles: the stylesheet closes its own <style> "
                           "element, which no stylesheet legitimately does")
    if not styles:
        return filled
    return f"<style>\n{styles}\n</style>\n{filled}"


# ── push-time mobile fit (design §3.6.8, authoritative half) ─────────────

class _Fit(HTMLParser):
    """Counts what the phone rule cares about: the widest row of any table,
    and the widest child list of any repeated block.

    Tolerant of malformed markup on purpose — this is a fit check, not a
    validator, and an unclosed tag must cost a measurement, never a push.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # (tag, [child tags], [child element counts]) per open element
        self._stack: list[tuple[str, list[str], list[int]]] = []
        self.max_table_columns = 0
        self._row_cells = 0
        self._in_row = False
        #: tag → the largest child count seen on a repeated instance of it
        self.repeated: dict[str, int] = {}

    # -- element bookkeeping ------------------------------------------------

    def _child(self, tag: str, children: int) -> None:
        if self._stack:
            self._stack[-1][1].append(tag)
            self._stack[-1][2].append(children)

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _VOID:
            self._child(tag, 0)
            return
        if tag == "tr":
            self._in_row, self._row_cells = True, 0
        elif tag in ("td", "th") and self._in_row:
            self._row_cells += 1
            self.max_table_columns = max(self.max_table_columns, self._row_cells)
        self._stack.append((tag, [], []))

    def handle_startendtag(self, tag: str, attrs) -> None:
        self._child(tag.lower(), 0)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "tr":
            self._in_row = False
        for depth in range(len(self._stack) - 1, -1, -1):
            if self._stack[depth][0] != tag:
                continue
            # everything opened inside and never closed closes with it
            while len(self._stack) > depth:
                name, child_tags, child_counts = self._stack.pop()
                self._note_repeats(child_tags, child_counts)
                self._child(name, len(child_tags))
            return
        # a stray close tag: nothing to do, and nothing to break

    def close(self) -> None:
        super().close()
        while self._stack:
            name, child_tags, child_counts = self._stack.pop()
            self._note_repeats(child_tags, child_counts)
            self._child(name, len(child_tags))

    def _note_repeats(self, child_tags: list[str], child_counts: list[int]) -> None:
        """A tag appearing twice or more among one element's children IS the
        repeated block — that is what a `{% for %}` emits and what a hand-
        written list is. One instance of a tag is not a repeat."""
        for tag in set(child_tags):
            if child_tags.count(tag) < 2:
                continue
            widest = max(count for t, count in zip(child_tags, child_counts)
                         if t == tag)
            if widest > self.repeated.get(tag, 0):
                self.repeated[tag] = widest


def mobile_problems(doc: str) -> list[str]:
    """Why this filled document will not fit a phone, in plain sentences.

    Push-time this is authoritative — a surface whose column count comes
    from its data cannot be judged before the data arrives (design §3.6.8).
    The same function serves the save-time (advisory) check against the
    sample, which is task 23/24's call to make, not this module's.
    """
    from ..components import MOBILE_TABLE_MAX_COLUMNS

    parser = _Fit()
    try:
        parser.feed(doc or "")
        parser.close()
    except Exception:
        return []            # a fit check may never cost a render

    found: list[str] = []
    if parser.max_table_columns > MOBILE_TABLE_MAX_COLUMNS:
        found.append(
            f"a {parser.max_table_columns}-column table doesn't fit the phone "
            f"screen — {MOBILE_TABLE_MAX_COLUMNS} columns at most, or say it")
    for tag, widest in sorted(parser.repeated.items()):
        if widest > MOBILE_REPEAT_MAX_CHILDREN:
            found.append(
                f"a repeated <{tag}> with {widest} things in each one doesn't "
                f"fit the phone screen — {MOBILE_REPEAT_MAX_CHILDREN} at most, "
                "or say it")
            break            # one sentence is the refusal; a list is a report
    return found


def mobile_refusal(obj: Mapping[str, Any]) -> str | None:
    """`components.mobile_refusal`'s surface branch: the filled document,
    measured. None means it may render."""
    found = mobile_problems(str(obj.get("doc") or ""))
    return found[0] if found else None


# ── the push path ────────────────────────────────────────────────────────

def _known() -> str:
    slugs = [str(r.get("slug")) for r in surfaces.list_surfaces()
             if r.get("enabled", True)]
    return ", ".join(slugs) if slugs else "none are defined yet"


def resolve(obj: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """`{"type":"surface","surface":slug,"data":{…}}` → the component object
    the browser renders, plus a warning to ride back to the sender.

    Raises `HandlerError("invalid", …)` for the two refusals: an unknown or
    disabled slug, and data that fails the declared schema. A fill that
    raises or renders to nothing comes back as a `markdown` component
    carrying the plain form — degraded, never refused.
    """
    slug = str(obj.get("surface") or obj.get("slug") or "").strip()
    if not slug:
        raise HandlerError("invalid",
                           f"surface: name the surface to render — {_known()}")

    row = surfaces.get_surface(slug)
    if row is None:
        raise HandlerError("invalid",
                           f"unknown surface {slug!r} — the surfaces are: "
                           f"{_known()}")
    if not row.get("enabled", True):
        raise HandlerError("invalid",
                           f"surface {slug!r} is disabled — enable it first, "
                           f"or push one of: {_known()}")

    data = obj.get("data")
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise HandlerError("invalid",
                           f"data: surface {slug!r} takes a map of field name "
                           f"to value")

    # The schema refusal, raised here rather than inside the fill, so that a
    # missing required input is REFUSED at the push site (naming the field)
    # while everything the fill can go wrong with DEGRADES. `fill` binds
    # again; binding is pure, and paying for it twice buys that distinction.
    result = _render(row, data, surface=slug,
                     text=str(obj.get("text") or "").strip(),
                     title=str(obj.get("title") or ""), verb="Pushed")
    # A real push of a saved surface — this is the moment of use (B4/
    # decision 9), unlike `render_draft`'s designer preview below, which
    # never touches: a preview is looking, not using.
    last_used.touch(KIND, slug)
    return result


def _degraded(title: str, text: str) -> dict[str, Any]:
    """The fallback push: the same words, the built-in renderer."""
    return {"type": "markdown", "title": title, "text": text}


def _render(row: Mapping[str, Any], data: Mapping[str, Any], *, surface: str,
           text: str = "", title: str = "",
           verb: str = "Shown") -> tuple[dict[str, Any], str | None]:
    """Bind, fill and assemble one document — the core every render of a
    surface takes, whether `row` is on disk (`resolve()`, a real push) or a
    definition that has never been written (`render_draft()`, task 24's
    designer preview, which re-renders after every conversational edit
    before there is anything to save). `verb` is the one word that differs
    between the two callers' degrade messages ("pushed" vs "shown")."""
    where = f"surface {surface!r}" if surface else "this draft"
    context = surfaces_fill.bind(row.get("inputs") or {}, data, where=where)

    text = text or plain_form(context)
    title = title or str(row.get("name") or surface or "draft")
    named = f"surface {surface!r}" if surface else "this draft"

    try:
        filled = surfaces_fill.fill(row, data)
        # Emptiness is judged on the FILL, not on the assembled document: a
        # surface with a stylesheet and nothing to draw would otherwise push
        # a document that is technically non-empty and visibly blank.
        if not filled.strip():
            return _degraded(title, text), (
                f"{named} rendered to an empty document with this data. "
                f"{verb} as markdown instead, carrying the same content.")
        doc = document(row, filled)
    except HandlerError as e:
        return _degraded(title, text), (
            f"{named} did not render — {e.message}. {verb} as markdown "
            f"instead, carrying the same content.")
    except Exception as e:                      # noqa: BLE001 — never a crash
        return _degraded(title, text), (
            f"{named} did not render — {type(e).__name__}: {e}. {verb} as "
            f"markdown instead, carrying the same content.")

    return {"type": KIND, "surface": surface, "title": title, "text": text,
            "doc": doc}, None


def render_draft(row: Mapping[str, Any], data: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The same bind → fill → document → degrade path `resolve()` takes for
    a saved surface, over a definition that is not on disk (task 24's
    designer: the live preview beside the conversation re-renders the
    in-progress draft after every message, through this exact pipeline,
    before there is anything to save)."""
    return _render(row, data, surface=str(row.get("slug") or ""), verb="Shown")
