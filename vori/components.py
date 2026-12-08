"""The component registry: a closed vocabulary the model composes from.

UI-layer spec §3. The model never writes formatting — it names a component
type and fills its fields, and rendering is a deterministic map from that
object to a Rich renderable. Determinism comes from the vocabulary being
closed; flexibility from the model choosing when to use what. This module
knows nothing about vori, workers, layout, or the screen: schema in,
renderable out, testable with no model anywhere near it.

The vocabulary was validated against 156 recorded sessions before being
frozen (§3.4): questions-with-options dominate real output (314 hits, so
`choice`/`permission` are first-class), code fences (82) and tables (47)
earn their slots — and two shapes the spec's draft list missed recur enough
to join: `list` (44 numbered/bulleted runs) and `diff` (22 hits, and the
bridge already carries ready-made structuredPatch data). `diagram` shows no
recurrence yet and stays only because dense structure is SPOKEN, not drawn
(§3.2) — the component exists for the 3–4-box case alone.

`qr` joined later, from the remote-access spec §5.2, not the session grep —
the Mac-side pairing display has nothing else to render a scannable link
with. remote-build-plan.md remote/7.

Every component has three renderers, because the flag-off path is the
current program by hard requirement (§1.3) and voice is a renderer too
(§3.3): `render` (Rich), `to_plain` (flowing text, also the degradation
target), and for choice/permission `speak_form` (the spoken presentation of
the same object). One structure, several presentations — never several
structures.
"""
from __future__ import annotations

import csv
import json
import re
from typing import Any

VOCABULARY = frozenset({
    "code", "panel", "table", "list", "diff", "diagram",
    "choice", "permission", "status", "qr", "markdown", "link", "image",
    # `surface` is the one kind whose renderer is not written here: an
    # extension surface is a stored HTML/CSS template, filled in Python and
    # mounted in a sandboxed iframe (Extensions design §3.6). The push
    # arrives naming a slug and its data, and the verb socket resolves it
    # into this shape — {"type": "surface", "surface", "title", "text",
    # "doc"} — before anything downstream sees it, so from here on it is an
    # ordinary component object carrying its own plain form.
    "surface",
    # `page` (htmlpad design §1): a stored HTML page from `vori/pages/`,
    # resolved by id at the verb socket into {"type": "page", "page",
    # "version", "title", "text"}. Like `surface`, the HTML is a browser
    # thing; everything here renders its plain form (`text`).
    "page",
})

# The mobile allowlist's negative space (remote/21, spec §7.3): components
# whose rendering at the phone's 40 columns loses content rather than
# wrapping — the diagram's no-wrap ASCII art crops its right edge, and a
# cropped QR grid is unscannable (and never needed remotely: the phone IS
# the other end of pairing). Derived from the audit of record in
# docs/mobile-component-fit.md; change one only with the other. Tables are
# the third rule — they fit at MOBILE_TABLE_MAX_COLUMNS and squeeze into
# uselessness past it — enforced with these at `session._render_component`.
MOBILE_UNFIT = frozenset({"diagram", "qr"})
MOBILE_TABLE_MAX_COLUMNS = 2


def mobile_refusal(obj: dict) -> str | None:
    """Why this component may not render on a 40-column remote display —
    or None if it may. The code safety net behind the prompt allowlist
    (which should catch it first); the caller turns the sentence into a
    system note the model sees, BEFORE anything reaches the mouth, so vori
    never says "on your screen" about something that isn't (spec
    principle 4)."""
    kind = obj.get("type")
    if kind in MOBILE_UNFIT:
        return (f"the {kind} component doesn't fit the phone screen — "
                "describe it in speech instead")
    if kind == "surface":
        # A surface's width comes from its DATA, so it cannot be judged from
        # the object's shape the way the two rules below are — the finished
        # document has to be measured. The measurement lives with the rest
        # of the surface push path; this stays the one door every caller
        # already knocks on (design §3.6.8).
        from .extensions import surfaces_host
        return surfaces_host.mobile_refusal(obj)
    if kind == "page":
        # A stored page passed `phone-fit` at save, so it fits by
        # construction; this branch exists so the one door every caller
        # already knocks on stays the one door (htmlpad design §12).
        from .pages import component as page_component
        return page_component.refusal(obj)
    if kind == "table" and len(obj.get("columns", [])) > MOBILE_TABLE_MAX_COLUMNS:
        return (f"a {len(obj['columns'])}-column table doesn't fit the "
                f"phone screen — {MOBILE_TABLE_MAX_COLUMNS} columns at "
                "most, or say it")
    return None


