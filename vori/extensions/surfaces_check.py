"""The save-time mechanical reject-list for a surface (Extensions design
§3.6.5, implementation task 21 `surfacecheck`).

**A deterministic scan, never a judgement call** (SU-19). Every rule here
blocks the save. There are no warnings in `check()` — the non-blocking tier
is `problems()` at the bottom of this file, and the difference is
principled: a refusal is something that would be *wrong on the screen or
unsafe*, a problem is something that would be *unhelpful*.

What is refused:

| rule | what it catches |
|---|---|
| `script` | a `<script>` of any kind, including `type="module"` and JSON-LD |
| `event-handler` | any `on*` attribute, matched by pattern rather than enumerated |
| `script-url` | a `javascript:` or `vbscript:` URL in markup or CSS |
| `forbidden-element` | `<iframe> <object> <embed> <applet> <form>` |
| `link-element` | a `<link>` — every stylesheet a surface gets is injected for it |
| `external-url` | anything that fetches: `src`, `url()`, `@import`, an outward `@font-face` |
| `data-url` | a `data:`/`blob:` URL that is not a raster image |
| `font-size` | a font size in any unit — only the six type roles exist |
| `colour` | a colour that is not one of the app's design tokens |
| `motion` | a `transition`/`animation`, or a duration or easing that is not a token |

Two readings the table above settles, because both are places a careless
implementation would be either wrong or unfairly strict:

- **An `<a href>` is not an external URL.** The design settles anchors
  separately (§3.6.4: "`http`, `https` and `mailto`", target enforced by the
  document's `<base target="_blank">"). What the external-URL rule is about
  is *fetching* — SU-4's "no API calls, made real" — so it governs `src`,
  `url()`, `@import`, `@font-face` and `<link>`, and an anchor the user
  chooses to follow is a different thing from the document reaching out on
  its own.
- **`data:image/svg+xml` is refused** even though SVG is an image. The
  table's own reason for the data-URL rule is "could carry markup or code",
  and an SVG data URL is markup. A surface that wants vector art inlines an
  `<svg>` element instead, which is scanned by every rule here.

The colour and type-role vocabulary is **not restated here** — see
`design_tokens.py`. One list, defined once, used three ways (§3.6.5.1).
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Callable

from . import design_tokens

# ── the refusal ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Refusal:
    """One reason a save did not happen. `rule` is stable and machine-
    readable; `message` is what a person is told, and it always names the
    specific thing rather than the category."""
    rule: str
    where: str       # "template" or "styles"
    message: str
    snippet: str = ""

    def __str__(self) -> str:
        return f"{self.where}: {self.message}"


@dataclass(frozen=True)
class Policy:
    """What the shared scanner treats as allowed. The default is exactly the
    surface rules; scratchpad pages (`vori/pages/check.py`) reuse the same
    scanner with a narrower palette and their own motion rule, rather than
    restating any of it (htmlpad design §7.1).

    - `colour_vars`: the custom properties a colour position may name;
      `None` means the app's full token list (`design_tokens.color_vars()`).
    - `motion`: `None` refuses every `transition`/`animation` (surfaces do
      not animate); otherwise called as `motion(prop, value, where, out)`
      for each such declaration and owns the verdict.
    - `allow_keyframes`: whether an `@keyframes` block is itself refused.
    """
    colour_vars: frozenset[str] | None = None
    motion: Callable[[str, str, str, list], None] | None = None
    allow_keyframes: bool = False

    def colours(self) -> frozenset[str]:
        return self.colour_vars if self.colour_vars is not None \
            else design_tokens.color_vars()


SURFACE = Policy()


# ── shared vocabulary ────────────────────────────────────────────────────

FORBIDDEN_ELEMENTS: tuple[str, ...] = ("iframe", "object", "embed", "applet", "form")

#: Attributes that make the document reach out on its own. `href` is
#: deliberately absent — it is handled per element, because an anchor is a
#: navigation the reader chooses and a `<link>` is a fetch.
FETCHING_ATTRS: frozenset[str] = frozenset({
    "src", "srcset", "poster", "data", "background", "action", "formaction",
    "ping", "manifest", "cite", "longdesc", "codebase", "xlink:href", "profile",
})

#: HTML/SVG presentation attributes that carry a colour. Same palette rule
#: as CSS — a `fill="#c00"` is exactly the theme break `color: #c00` is.
COLOR_ATTRS: frozenset[str] = frozenset({
    "bgcolor", "color", "bordercolor", "fill", "stroke", "stop-color",
    "flood-color", "lighting-color", "text", "link", "vlink", "alink",
})

#: Schemes an `<a href>` may use (§3.6.4, SU-O5). Everything else, including
#: a relative path that cannot resolve inside a `srcdoc` document, is refused.
LINK_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto"})

#: The 148 CSS named colours. A spec constant, not a project list, so it
#: cannot drift against anything of ours.
NAMED_COLORS: frozenset[str] = frozenset("""
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond
blue blueviolet brown burlywood cadetblue chartreuse chocolate coral
cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray
darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid
darkred darksalmon darkseagreen darkslateblue darkslategray darkslategrey
darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue
firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod
gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue
lightyellow lime limegreen linen magenta maroon mediumaquamarine mediumblue
mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen
mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin
navajowhite navy oldlace olive olivedrab orange orangered orchid palegoldenrod
palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum
powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon
sandybrown seagreen seashell sienna silver skyblue slateblue slategray
slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet
wheat white whitesmoke yellow yellowgreen
""".split())

#: Colour-producing functions. Every one of them takes numbers, which is the
#: whole objection: a number is a colour that does not follow the theme.
_COLOR_FUNCS = re.compile(
    r"(?<![-\w])(rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix|"
    r"device-cmyk|light-dark)\s*\(", re.I)
_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")

#: Easing keywords and functions. The tokens in `index.css` are the only two
#: easings that exist; everything below is a hand-picked curve.
_EASING_WORDS = frozenset({
    "ease", "ease-in", "ease-out", "ease-in-out", "linear", "step-start",
    "step-end",
})
_EASING_FUNCS = re.compile(r"(?<![-\w])(cubic-bezier|steps)\s*\(", re.I)
_TIME = re.compile(r"(?<![-\w.])\d*\.?\d+\s*(ms|s)(?![-\w])", re.I)
_LENGTH = re.compile(r"(?<![-\w.])\d*\.?\d+\s*(px|rem|em|ex|ch|pt|pc|in|cm|mm|q|vh|vw|vmin|vmax|%)(?![-\w])", re.I)

#: Absolute font-size keywords. Not a unit, but not a role either — and the
#: rule is that only the six roles exist.
_FONT_SIZE_KEYWORDS = frozenset({
    "xx-small", "x-small", "small", "medium", "large", "x-large", "xx-large",
    "xxx-large", "smaller", "larger",
})

#: Properties whose value is read for a literal colour. Matched by the
#: helper below rather than as a flat set, so a vendor-prefixed or
#: longhand spelling is covered without being listed.
_COLOR_PROPS: frozenset[str] = frozenset({
    "color", "fill", "stroke", "box-shadow", "text-shadow", "filter",
    "backdrop-filter", "caret-color", "accent-color", "stop-color",
    "flood-color", "lighting-color", "scrollbar-color", "column-rule",
    "text-emphasis", "list-style",
})

#: Properties exempt from the named-colour scan, because a word that happens
#: to be a colour name is ordinary content or an ordinary font there.
_NAMED_COLOR_EXEMPT: frozenset[str] = frozenset({
    "font-family", "font", "content", "grid-template-areas", "grid-area",
    "grid-template", "will-change", "transition-property", "quotes",
    "counter-reset", "counter-increment", "animation-name",
})


def _is_color_prop(prop: str) -> bool:
    return (prop in _COLOR_PROPS
            or prop.endswith("-color")
            or prop.startswith("background")
            or prop.startswith("border")
            or prop.startswith("outline")
            or prop.startswith("text-decoration")
            or prop.startswith("-webkit-text-fill")
            or prop.startswith("-webkit-text-stroke"))


# ── normalising a URL before looking at it ───────────────────────────────

_SQUEEZE = re.compile(r"[\s\x00-\x1f\x7f]+")


def _normalise_url(raw: str) -> str:
    """Entity-decoded, whitespace-stripped, lowercased. `java&#09;script:`
    and `java\\nscript:` are the same URL as `javascript:` to a browser, so
    they are the same URL to this check."""
    return _SQUEEZE.sub("", html.unescape(raw or "")).lower()


def _scheme(url: str) -> str:
    """The scheme of a normalised URL, or `""` for a relative one. `//host`
    is protocol-relative, which is as external as `https://host`."""
    if url.startswith("//"):
        return "https"
    head = re.split(r"[/?#]", url, maxsplit=1)[0]
    return head.split(":", 1)[0] if ":" in head else ""


def _data_url_refusal(url: str) -> str | None:
    """Why this `data:`/`blob:` URL is refused, or `None` if it is a raster
    image and therefore allowed (`img-src data:` already bounds it)."""
    if url.startswith("blob:"):
        return ("a blob: URL — it can only come from script, and a surface "
                "runs none")
    if not url.startswith("data:"):
        return None
    mediatype = url[len("data:"):].split(",", 1)[0].split(";", 1)[0].strip()
    if mediatype == "image/svg+xml":
        return ("a data:image/svg+xml URL — an SVG data URL is markup; inline "
                "an <svg> element instead, which the rest of these rules can see")
    if mediatype.startswith("image/"):
        return None
    return (f"a data: URL carrying {mediatype or 'text/plain'} — the only "
            f"data: URL a surface may hold is a raster image")


# ── the HTML pass ────────────────────────────────────────────────────────

class _Scanner(HTMLParser):
    """Walks the template, collecting refusals and the CSS it carries. Kept
    lenient (`HTMLParser` never raises on bad markup) — the raw-text pass in
    `_check_html` is what covers markup this parser tokenises differently
    from a browser."""

    def __init__(self, policy: Policy = SURFACE) -> None:
        super().__init__(convert_charrefs=True)
        self.policy = policy
        self.refusals: list[Refusal] = []
        self.style_blocks: list[str] = []
        self.inline_styles: list[str] = []
        self._in_style = False

    # -- collection ------------------------------------------------------

    def handle_starttag(self, tag: str, attrs) -> None:
        self._element(tag, attrs)
        if tag == "style":
            self._in_style = True

    def handle_startendtag(self, tag: str, attrs) -> None:
        self._element(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.style_blocks.append(data)

    # -- the rules -------------------------------------------------------

    def _add(self, rule: str, message: str, snippet: str = "") -> None:
        self.refusals.append(Refusal(rule, "template", message, snippet))

    def _element(self, tag: str, attrs) -> None:
        if tag == "script":
            self._add("script", "a <script> element — a surface runs nothing", "<script>")
        elif tag in FORBIDDEN_ELEMENTS:
            self._add("forbidden-element",
                      f"a <{tag}> element — a surface draws and nothing else",
                      f"<{tag}>")
        elif tag == "link":
            self._add("link-element",
                      "a <link> element — a surface loads no stylesheet of its "
                      "own; the theme tokens and type roles are injected for it",
                      "<link>")

        for name, value in attrs:
            name = (name or "").lower()
            value = value or ""
            if name.startswith("on") and len(name) > 2:
                self._add("event-handler",
                          f"an {name} handler on <{tag}> — a surface runs nothing",
                          f"{name}=")
                continue
            self._attr(tag, name, value)

    def _attr(self, tag: str, name: str, value: str) -> None:
        url = _normalise_url(value)
        if name in FETCHING_ATTRS or name == "href" or name == "srcset":
            if url.startswith("javascript:") or url.startswith("vbscript:"):
                self._add("script-url",
                          f"a {url.split(':', 1)[0]}: URL in {name} on <{tag}> — "
                          f"a surface runs nothing", value[:60])
                return
            data_why = _data_url_refusal(url)
            if data_why is not None:
                self._add("data-url", f"{name} on <{tag}> is {data_why}", value[:60])
                return

        if name == "href" and tag in ("a", "area"):
            if url and not url.startswith("#") and _scheme(url) not in LINK_SCHEMES:
                self._add("external-url",
                          f"a link to {value[:40]!r} — a surface's links may only "
                          f"be http, https or mailto", value[:60])
        elif name in FETCHING_ATTRS or name == "href":
            for one in (value.split(",") if name == "srcset" else [value]):
                one_url = _normalise_url(one.strip().split(" ")[0])
                if not one_url or one_url.startswith("#"):
                    continue
                if _data_url_refusal(one_url) is None and one_url.startswith("data:"):
                    continue
                self._add("external-url",
                          f"{name} on <{tag}> fetches {one.strip()[:40]!r} — a "
                          f"surface fetches nothing; the only image it can carry "
                          f"is an inline data: image", one.strip()[:60])

        if name == "style" and value.strip():
            self.inline_styles.append(value)

        if name in COLOR_ATTRS and value.strip():
            literal = _literal_colours(value)
            if literal:
                self._add("colour",
                          f'{name}="{value[:30]}" on <{tag}> sets {literal[0]} '
                          f"directly — the palette is the app's theme tokens, and "
                          f"a raw colour does not follow the theme", value[:60])
            else:
                tokens = self.policy.colours()
                for ref in _VAR_FUNC.findall(value):
                    if ref not in tokens:
                        self._add("colour",
                                  f'{name}="{value[:30]}" on <{tag}> names '
                                  f"var({ref}), which is not a design token", ref)
                        break


def _literal_colours(value: str) -> list[str]:
    """Every literal colour in a value: hex, a colour function, or a named
    CSS colour. Empty when the value is a token, a keyword, or has no
    colour in it at all."""
    found: list[str] = []
    # `url(#gradient)` is a same-document reference, not a hex colour, and
    # an id made of hex letters would otherwise read as one.
    stripped = _URL_FUNC.sub(" ", _strip_quoted(value))
    for m in _HEX.finditer(stripped):
        found.append(m.group(0))
    for m in _COLOR_FUNCS.finditer(stripped):
        found.append(f"{m.group(1)}()")
    for word in _value_words(stripped):
        if word in NAMED_COLORS:
            found.append(word)
    return found


# ── CSS ──────────────────────────────────────────────────────────────────

_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_INNERMOST_BLOCK = re.compile(r"\{([^{}]*)\}")
_URL_FUNC = re.compile(r"(?<![-\w])url\(\s*([^)]*?)\s*\)", re.I)
_VAR_FUNC = re.compile(r"(?<![-\w])var\(\s*(--[\w-]+)", re.I)
_VAR_CALL = re.compile(r"(?<![-\w])var\([^()]*\)", re.I)


def _strip_quoted(text: str) -> str:
    return _QUOTED.sub(" ", text)


def _value_words(value: str) -> list[str]:
    """Bare words in a value — function calls, numbers and `var()` bodies
    excluded, so `linear-gradient(...)` never reads as the easing `linear`
    and `var(--fg-muted)` never reads as a word."""
    without_funcs = re.sub(r"(?<![-\w])[-\w]+\([^()]*\)", " ", value)
    return [w.lower() for w in re.findall(r"(?<![-\w.#])[a-zA-Z][-\w]*", without_funcs)]


def _declarations(css: str) -> list[tuple[str, str]]:
    """`(property, value)` for every declaration in every innermost rule
    block. Selectors and at-rule preludes are outside a brace pair, so they
    never read as declarations, and `@media` nesting resolves because only
    the innermost blocks match."""
    out: list[tuple[str, str]] = []
    for block in _INNERMOST_BLOCK.findall(css):
        out.extend(_declaration_list(block))
    return out


def _declaration_list(text: str) -> list[tuple[str, str]]:
    """A bare `a: b; c: d` list — the body of a rule, or the whole of an
    inline `style` attribute."""
    out: list[tuple[str, str]] = []
    for part in text.split(";"):
        if ":" not in part:
            continue
        prop, _, value = part.partition(":")
        prop = prop.strip().lower()
        if not prop or not re.fullmatch(r"-{0,2}[a-zA-Z][-\w]*", prop):
            continue
        out.append((prop, value.strip()))
    return out


def _custom_properties(decls: list[tuple[str, str]]) -> dict[str, str]:
    return {p: v for p, v in decls if p.startswith("--")}


def _var_resolves(name: str, customs: dict[str, str], allowed: frozenset[str],
                  depth: int = 0) -> bool:
    """Does `var(--name)` land on a design token? One level of the surface's
    own indirection is followed (`--card-bg: var(--raised)` then
    `background: var(--card-bg)`), because refusing that would be refusing
    ordinary CSS for no safety gain. A custom property holding a literal
    reads as resolved here — the literal itself is refused where it is
    written, and reporting it twice helps nobody."""
    if name in allowed:
        return True
    if depth > 4 or name not in customs:
        return False
    value = customs[name]
    refs = _VAR_FUNC.findall(value)
    if not refs:
        return True
    return all(_var_resolves(r, customs, allowed, depth + 1) for r in refs)


def _check_css(css: str, where: str, out: list[Refusal], *,
               inline: bool = False, policy: Policy = SURFACE) -> None:
    """Every CSS rule, over either a stylesheet or one inline `style`
    attribute. `inline` skips the at-rule checks, which cannot appear there."""
    css = _COMMENT.sub(" ", css or "")
    if not css.strip():
        return

    flat = _normalise_url(css)
    for prefix in ("javascript:", "vbscript:"):
        if prefix in flat:
            out.append(Refusal("script-url", where,
                               f"a {prefix} URL in CSS — a surface runs nothing",
                               prefix))
            break

    if not inline:
        if re.search(r"@import\b", css, re.I):
            out.append(Refusal("external-url", where,
                               "an @import — a surface loads no stylesheet of its "
                               "own; the theme tokens and type roles are injected "
                               "for it", "@import"))
        if not policy.allow_keyframes and re.search(r"@keyframes\b", css, re.I):
            out.append(Refusal("motion", where,
                               "an @keyframes rule — a surface does not animate",
                               "@keyframes"))
        for m in re.finditer(r"@font-face\b[^{]*\{([^{}]*)\}", css, re.I | re.S):
            if _URL_FUNC.search(m.group(1)):
                out.append(Refusal("external-url", where,
                                   "an @font-face loading a font file — the app's "
                                   "font stack is injected for the surface",
                                   "@font-face"))

    for m in _URL_FUNC.finditer(css):
        raw = m.group(1).strip("'\"").strip()
        url = _normalise_url(raw)
        if not url or url.startswith("#"):
            continue                      # a same-document reference paints nothing new
        data_why = _data_url_refusal(url)
        if data_why is not None:
            out.append(Refusal("data-url", where,
                               f"a url() in CSS is {data_why}", raw[:60]))
        elif not url.startswith("data:"):
            out.append(Refusal("external-url", where,
                               f"a url({raw[:40]}) in CSS — a surface fetches "
                               f"nothing; the only image it can carry is an "
                               f"inline data: image", raw[:60]))

    decls = _declaration_list(css) if inline else _declarations(css)
    _check_declarations(decls, where, out, policy)


def _check_declarations(decls: list[tuple[str, str]], where: str,
                        out: list[Refusal], policy: Policy = SURFACE) -> None:
    customs = _custom_properties(decls)
    color_vars = policy.colours()
    role_vars = design_tokens.type_role_vars()
    motion_vars = design_tokens.motion_vars()

    for prop, value in decls:
        bare = _strip_quoted(value)
        words = set(_value_words(bare))

        # -- type: only the six roles exist ---------------------------------
        if prop == "font-size":
            refs = _VAR_FUNC.findall(bare)
            ok = (words == {"inherit"}
                  or (refs and all(r in role_vars for r in refs)))
            if not ok:
                out.append(Refusal("font-size", where,
                                   f"font-size: {value[:40]} — text is sized by "
                                   f"the role it plays, and the six roles "
                                   f"({', '.join(design_tokens.type_roles())}) are "
                                   f"the only sizes that exist", value[:60]))
        elif prop == "font" and (_LENGTH.search(bare) or words & _FONT_SIZE_KEYWORDS):
            out.append(Refusal("font-size", where,
                               f"font: {value[:40]} — the shorthand carries a font "
                               f"size, and text is sized by the role it plays",
                               value[:60]))

        # -- motion: no animation, and no untokened number ------------------
        # A transition or an animation is refused outright, token or not —
        # that is what SU-4's "no animations" means, and a surface with only
        # token durations is still a surface that moves. What the token list
        # buys is everywhere else: a `var(--dur-…)`/`var(--ease-…)` is the
        # only way a time or a curve may be written at all, and the scan
        # below runs on the value with every `var()` removed, so a token
        # never trips it and a literal always does.
        if (prop.startswith("transition") or prop.startswith("animation")) \
                and policy.motion is not None:
            policy.motion(prop, value, where, out)
        elif prop.startswith("transition") or prop.startswith("animation"):
            out.append(Refusal("motion", where,
                               f"{prop}: {value[:40]} — a surface does not animate "
                               f"(SU-4)", value[:60]))
        else:
            outside_vars = _VAR_CALL.sub(" ", bare)
            invented = [r for r in _VAR_FUNC.findall(bare)
                        if (r.startswith("--dur-") or r.startswith("--ease-"))
                        and r not in motion_vars]
            if invented:
                out.append(Refusal("motion", where,
                                   f"{prop}: var({invented[0]}) names a motion "
                                   f"variable that index.css does not define",
                                   invented[0]))
            elif _TIME.search(outside_vars):
                out.append(Refusal("motion", where,
                                   f"{prop}: {value[:40]} — a duration that is not "
                                   f"one of the app's motion tokens", value[:60]))
            elif _EASING_FUNCS.search(outside_vars) or (words & _EASING_WORDS):
                out.append(Refusal("motion", where,
                                   f"{prop}: {value[:40]} — an easing that is not "
                                   f"one of the app's motion tokens", value[:60]))

        # -- colour: tokens only -------------------------------------------
        literal = _literal_colours(value)
        if prop in _NAMED_COLOR_EXEMPT:
            literal = [c for c in literal if c not in NAMED_COLORS]
        if literal:
            out.append(Refusal("colour", where,
                               f"{prop}: {value[:40]} sets {literal[0]} directly — "
                               f"the palette is the app's theme tokens, and a raw "
                               f"colour renders right in one theme and can be "
                               f"unreadable in another", value[:60]))
        elif _is_color_prop(prop):
            # only shorthands that mix a length with a colour; a bare
            # `color: var(--space-xs)` still reads as an off-palette colour
            lengths = (design_tokens.non_colour_vars()
                       if prop.startswith(("border", "outline")) else frozenset())
            for ref in _VAR_FUNC.findall(bare):
                if ref in lengths:
                    continue        # `border-left: var(--space-2xs) solid …`
                if not _var_resolves(ref, customs, color_vars):
                    out.append(Refusal("colour", where,
                                       f"{prop}: var({ref}) names a variable that "
                                       f"is not a design token — the palette is "
                                       f"the app's own tokens", ref))
                    break


# ── HTML, at the raw level ───────────────────────────────────────────────

_TAG_INTERIOR = re.compile(r"<[a-zA-Z/!?][^>]*>?", re.S)
_RAW_SCRIPT = re.compile(r"<\s*/?\s*script\b", re.I)
_RAW_FORBIDDEN = re.compile(
    r"<\s*/?\s*(" + "|".join(FORBIDDEN_ELEMENTS) + r")\b", re.I)
_RAW_HANDLER = re.compile(r"[\s\"'/]on[a-zA-Z][-\w]*\s*=", re.I)


def _check_html(template: str, out: list[Refusal],
                policy: Policy = SURFACE) -> _Scanner:
    """The parser pass plus a raw pass over tag interiors. The raw pass is
    not redundant: `HTMLParser` is lenient in its own way, and markup a
    browser recovers into a `<script>` may tokenise here as something
    harmless. For rules this severe the cheap second look is worth it."""
    scanner = _Scanner(policy)
    try:
        scanner.feed(template)
        scanner.close()
    except Exception:                       # a parser that gives up mid-document
        pass                                # still leaves the raw pass below
    out.extend(scanner.refusals)

    raw: list[Refusal] = []
    if _RAW_SCRIPT.search(template):
        raw.append(Refusal("script", "template",
                           "a <script> element — a surface runs nothing", "<script>"))
    for m in _RAW_FORBIDDEN.finditer(template):
        raw.append(Refusal("forbidden-element", "template",
                           f"a <{m.group(1).lower()}> element — a surface draws and "
                           f"nothing else", m.group(0)))
    for interior in _TAG_INTERIOR.findall(template):
        for m in _RAW_HANDLER.finditer(interior):
            attr = m.group(0).strip().lstrip("\"'/").strip()
            raw.append(Refusal("event-handler", "template",
                               f"an {attr.rstrip('= ')} handler attribute — a "
                               f"surface runs nothing", attr))
        flat = _normalise_url(interior)
        for prefix in ("javascript:", "vbscript:"):
            if prefix in flat:
                raw.append(Refusal("script-url", "template",
                                   f"a {prefix} URL in markup — a surface runs "
                                   f"nothing", prefix))
                break

    # The raw pass exists to catch what the parser tokenised differently, so
    # a rule the parser already reported here is not reported a second time
    # in vaguer words. Same refusal, two detectors, one sentence.
    already = {r.rule for r in scanner.refusals}
    out.extend(r for r in raw if r.rule not in already)
    return scanner


# ── the public gate ──────────────────────────────────────────────────────

def check(template: str, styles: str) -> list[Refusal]:
    """Every reason this surface may not be saved, in the order found and
    deduplicated. An empty list means it saves.

    Blocking only. Nothing here is advisory — the advisory tier is
    `problems()`.
    """
    return scan(template, styles)


def scan(template: str, styles: str = "", policy: Policy = SURFACE) -> list[Refusal]:
    """`check()` under a given policy — the one scanner, shared by surfaces
    (the default policy) and scratchpad pages (`vori/pages/check.py`)."""
    out: list[Refusal] = []
    scanner = _check_html(template or "", out, policy)

    for block in scanner.style_blocks:
        _check_css(block, "template", out, policy=policy)
    for style_attr in scanner.inline_styles:
        _check_css(style_attr, "template", out, inline=True, policy=policy)
    _check_css(styles or "", "styles", out, policy=policy)

    seen: set[tuple[str, str, str]] = set()
    unique: list[Refusal] = []
    for r in out:
        key = (r.rule, r.where, r.message)
        if key in seen:
            continue
        seen.add(key)
        unique.append(r)
    return unique


# ── the non-blocking tier ────────────────────────────────────────────────

_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}", re.S)
_FOR_TAG = re.compile(r"\{%\s*for\s+([\w, ]+?)\s+in\s+", re.I)
_LOOP_ALIAS = re.compile(r"data-vori-as\s*=\s*[\"']([\w]+)[\"']", re.I)
_DATA_PATH_ATTR = re.compile(
    r"data-vori-(?:each|when|empty)\s*=\s*[\"']([^\"']+)[\"']", re.I)
_TAGS = re.compile(r"<[^>]*>", re.S)

#: `inputs` type name → what a sample value for it must be. A type this map
#: does not know is not checked, because a new type is task 20's business.
_SAMPLE_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "text": (str,), "date": (str,), "url": (str,),
    "number": (int, float), "integer": (int,), "int": (int,),
    "boolean": (bool,), "bool": (bool,),
    "array": (list,), "list": (list,),
    "object": (dict,), "map": (dict,),
}


def problems(surface_def: dict[str, Any]) -> list[str]:
    """What is unhelpful about this surface, in plain sentences. **None of
    these block a save** — they keep it out of the router until they clear,
    which is the posture a surface with problems already has.

    A refusal is something wrong on the screen or unsafe; a problem is
    something that would be unhelpful (design §3.6.5).
    """
    found: list[str] = []
    template = str(surface_def.get("template") or "")
    inputs = surface_def.get("inputs")
    inputs = inputs if isinstance(inputs, dict) else {}
    sample = surface_def.get("sample")
    sample = sample if isinstance(sample, dict) else {}

    if not str(surface_def.get("use_when") or "").strip():
        found.append("no use-when: nothing can tell when to reach for this surface")

    found.extend(_undeclared_placeholders(template, inputs))
    found.extend(_sample_problems(inputs, sample))

    visible = _TAGS.sub(" ", _PLACEHOLDER.sub(" ", template)).strip()
    has_mark = re.search(r"<\s*(img|svg|hr|canvas|picture)\b", template, re.I)
    if not visible and not has_mark and not _PLACEHOLDER.search(template):
        found.append("the template renders to nothing: it has no text and no "
                     "content of its own")
    return found


def _undeclared_placeholders(template: str, inputs: dict[str, Any]) -> list[str]:
    """A placeholder naming a path `inputs` does not declare. Loop aliases
    (`data-vori-as`, `{% for x in … %}`) are names the template introduces
    itself, so they are not undeclared."""
    aliases = set(_LOOP_ALIAS.findall(template))
    for group in _FOR_TAG.findall(template):
        aliases.update(part.strip() for part in group.split(",") if part.strip())

    referenced: list[str] = []
    for expr in _PLACEHOLDER.findall(template):
        referenced.append(expr)
    referenced.extend(_DATA_PATH_ATTR.findall(template))

    found: list[str] = []
    seen: set[str] = set()
    for expr in referenced:
        root = re.match(r"\s*([A-Za-z_][\w]*)", expr.split("|")[0])
        if not root:
            continue
        name = root.group(1)
        if name in aliases or name in inputs or name in seen:
            continue
        if name in ("true", "false", "none", "not", "loop"):
            continue
        seen.add(name)
        found.append(f"the template uses {{{{ {name} }}}} but inputs does not "
                     f"declare {name}")
    return found


def _sample_problems(inputs: dict[str, Any], sample: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for name, spec in inputs.items():
        if not isinstance(spec, dict):
            continue
        if name not in sample:
            if spec.get("required"):
                found.append(f"the sample has no {name}, which inputs declares "
                             f"as required")
            continue
        wanted = _SAMPLE_TYPES.get(str(spec.get("type") or "").lower())
        if wanted is None:
            continue
        value = sample[name]
        if isinstance(value, bool) and wanted != (bool,):
            found.append(f"the sample's {name} is a boolean, but inputs declares "
                         f"it a {spec.get('type')}")
        elif not isinstance(value, wanted):
            found.append(f"the sample's {name} is a "
                         f"{type(value).__name__}, but inputs declares it a "
                         f"{spec.get('type')}")
    return found
