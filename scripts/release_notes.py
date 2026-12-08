#!/usr/bin/env python3
"""The verbatim lift out of `CHANGELOG.md` (design §6, FR-12, FR-13).

One string, two destinations. The release command calls `lift()` once and
puts the result in both `releases[].notes` (the manifest the app reads) and
`/releases/<version>/notes.md` (the file a person with `curl` reads), so
neither renderer can show something the other does not.

"Verbatim" is meant literally and is testable: the string this module
returns is a **contiguous substring of `CHANGELOG.md`**. Nothing inside a
section body is rewritten, reflowed, re-wrapped or re-escaped. The only
liberty taken is trimming the blank lines that sit between the heading and
the first line of prose, and between the last line and the next heading —
those belong to the file's layout, not to the notes, and keeping them would
put leading and trailing newlines into a JSON string for no reader's
benefit. `assert lift(...) in changelog_text` holds either way.

The empty-notes refusal (FR-13) lives here because this is the one place
that knows what a body is. It runs twice in a release by design: once in
preflight, before forty minutes of notarisation is spent, and again in the
hygiene gate (`scripts/release_gate.py` check 9) on the manifest about to
be published — so a hand-edited manifest cannot route around the first.

    python3 scripts/release_notes.py 0.2.0            # print the lift
    python3 scripts/release_notes.py --list           # every version found
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = REPO_ROOT / "CHANGELOG.md"

#: `## [0.2.0] — 2026-09-22`, `## [0.2.0] - 2026-09-22`, `## [Unreleased]`.
#: Anchored at the start of a line so the same text quoted inside prose or a
#: list item is not mistaken for a heading.
_HEADING_RE = re.compile(
    r"^##\s+\[(?P<name>[^\]]+)\]\s*(?:[-–—]\s*(?P<date>\S+))?\s*$", re.M)
#: Any level-2 heading at all — a section ends at the next one of these,
#: whether or not it is a version.
_ANY_H2_RE = re.compile(r"^##\s", re.M)
#: A fenced code block. `## [0.9.0]` inside an example fence is an example,
#: not a release.
_FENCE_RE = re.compile(r"^(?P<fence>```+|~~~+).*?^(?P=fence)\s*$", re.M | re.S)

#: Keep a Changelog 1.1.0's six, in its order.
CATEGORIES = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")

UNRELEASED = "Unreleased"

_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$")


class NotesRefused(RuntimeError):
    """The changelog cannot produce notes for this version, and why.

    Raised rather than returned because every caller's correct response is
    the same: refuse the release, in words, naming the version.
    """


@dataclasses.dataclass(frozen=True)
class Section:
    """One `## [...]` section of the changelog."""

    name: str                 #: `"0.2.0"` or `"Unreleased"`
    date: str | None          #: the ISO date on the heading, if any
    body: str                 #: verbatim, minus the heading line
    heading_line: int         #: 1-indexed, for naming a file:line in a refusal

    @property
    def is_version(self) -> bool:
        return is_semver(self.name)


def is_semver(value: str) -> bool:
    return bool(_SEMVER_RE.match(value))


def semver_key(value: str) -> tuple:
    """Sortable, precedence-correct for the shapes we ship.

    Release > pre-release of the same core version, and pre-release
    identifiers compare the way SemVer §11 says. Build metadata is ignored,
    which is also what SemVer says.
    """
    m = _SEMVER_RE.match(value)
    if m is None:
        raise ValueError(f"not a SemVer version: {value!r}")
    major, minor, patch, pre, _build = m.groups()
    core = (int(major), int(minor), int(patch))
    if pre is None:
        return core + (1, ())
    parts: list[tuple] = []
    for ident in pre.split("."):
        if ident.isdigit():
            parts.append((0, int(ident), ""))
        else:
            parts.append((1, 0, ident))
    return core + (0, tuple(parts))


def _blank_fences(text: str) -> str:
    """Same length, same line numbers, fenced content replaced by spaces."""
    out = list(text)
    for m in _FENCE_RE.finditer(text):
        for i in range(m.start(), m.end()):
            if out[i] != "\n":
                out[i] = " "
    return "".join(out)


def parse(text: str) -> list[Section]:
    """Every `## [...]` section, in file order."""
    scannable = _blank_fences(text)
    headings = list(_HEADING_RE.finditer(scannable))
    sections: list[Section] = []

    for i, m in enumerate(headings):
        body_start = m.end()
        if body_start < len(text) and text[body_start] == "\n":
            body_start += 1
        # The section ends at the next level-2 heading of any kind, not just
        # the next version — otherwise a prose section between two releases
        # would be swallowed into the release above it.
        next_h2 = _ANY_H2_RE.search(scannable, body_start)
        body_end = next_h2.start() if next_h2 else len(text)
        raw = text[body_start:body_end]
        # Only the surrounding blank lines go; see the module docstring.
        body = raw.strip("\n")
        sections.append(Section(
            name=m.group("name").strip(),
            date=(m.group("date") or "").strip() or None,
            body=body,
            heading_line=text.count("\n", 0, m.start()) + 1,
        ))
    return sections


def is_empty_notes(body: str) -> bool:
    """FR-13's definition: empty once headings and whitespace are stripped.

    A section carrying nothing but `### Fixed` with no bullets under it says
    as little to a user as one carrying nothing at all, so both refuse.
    Horizontal rules and list markers with no text count as nothing too.
    """
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        if set(stripped) <= set("-–—*_= \t"):  # `---`, `***`, a bare bullet
            continue
        return False
    return True


# -- what's-new tour tags ------------------
#
# A user-visible bullet under Added or Changed ends with an HTML comment
# naming what a what's-new tour should point at:
#
#     - The Profile page shows your usage over 30 days. <!-- tour: profile -->
#     - The rail's avatar is round now. <!-- tour: anchor=avatar-rail -->
#     - Faster startup. <!-- tour: none -->
#
# A comment, because it renders as nothing in Settings → Updates and the
# section stays a contiguous substring of this file — the verbatim-lift
# rule above holds untouched. Fixed and Security are never tagged.

#: The categories a tag is required in — what a person would want shown.
TOURED_CATEGORIES = ("Added", "Changed")

_TOUR_TAG_RE = re.compile(r"<!--\s*tour:\s*(?P<tag>[^>]*?)\s*-->")
_CATEGORY_RE = re.compile(r"^###\s+(?P<name>\S.*?)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(?P<text>.*)$")


@dataclasses.dataclass(frozen=True)
class TourBullet:
    """One Added/Changed bullet, its words without the tag, and the tag."""

    category: str
    text: str                 #: the bullet, continuation lines joined
    tag: str | None           #: `none`, a surface key, `anchor=<name>`, or None
    line: int                 #: 1-indexed within the section body

    @property
    def target(self) -> dict | None:
        """`{surface}` / `{anchor}` for a tour, None for `none` or untagged."""
        if not self.tag or self.tag == "none":
            return None
        if self.tag.startswith("anchor="):
            return {"anchor": self.tag.split("=", 1)[1].strip()}
        return {"surface": self.tag}


def tour_bullets(body: str) -> list[TourBullet]:
    """Every bullet under `### Added` / `### Changed` in one section body.

    A bullet runs until the next bullet, the next heading or a blank line,
    so a wrapped bullet (0.2.0's are) is one bullet, not three."""
    out: list[TourBullet] = []
    category = ""
    cur: list[str] = []
    start = 0

    def flush() -> None:
        if not cur or category not in TOURED_CATEGORIES:
            cur.clear()
            return
        joined = " ".join(x.strip() for x in cur)
        m = _TOUR_TAG_RE.search(joined)
        tag = m.group("tag").strip().lower() if m else None
        text = _TOUR_TAG_RE.sub("", joined).strip()
        out.append(TourBullet(category, text, tag or None, start))
        cur.clear()

    for i, line in enumerate(_blank_fences(body).splitlines(), start=1):
        raw = body.splitlines()[i - 1]
        heading = _CATEGORY_RE.match(line.strip())
        if heading:
            flush()
            category = heading.group("name")
            continue
        bullet = _BULLET_RE.match(line)
        if bullet:
            flush()
            cur.append(bullet.group("text"))
            start = i
            continue
        if not line.strip():
            flush()
            continue
        if cur:
            cur.append(raw)
    flush()
    return out


def untagged_bullets(body: str) -> list[TourBullet]:
    """Added/Changed bullets with neither a tour target nor `none`."""
    return [b for b in tour_bullets(body) if b.tag is None]


def find(text: str, version: str) -> Section:
    """The section for `version`, or a refusal naming what is wrong."""
    for section in parse(text):
        if section.name == version:
            return section
    known = [s.name for s in parse(text) if s.is_version]
    raise NotesRefused(
        f"CHANGELOG.md has no `## [{version}]` section. "
        f"Add one — rename `## [{UNRELEASED}]` to `## [{version}] — "
        f"{dt.date.today().isoformat()}` and open a fresh Unreleased above it."
        + (f" Versions currently in the file: {', '.join(known)}." if known
           else " The file has no released versions yet."))


def lift(version: str, path: Path | None = None) -> str:
    """The release notes for `version`, byte-for-byte out of the changelog.

    Refuses — never returns a placeholder, never returns the empty string —
    if the section is missing, undated, or empty once stripped.
    """
    path = path or CHANGELOG
    if not path.exists():
        raise NotesRefused(
            f"{path} does not exist. Release notes are lifted from it "
            f"verbatim (design §6); there is nowhere else to get them.")
    text = path.read_text(encoding="utf-8")
    section = find(text, version)

    if section.name == UNRELEASED:
        raise NotesRefused(
            "refusing to ship `## [Unreleased]` as a version's notes. "
            f"Rename that heading to `## [{version}] — "
            f"{dt.date.today().isoformat()}` first.")

    if is_empty_notes(section.body):
        raise NotesRefused(
            f"{path.name}:{section.heading_line}: the notes for {version} are "
            f"empty once headings and whitespace are stripped. A release with "
            f"nothing to say about itself is refused (FR-13) — write what "
            f"changed, what was fixed, and what the user has to do.")

    if section.date is None:
        raise NotesRefused(
            f"{path.name}:{section.heading_line}: the heading for {version} "
            f"carries no date. Write `## [{version}] — "
            f"{dt.date.today().isoformat()}`; the release page orders by it.")
    try:
        dt.date.fromisoformat(section.date)
    except ValueError:
        raise NotesRefused(
            f"{path.name}:{section.heading_line}: {section.date!r} is not an "
            f"ISO date. Write `## [{version}] — "
            f"{dt.date.today().isoformat()}`.") from None

    return section.body


def released_versions(path: Path | None = None) -> list[str]:
    """Every version in the changelog, newest first by SemVer precedence."""
    path = path or CHANGELOG
    if not path.exists():
        return []
    names = [s.name for s in parse(path.read_text(encoding="utf-8"))
             if s.is_version]
    return sorted(names, key=semver_key, reverse=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Lift a version's release notes out of CHANGELOG.md.")
    parser.add_argument("version", nargs="?", help="e.g. 0.2.0")
    parser.add_argument("--changelog", type=Path, default=CHANGELOG)
    parser.add_argument("--list", action="store_true",
                        help="print every version the changelog carries")
    args = parser.parse_args(argv)

    if args.list:
        for name in released_versions(args.changelog):
            print(name)
        return 0
    if not args.version:
        parser.error("a version is required unless --list is given")

    try:
        sys.stdout.write(lift(args.version, args.changelog) + "\n")
    except NotesRefused as exc:
        print(f"release notes refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