def parse(text: str) -> dict | None:
    """Is this block a registry component? Strict on purpose.

    A dict, a `type` key, a type in the closed vocabulary — anything else is
    plain text and takes today's path untouched (§7.2). Never raises: the
    output path this branches must be unkillable.
    """
    t = (text or "").strip()
    if not (t.startswith("{") and t.endswith("}")):
        return None
    try:
        obj = json.loads(t)
    except Exception:
        return None
    if not isinstance(obj, dict) or obj.get("type") not in VOCABULARY:
        return None
    return obj


def url_refusal(obj: dict) -> str | None:
    """Why a qr/link component's `url` may not be shown, or None if it may.
    Only http(s) is a link or a scan target — `javascript:`, `data:`,
    `vbscript:` and the rest are refused at the push, loudly. Same rule as
    the browser's `isSafeUrl` (vori-web/src/scratchpad/safeUrl.ts): no
    trimming, so a whitespace-prefixed value fails here too."""
    if obj.get("type") not in ("qr", "link"):
        return None
    url = obj.get("url")
    if isinstance(url, str) and re.match(r"https?://", url, re.IGNORECASE):
        return None
    return (f"a {obj['type']} url must start with http:// or https:// — "
            f"got {str(url)[:60]!r}")


# -- Rich rendering -----------------------------------------------------------

