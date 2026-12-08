"""The app's design-token vocabulary, read — never restated.

One list, defined once, used three ways (Extensions design §3.6.5.1). The
definitions live where they always have:

  - colours and type roles: `vori-web/tailwind.config.ts`
  - durations and easings:  `vori-web/src/index.css`

`vori-web/scripts/design-tokens.mjs` is the single extraction over those two
files. `lint-colors.mjs` and `lint-type.mjs` import it directly; this module
is the third consumer, and it reads the JSON that script emits
(`vori-web/design-tokens.json`) rather than parsing TypeScript from Python.

That is deliberate. A second parser in a second language is exactly the
duplicated list this rule exists to prevent, and shelling out to node on
every surface save would make the save-time check depend on the frontend
toolchain being installed. The one weakness left is a stale JSON, and it is
closed from both ends: `pnpm lint` runs `design-tokens.mjs --check`, and
`scripts/test_extensions_surface_check.py` re-reads `tailwind.config.ts` and
`index.css` itself and asserts the checker's live refusals agree with them.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

#: Relative to the repository root.
JSON_REL = "vori-web/design-tokens.json"

REGENERATE = "node vori-web/scripts/design-tokens.mjs"


class TokensUnavailable(RuntimeError):
    """The generated token file is missing or unreadable. Never swallowed
    into an empty palette: an empty allow-list would refuse every surface
    ever written, which reads to a user as "colours are broken" rather than
    "the token file is missing"."""


def _json_path() -> Path:
    """Walk up from this file for the repo checkout holding the emitted
    token list. `vori/extensions/` → repo root is two levels, but the walk
    tolerates the package being vendored a level deeper."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / JSON_REL
        if candidate.is_file():
            return candidate
    raise TokensUnavailable(
        f"{JSON_REL} not found above {here} — generate it with `{REGENERATE}`")


@lru_cache(maxsize=1)
def _raw() -> dict[str, Any]:
    path = _json_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise TokensUnavailable(
            f"{path} could not be read ({e}) — regenerate it with `{REGENERATE}`") from e
    for key in ("colors", "typeRoles", "durations", "easings"):
        if not data.get(key):
            raise TokensUnavailable(
                f"{path} has no {key!r} — regenerate it with `{REGENERATE}`")
    return data


def reload() -> None:
    """Drop the cached read. For tests that point at a different checkout;
    nothing in the running app changes these files under itself."""
    _raw.cache_clear()


# ── colours ──────────────────────────────────────────────────────────────

def colors() -> dict[str, str]:
    """Token name → the value `tailwind.config.ts` gives it, e.g.
    `{"fg-muted": "var(--fg-muted)", "transparent": "transparent"}`. Note
    the two that are not the same word: `raised` is `--bg-raised` and
    `hover` is `--bg-hover`, so a surface cannot guess the variable from
    the utility name."""
    return dict(_raw()["colors"])


def color_vars() -> frozenset[str]:
    """The CSS custom properties a surface may name in a colour position —
    `{"--fg", "--fg-muted", …}`. Derived from the values, not the keys:
    `raised` resolves to `--bg-raised`, and it is the variable that crosses
    into the sandboxed document, not the Tailwind utility."""
    out = set()
    for value in _raw()["colors"].values():
        if value.startswith("var(--") and value.endswith(")"):
            out.add(value[4:-1])
    return frozenset(out)


#: Colour keywords that carry no colour of their own — they inherit, or
#: they paint nothing. Allowed everywhere a token is.
COLORLESS_KEYWORDS: frozenset[str] = frozenset({
    "transparent", "currentcolor", "inherit", "initial", "unset", "revert",
    "revert-layer", "none",
})


def doc_color_vars() -> frozenset[str]:
    """`{"--doc-ink", "--doc-heading", …}`: the document colour contract in
    `index.css`, and the ONLY colours a scratchpad page may name (htmlpad
    design). Narrower than `color_vars()` on purpose —
    pages and scratchpad documents read as one system."""
    return frozenset(_raw().get("docColors") or ())


def font_vars() -> frozenset[str]:
    """`{"--font-display", "--font-prose", "--font-label"}`: the document
    faces a page's `font-family` may name."""
    return frozenset(_raw().get("fonts") or ())


def duration_values() -> dict[str, str]:
    """Duration token → its declared value (`{"--dur-enter": "220ms"}`), for
    rules that bound a token's length. Empty for an older token file."""
    return dict(_raw().get("durationValues") or {})


# ── type ─────────────────────────────────────────────────────────────────

def type_roles() -> dict[str, str]:
    """Role name → its size variable: `{"body": "var(--fs-body)", …}`. These
    six are the only text sizes that exist (project rule, and the reason
    `font-size` in any unit is a refusal rather than a warning)."""
    return dict(_raw()["typeRoles"])


def type_role_vars() -> frozenset[str]:
    """`{"--fs-label", "--fs-body", …}` — the only values a `font-size`
    declaration in a surface may hold."""
    out = set()
    for value in _raw()["typeRoles"].values():
        if value.startswith("var(--") and value.endswith(")"):
            out.add(value[4:-1])
    return frozenset(out)


# ── motion ───────────────────────────────────────────────────────────────

def duration_vars() -> frozenset[str]:
    """`{"--dur-enter", "--dur-exit", …}` from `index.css`."""
    return frozenset(_raw()["durations"])


def easing_vars() -> frozenset[str]:
    """`{"--ease-enter", "--ease-move"}` from `index.css`."""
    return frozenset(_raw()["easings"])


def motion_vars() -> frozenset[str]:
    return duration_vars() | easing_vars()


def spacing_vars() -> frozenset[str]:
    """`{"--space-xs", …}` from `index.css`."""
    return frozenset(_raw().get("spacing") or ())


def radius_vars() -> frozenset[str]:
    """`{"--radius-control", "--radius-surface", …}`, read off the radii
    values the way `color_vars()` reads colours."""
    out = set()
    for value in (_raw().get("radii") or {}).values():
        if str(value).startswith("var(--") and str(value).endswith(")"):
            out.add(str(value)[4:-1])
    return frozenset(out)


def non_colour_vars() -> frozenset[str]:
    """Tokens that are lengths, sizes or timings — never a colour. A
    `border-left: var(--space-2xs) solid var(--x)` names one of these in a
    colour property's value without it being a colour reference."""
    return spacing_vars() | radius_vars() | type_role_vars() | motion_vars()


def all_vars() -> frozenset[str]:
    """Every custom property the sandbox preamble injects, so a surface's
    `var()` can be told from a variable that resolves to nothing."""
    return color_vars() | type_role_vars() | motion_vars()
