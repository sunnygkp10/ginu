"""`taskctl page guide [voice|build]` and `page new <template>` (htmlpad
design §6.7, task 1.11).

The guide is `seed/guide.md`, shipped in the package and read once, the
way `vori/help.py` reads the help file: two `## ` sections, `voice` (for
Ginu: when to use a page, how to schedule one, how to walk it) and `build`
(for the team member who writes it). Sections and templates resolve only
against what the package holds; anything else is refused by name, and no
name ever becomes a path.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

SEED = Path(__file__).resolve().parent / "seed"
GUIDE = SEED / "guide.md"
#: template name → file in `seed/`. A closed table, never a path join.
TEMPLATES = {"code-review": "code-review.html"}


class GuideRefusal(LookupError):
    pass


@lru_cache(maxsize=1)
def sections() -> dict[str, str]:
    text = GUIDE.read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for m in re.finditer(r"^## (\S+)\n(.*?)(?=^## |\Z)", text, re.S | re.M):
        out[m.group(1)] = m.group(2).strip() + "\n"
    return out


def guide(section: str | None = None) -> str:
    secs = sections()
    if section is None:
        return "\n".join(f"## {name}\n\n{body}" for name, body in secs.items())
    if section not in secs:
        raise GuideRefusal(f"the page guide has no section {str(section)[:30]!r} — "
                           f"it has {', '.join(secs)}")
    return secs[section]


def template(name: str) -> str:
    if name not in TEMPLATES:
        raise GuideRefusal(f"no page template {str(name)[:30]!r} — "
                           f"there is {', '.join(TEMPLATES)}")
    return (SEED / TEMPLATES[name]).read_text(encoding="utf-8")