def render(obj: dict) -> Any | None:
    """Component object → Rich renderable. None = not renderable (caller
    falls back to plain). Import of rich is inside the function so a machine
    without it degrades to the plain path instead of failing at import."""
    try:
        from rich import box
        from rich.panel import Panel
        from rich.syntax import Syntax
        from rich.table import Table
        from rich.text import Text

        kind = obj.get("type")
        if kind == "code":
            return Panel(
                Syntax(str(obj.get("text", "")),
                       str(obj.get("language", "python")),
                       word_wrap=True),
                title=str(obj.get("title", "")) or None,
                box=box.ROUNDED)
        if kind == "diff":
            return Panel(
                Syntax(str(obj.get("text", "")), "diff", word_wrap=True),
                title=str(obj.get("title", "diff")), box=box.ROUNDED)
        if kind == "panel":
            return Panel(Text(str(obj.get("text", ""))),
                         title=str(obj.get("title", "")) or None,
                         box=box.ROUNDED)
        if kind == "image":
            # Pixels are a browser thing; the terminal stub is the paths
            # and captions the push carried (its `text`).
            return Panel(Text(str(obj.get("text", ""))),
                         title=str(obj.get("title", "")) or "image",
                         box=box.ROUNDED)
        if kind == "page":
            # Same posture as `surface` below: the terminal gets the plain
            # form the page carries, framed, never the HTML.
            return Panel(Text(str(obj.get("text", ""))),
                         title=str(obj.get("title", "")) or "page",
                         box=box.ROUNDED)
        if kind == "surface":
            # The document itself is a browser thing — this renderer has no
            # HTML in it and should not pretend otherwise. What the terminal
            # gets is the plain form every surface push carries, framed like
            # a panel, so the collapsed stub in the transcript says something
            # true about what went to the screen.
            return Panel(Text(str(obj.get("text", ""))),
                         title=str(obj.get("title", ""))
                         or str(obj.get("surface", "")) or None,
                         box=box.ROUNDED)
        if kind == "table":
            t = Table(box=box.SIMPLE_HEAVY,
                      title=str(obj.get("title", "")) or None)
            cols = [str(c) for c in obj.get("columns", [])]
            for c in cols:
                t.add_column(c)
            for row in obj.get("rows", []):
                cells = [str(x) for x in row][: len(cols) or None]
                t.add_row(*cells)
            return t
        if kind == "list":
            body = Text()
            numbered = bool(obj.get("numbered", False))
            for i, item in enumerate(obj.get("items", []), 1):
                head = f"{i}. " if numbered else "• "
                body.append(head, style="bold")
                body.append(f"{_item_text(item)}\n")
            return Panel(body, title=str(obj.get("title", "")) or None,
                         box=box.ROUNDED)
        if kind == "diagram":
            # ASCII already IS the rendering (§3.2) — boxes drawn by code,
            # never by the model.
            return Panel(Text(_draw_flow(obj.get("boxes", [])),
                              no_wrap=True),
                         title=str(obj.get("title", "")) or None,
                         box=box.ROUNDED)
        if kind == "markdown":
            # Rich has a real Markdown renderer; the raw text stays the
            # degradation target (to_plain) — markdown reads fine plain
            from rich.markdown import Markdown
            md = Markdown(str(obj.get("text", "")))
            title = str(obj.get("title", "") or "")
            return Panel(md, title=title or None, box=box.ROUNDED) if title else md
        if kind == "status":
            return Text(f"◦ {obj.get('text', '')}", style="italic")
        if kind == "qr":
            # Block only — no Panel. The caption/passcode/instruction line
            # are call-site content (remote/8): a border here would sit
            # flush against the quiet zone and this component's one job is
            # a scannable grid.
            return Text(_qr_halfblocks(_qr_matrix(str(obj.get("url", "")))),
                        no_wrap=True)
        if kind == "link":
            # The terminal can't open anything, so the URL itself IS the
            # content — same shape the browser's own copy affordance
            # degrades to when there's no clipboard.
            return Panel(Text(str(obj.get("url", ""))),
                         title=str(obj.get("title", "")) or None,
                         box=box.ROUNDED)
        if kind in ("choice", "permission"):
            body = Text()
            body.append(f"{obj.get('question', '')}\n\n")
            for opt in _options(obj):
                body.append(f"  [{opt['key']}] ", style="bold")
                body.append(f"{opt['label']}\n")
                if opt.get("detail"):
                    body.append(f"      {opt['detail']}\n", style="dim")
            style = "red" if kind == "permission" else "cyan"
            return Panel(body,
                         title="permission" if kind == "permission" else
                         str(obj.get("title", "choose")),
                         border_style=style, box=box.HEAVY)
    except Exception:
        return None
    return None


def _item_text(item) -> str:
    """A list item as one line: a string as-is, `{title, caption?}` as
    "title — caption", any other shape as JSON (never a dict's repr)."""
    if isinstance(item, dict) and isinstance(item.get("title"), str):
        caption = item.get("caption")
        return (f"{item['title']} — {caption}"
                if isinstance(caption, str) and caption else item["title"])
    if isinstance(item, (dict, list)):
        return json.dumps(item, ensure_ascii=False)
    return str(item)


def _options(obj: dict) -> list[dict]:
    """Options normalised — a permission with none supplied gets the two or
    three it means (§3.3: one object, two renderers, fixed semantics).

    The third option is present only when the caller put a tool name in
    `always_allow`. Absent means absent: a permission object that says
    nothing about standing grants offers two options, exactly as before.
    The caller filling that field is the permission gate, via
    `permissions.can_always_allow` — the option is never inferred here, so
    no renderer can offer a choice the gate would refuse to honour.
    """
    opts = [{"key": str(o.get("key", i + 1)), "label": str(o.get("label", "")),
             "detail": str(o.get("detail", "") or "")}
            for i, o in enumerate(obj.get("options", []))
            if isinstance(o, dict)]
    if not opts and obj.get("type") == "permission":
        opts = [{"key": "y", "label": "approve"},
                {"key": "n", "label": "deny"}]
        tool = str(obj.get("always_allow", "") or "")
        if tool:
            opts.append({"key": "a",
                         "label": f"always allow {tool} (this tool only)"})
        server = str(obj.get("always_allow_server", "") or "")
        if tool and server:
            # Never collapsed into the option above: two grants of very
            # different size, named separately, so choosing between them is
            # a choice and not a guess about what the button meant.
            opts.append({
                "key": "s",
                "label": f"always allow ALL {server} tools "
                         f"(every tool from that server, including ones it "
                         f"hasn't used yet)"})
    return opts


def _draw_flow(boxes: list) -> str:
    """3–4 labelled boxes joined by arrows. More than 4 is refused — dense
    structure is spoken, not drawn (§3.2)."""
    labels = [str(b) for b in boxes][:4]
    if not labels:
        return ""
    tops, mids, bots = [], [], []
    for lab in labels:
        w = len(lab) + 2
        tops.append("┌" + "─" * w + "┐")
        mids.append("│ " + lab + " │")
        bots.append("└" + "─" * w + "┘")
    return "\n".join(("   ".join(tops),
                      " → ".join(mids),
                      "   ".join(bots)))


# -- diagram source validation -------------------------------------------------
#
# Not a Mermaid parser — replicating one is out of proportion to the failures
# that actually happen (§ the diagram vocabulary's own note: dense structure
# is spoken, not drawn, so `diagram` only ever carries 3-4 boxes' worth of
# text). This catches the shapes that are certain to break, keyed by the
# diagram's own leading keyword, so it grows one entry at a time as real
# pushes fail instead of trying to be complete on day one.

def _timeline_colon_gotcha(body_lines: list[str]) -> str | None:
    """Timeline reads `:` as ITS OWN field separator (`period : event :
    event`), so a colon written INSIDE a label — a clock time like "19:43",
    a ratio like "3:1" — splits into an extra field instead of staying part
    of the text. Every real timeline example spaces the separator, so a
    colon with no surrounding whitespace is never the intentional one."""
    for line in body_lines:
        stripped = line.strip()
        if not stripped or stripped.split()[0] in ("title", "section"):
            continue
        m = re.search(r"\S:\S", stripped)
        if m:
            return (f"timeline line {stripped!r} has a colon with no space "
                     f"around it ({m.group(0)!r}) — timeline reads `:` as "
                     f"its own field separator, so this reads as an extra "
                     f"field instead of one label")
    return None


def _split_top_level(s: str) -> list[str]:
    """Comma-split `s`, except inside a quoted span — so a category like
    `"Q1, partial"` stays one item instead of splitting on its own comma."""
    items: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    items.append("".join(buf).strip())
    return [i for i in items if i]


def _bracket_items(s: str) -> list[str] | None:
    """The comma-separated items inside the first `[...]` in `s`, or None
    if there is no bracket — which for x-axis/y-axis means the range form
    (`min --> max`) was used instead, nothing here to count."""
    m = re.search(r"\[([^\]]*)\]", s)
    return _split_top_level(m.group(1)) if m else None


_XY_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.\d+|\.\d+|\d+)")
_XY_QUOTED_RE = re.compile(r'"[^"]*"|`[^`]*`')


def _xychart_axis_gotcha(body_lines: list[str]) -> str | None:
    """Two shapes that parse clean but plot wrong: y-axis only ever takes
    the `min --> max` form — a bare pair of numbers with no arrow isn't a
    fallback spelling, the grammar has no rule for that token at all — and
    a bar/line series plots one point per x-axis category in order, so a
    series shorter or longer than the x-axis list silently misaligns
    instead of erroring."""
    x_count: int | None = None
    for line in body_lines:
        stripped = line.strip()
        low = stripped.lower()
        if re.match(r"y-axis\b", low):
            rest = _XY_QUOTED_RE.sub("", stripped[len("y-axis"):])
            nums = _XY_NUMBER_RE.findall(rest)
            if len(nums) >= 2 and "-->" not in rest:
                return (f"xychart line {stripped!r} has a y-axis range "
                         f"written as two bare numbers — mermaid only "
                         f"accepts `min --> max`, so this is an unexpected "
                         f"token instead of a range")
        elif re.match(r"x-axis\b", low):
            items = _bracket_items(stripped)
            if items is not None:
                x_count = len(items)
        elif re.match(r"(bar|line)\b", low) and x_count is not None:
            items = _bracket_items(stripped)
            if items is not None and len(items) != x_count:
                return (f"xychart line {stripped!r} has {len(items)} data "
                         f"point(s) but the x-axis lists {x_count} — each "
                         f"value plots against one x-axis category in "
                         f"order, so a mismatched count misaligns every "
                         f"point after it")
    return None


def _sankey_row_gotcha(body_lines: list[str]) -> str | None:
    """Every row is exactly three CSV fields — source,target,value, no
    header, no fourth column — and the third field gets a plain float
    parse: a row shaped any other way, or a value that isn't a number,
    breaks the parse instead of drawing a thinner link."""
    for line in body_lines:
        stripped = line.strip()
        try:
            fields = next(csv.reader([stripped]))
        except csv.Error:
            continue
        if len(fields) != 3:
            return (f"sankey line {stripped!r} has {len(fields)} field(s) "
                     f"instead of exactly source,target,value — sankey-beta "
                     f"parses raw CSV with no header and no fourth column")
        value = fields[2].strip()
        try:
            float(value)
        except ValueError:
            return (f"sankey line {stripped!r} has {value!r} as its value "
                     f"field — sankey-beta reads that third column as a "
                     f"plain number, and this isn't one")
    return None


_PIE_DIRECTIVES = ("title", "showdata", "acctitle", "accdescr")


def _pie_quote_gotcha(body_lines: list[str]) -> str | None:
    """A pie label is one quoted string, and the grammar's only escape for
    a literal quote inside it is a backslash pair (`\\"`) — a bare
    unescaped quote closes the label early, so the rest of the line is
    read as unexpected input instead of trailing label text."""
    for line in body_lines:
        stripped = line.strip()
        words = stripped.split()
        if not words or words[0].lower() in _PIE_DIRECTIVES:
            continue
        unescaped = len(re.findall(r'(?<!\\)"', stripped))
        if unescaped > 2:
            return (f"pie line {stripped!r} has an unescaped quote inside "
                     f"its label — the label ends at that quote, so "
                     f"everything after it is read as leftover input "
                     f"instead of part of the text")
    return None


_GANTT_DIRECTIVES = ("dateformat", "title", "excludes", "includes",
                      "axisformat", "todaymarker", "tickinterval",
                      "section", "click", "acctitle", "accdescr",
                      "displaymode", "weekday")


def _gantt_colon_gotcha(body_lines: list[str]) -> str | None:
    """A task line splits at its FIRST colon — everything before is the
    name, everything after is the comma-separated status/id/date list — so
    a colon written inside the task name doesn't join it, it truncates the
    name and pushes the rest of the label into the field list instead."""
    for line in body_lines:
        stripped = line.strip()
        words = stripped.split()
        if not words or words[0].rstrip(":").lower() in _GANTT_DIRECTIVES:
            continue
        colon = stripped.find(":")
        if colon == -1:
            continue
        data = stripped[colon + 1:]
        for m in re.finditer(":", data):
            i = m.start()
            before = data[i - 1] if i > 0 else ""
            after = data[i + 1] if i + 1 < len(data) else ""
            if before.isdigit() and after.isdigit():
                continue  # HH:mm(:ss) from a custom dateFormat — a real clock, not a name
            return (f"gantt line {stripped!r} has a second colon in "
                     f"{data.strip()!r} — gantt reads the FIRST `:` on the "
                     f"line as the name/data split, so a colon meant to "
                     f"stay in the task name spills into the field list")
    return None


_JOURNEY_DIRECTIVES = ("title", "section")


def _journey_colon_gotcha(body_lines: list[str]) -> str | None:
    """A task line is `name : score : actor, actor` — exactly two colons —
    and the task name can't hold one of its own (the lexer excludes `:`
    from that token entirely), so a third colon means one meant for the
    name landed in the line and shifted the score/actor split over by one."""
    for line in body_lines:
        stripped = line.strip()
        words = stripped.split()
        if not words or words[0].rstrip(":").lower() in _JOURNEY_DIRECTIVES:
            continue
        if stripped.count(":") > 2:
            return (f"journey line {stripped!r} has more than the two "
                     f"colons a task line takes (name : score : actors) — "
                     f"the task name can't hold one of its own, so an "
                     f"embedded colon shifts everything after it over by "
                     f"one field")
    return None


def _flowchart_label_gotcha(body_lines: list[str]) -> str | None:
    """Two shapes that only break inside a plain `[]` label: the lexer has
    no escape for a quote, so one embedded in a quoted label ends it early
    — and parentheses are shape syntax outside of quotes, so a `(` or `)`
    inside an UNQUOTED `[]` label reads as the start of a new node instead
    of staying text. Quoting the label is the actual fix for the parens
    case, which is why a quoted `["(...)"]` is never flagged here."""
    for line in body_lines:
        stripped = line.strip()
        for content in re.findall(r"\[([^\[\]]*)\]", stripped):
            if content.startswith("(") and content.endswith(")"):
                continue  # the [(...)] cylinder shape, not a stray paren
            if content.startswith('"'):
                if content.count('"') > 2:
                    return (f"flowchart line {stripped!r} has a quote "
                             f"inside a quoted [] label ({content!r}) — "
                             f"the lexer has no escape for it, so the "
                             f"label ends at that quote instead of the "
                             f"closing one")
            elif "(" in content or ")" in content:
                return (f"flowchart line {stripped!r} has a parenthesis "
                         f"inside an unquoted [] label ({content!r}) — "
                         f"outside quotes `(`/`)` start a new node shape, "
                         f"so the label ends there instead of staying text")
    return None


def _sequence_participant_colon_gotcha(body_lines: list[str]) -> str | None:
    """`participant`/`actor` takes a bare name token, and the lexer
    excludes `:` from that token entirely — colon is reserved for message
    text on the arrow lines — so a colon in the declared name (not the
    optional `as` alias after it) is never valid input."""
    for line in body_lines:
        stripped = line.strip()
        m = re.match(r"(?i)^(?:create\s+)?(participant|actor)\s+(.*)$", stripped)
        if not m:
            continue
        rest = m.group(2)
        as_split = re.search(r"(?i)\s+as\s+", rest)
        name = rest[:as_split.start()] if as_split else rest
        if ":" in name:
            return (f"sequenceDiagram line {stripped!r} has a colon in the "
                     f"participant name {name.strip()!r} — the name token "
                     f"can't contain `:` at all, that character is "
                     f"reserved for message text on the arrow lines")
    return None


_DIAGRAM_GOTCHAS = {
    "timeline": _timeline_colon_gotcha,
    "xychart-beta": _xychart_axis_gotcha,
    "xychart": _xychart_axis_gotcha,
    "sankey-beta": _sankey_row_gotcha,
    "sankey": _sankey_row_gotcha,
    "pie": _pie_quote_gotcha,
    "gantt": _gantt_colon_gotcha,
    "journey": _journey_colon_gotcha,
    "flowchart": _flowchart_label_gotcha,
    "graph": _flowchart_label_gotcha,
    "sequenceDiagram": _sequence_participant_colon_gotcha,
}


def diagram_warning(obj: dict) -> str | None:
    """A known-bad Mermaid shape, named — or None, which means "no known
    complaint", not "definitely valid". The browser's own mermaid.render
    (Mermaid.tsx) is still the last word, and a source that fails there
    still falls back to text; this exists so the sender learns AT THE PUSH
    SITE instead of two turns later from "it did not render", already
    having to guess which line was wrong."""
    if obj.get("type") != "diagram":
        return None
    text = str(obj.get("text", "") or "")
    if not text.strip():
        return None  # boxes-only diagrams are code-generated flowcharts (_draw_flow) — always valid
    lines = [ln for ln in text.splitlines()
             if ln.strip() and not ln.strip().startswith("%%")]
    if not lines:
        return None
    kind = lines[0].split()[0] if lines[0].split() else ""
    check = _DIAGRAM_GOTCHAS.get(kind)
    return check(lines[1:]) if check else None


def _qr_matrix(url: str) -> list[list[bool]]:
    """URL -> the QR module grid, quiet zone included. `border=4` is the
    QR standard's own 4-module margin (ISO/IEC 18004) — the `qrcode`
    library bakes it into the matrix, so there is nothing to add by hand."""
    import qrcode

    qr = qrcode.QRCode(border=4)
    qr.add_data(url)
    qr.make(fit=True)
    return [[bool(cell) for cell in row] for row in qr.get_matrix()]


# Two modules per terminal row via half-block glyphs. Polarity matches the
# `qrcode` library's own tty convention (`print_ascii(tty=True)`, which
# forces `invert=True`): a dark module leaves the glyph cell blank so the
# terminal's own (usually dark) background shows through, and a light
# module is the one that gets ink. On the common dark-background terminal
# this reproduces standard black-on-white QR polarity without vori forcing
# its own ANSI colours over a component every other renderer leaves themed.
_QR_GLYPH = {
    (False, False): "█",
    (True, False): "▄",
    (False, True): "▀",
    (True, True): " ",
}
_QR_DARK = {glyph: pair for pair, glyph in _QR_GLYPH.items()}


def _qr_halfblocks(matrix: list[list[bool]]) -> str:
    """Module grid -> half-block terminal art (`_QR_GLYPH`), one string
    row per two module rows. The trailing module row, if the grid's height
    is odd (it always is — quiet zone even + odd base size), pairs with an
    all-light phantom row, exactly as a lone top row does mid-grid."""
    if not matrix:
        return ""
    w = len(matrix[0])
    pad = [False] * w
    rows = []
    for y in range(0, len(matrix), 2):
        top = matrix[y]
        bot = matrix[y + 1] if y + 1 < len(matrix) else pad
        rows.append("".join(_QR_GLYPH[(top[x], bot[x])] for x in range(w)))
    return "\n".join(rows)


def qr_block(url: str) -> str:
    """URL -> the finished half-block grid, as one plain multi-line string.

    The public seam remote/8 paints the pairing QR through: the live prompt
    region composes raw (style, text) fragments, not Rich renderables, so it
    needs the grid as text rather than through `render()`. Same matrix, same
    glyph table, same polarity decision (docs/decisions/0024) as the `qr`
    registry component — one implementation, two presentation paths."""
    return _qr_halfblocks(_qr_matrix(url))


def _qr_decode(halfblocks: str) -> list[list[bool]]:
    """The inverse of `_qr_halfblocks` — used only by the round-trip test,
    which is the actual guarantee that the glyph table above is self
    consistent (a typo in `_QR_GLYPH` would otherwise only show up as a
    QR code that a camera silently fails to read)."""
    matrix: list[list[bool]] = []
    for line in halfblocks.split("\n") if halfblocks else []:
        top_row: list[bool] = []
        bot_row: list[bool] = []
        for ch in line:
            top, bot = _QR_DARK[ch]
            top_row.append(top)
            bot_row.append(bot)
        matrix.append(top_row)
        matrix.append(bot_row)
    return matrix


def to_ansi(obj: dict, width: int = 100) -> str | None:
    """Rich renderable → ANSI string, for printing through the existing
    prompt_toolkit output path in flowing mode. None on any trouble — the
    caller's fallback is `to_plain`, then raw text, and the chain never
    raises (§0)."""
    try:
        from rich.console import Console
        import io

        r = render(obj)
        if r is None:
            return None
        buf = io.StringIO()
        Console(file=buf, force_terminal=True, width=max(40, width),
                highlight=False).print(r)
        return buf.getvalue().rstrip("\n")
    except Exception:
        return None


# -- the plain renderer (flag off / degradation target) -----------------------

def to_plain(obj: dict) -> str:
    """Every component as honest plain text. This is what `ui.components`
    off means, and the bottom of the degradation ladder — so every type
    MUST render here, and none may raise."""
    try:
        kind = obj.get("type")
        title = str(obj.get("title", "") or "")
        head = f"— {title} —\n" if title else ""
        # `surface` sits with these because the push path already resolved
        # it: `text` is the plain form of the same data the document draws,
        # and it is carried on EVERY surface push precisely so that this
        # renderer — the bottom of the degradation ladder — has something
        # true to print (SU-10).
        if kind in ("code", "diff", "panel", "markdown", "surface", "image", "page"):
            return head + str(obj.get("text", ""))
        if kind == "table":
            cols = [str(c) for c in obj.get("columns", [])]
            lines = ["  ".join(cols)] if cols else []
            lines += ["  ".join(str(x) for x in row)
                      for row in obj.get("rows", [])]
            return head + "\n".join(lines)
        if kind == "list":
            numbered = bool(obj.get("numbered", False))
            return head + "\n".join(
                (f"{i}. {_item_text(item)}" if numbered
                 else f"- {_item_text(item)}")
                for i, item in enumerate(obj.get("items", []), 1))
        if kind == "diagram":
            return head + _draw_flow(obj.get("boxes", []))
        if kind == "status":
            return f"[{obj.get('text', '')}]"
        if kind == "qr":
            # A TERM=dumb session (or `ui.components` off) gets a link, not
            # a broken half-block grid — the degradation target the block
            # renderer has no fallback for on its own.
            caption = str(obj.get("caption", "") or "")
            url = str(obj.get("url", ""))
            return f"{caption}\n{url}" if caption else url
        if kind == "link":
            return head + str(obj.get("url", ""))
        if kind in ("choice", "permission"):
            lines = [str(obj.get("question", ""))]
            for o in _options(obj):
                lines.append(f"  [{o['key']}] {o['label']}")
                if o.get("detail"):
                    lines.append(f"      {o['detail']}")
            return head + "\n".join(lines)
        return str(obj)
    except Exception:
        return str(obj)


# -- the voice renderer (§3.3: same object, spoken) ---------------------------

def speak_form(obj: dict) -> str | None:
    """The spoken presentation of a choice/permission — or None for
    components that are screen-only by nature. Voice and terminal are two
    renderers over one structure; this is the voice one."""
    kind = obj.get("type")
    if kind not in ("choice", "permission"):
        return None
    opts = _options(obj)
    q = str(obj.get("question", "")).strip().rstrip("?")
    if kind == "permission":
        # The audio-only case is the one that matters here: on a phone with
        # nothing on screen, an option that isn't SAID doesn't exist. So the
        # third option is spoken whenever it is offered — and spoken with
        # the friendly tool name, because the identifier is unsayable.
        tool = str(obj.get("always_allow", "") or "")
        if tool:
            # `always_label` is the sayable form of the same name, filled by
            # the caller (permissions.friendly_tool). This module stays
            # ignorant of vori — it renders what it is handed.
            said = str(obj.get("always_label", "") or tool)
            server = str(obj.get("always_allow_server", "") or "")
            if server:
                # Both breadths SAID, distinctly. The audio-only case is
                # the one that matters: an option nobody speaks does not
                # exist to a phone in a pocket, and two options collapsed
                # into one sentence is a choice the user cannot make.
                return (f"{q}? Yes, or no. Or say always allow, and I'll "
                        f"stop asking about {said}. Or say always allow "
                        f"all, and I'll stop asking about every {server} "
                        f"tool.")
            return (f"{q}? Yes, no — or say always allow, and "
                    f"{said} stops asking.")
        return f"{q}? Yes or no."
    spoken = ", or ".join(o["label"] for o in opts[:4])
    return f"{q}? {spoken}?"
