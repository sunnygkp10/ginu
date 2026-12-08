#!/usr/bin/env python3
"""release_notes.py — the verbatim lift (design §6, tasks.md §5).

Two things are being proven here, and they are the two things FR-12 and
FR-13 actually say:

1. **Verbatim.** What comes out is a contiguous substring of the file that
   went in. Not "equivalent", not "close enough after a strip" — the same
   bytes, so the app and the release page cannot render different text.
2. **The refusal.** A version with nothing said about it is refused by
   name, proven against checked-in fixtures that fail on purpose.

Run:  python3 scripts/test_release_notes.py
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_notes as notes  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "changelog"
REPO_ROOT = Path(__file__).resolve().parent.parent

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refuses(fn, *args) -> str:
    try:
        fn(*args)
    except notes.NotesRefused as exc:
        return str(exc)
    return ""


# ---------------------------------------------------------------------------


def test_parse():
    print("parse")
    text = (FIXTURES / "good.md").read_text()
    sections = notes.parse(text)
    names = [s.name for s in sections]
    check("finds every `## [...]` section, in file order",
          names == ["Unreleased", "0.2.0", "0.1.0"], str(names))
    check("a level-2 heading that is not a bracketed name is not a section",
          "How to write an entry" not in names, str(names))

    unreleased = sections[0]
    check("Unreleased is not a version", not unreleased.is_version)
    check("a section stops at the next h2, version or not",
          "How to write" not in unreleased.body and "0.2.0" not in unreleased.body,
          repr(unreleased.body))

    v020 = sections[1]
    check("reads the em-dash date", v020.date == "2026-09-22", str(v020.date))
    check("reads the hyphen date too", sections[2].date == "2026-09-15", str(sections[2].date))
    check("heading_line points at the heading",
          text.splitlines()[v020.heading_line - 1].startswith("## [0.2.0]"),
          str(v020.heading_line))


def test_fenced_examples_are_not_releases():
    print("fenced code is not a release")
    text = (
        "# Changelog\n\n"
        "## [0.2.0] — 2026-09-22\n\n"
        "Here is how a heading looks:\n\n"
        "```markdown\n"
        "## [9.9.9] — 2999-01-01\n"
        "```\n\n"
        "That example is not a release.\n"
    )
    names = [s.name for s in notes.parse(text)]
    check("a heading inside a fence is ignored", names == ["0.2.0"], str(names))
    check("the fenced text still comes out in the body verbatim",
          "## [9.9.9] — 2999-01-01" in notes.parse(text)[0].body)


def test_tour_tags():
    print("what's-new tour tags")
    body = (
        "### Added\n\n"
        "- The Profile page shows your usage\n"
        "  over 30 days. <!-- tour: profile -->\n"
        "- The avatar is round. <!-- tour: anchor=avatar-rail -->\n"
        "- Faster startup. <!-- tour:none -->\n"
        "- Untagged and visible.\n\n"
        "### Fixed\n\n- A fix. \n\n"
        "### Changed\n\n- Changed thing. <!--tour: Memory-->\n")
    got = notes.tour_bullets(body)
    check("Added and Changed only, Fixed never", [b.category for b in got]
          == ["Added", "Added", "Added", "Added", "Changed"], str(got))
    check("a wrapped bullet is one bullet, its words joined, the tag gone",
          got[0].text == "The Profile page shows your usage over 30 days.", got[0].text)
    check("surface, anchor and none targets",
          got[0].target == {"surface": "profile"}
          and got[1].target == {"anchor": "avatar-rail"}
          and got[2].tag == "none" and got[2].target is None)
    check("tags are case- and space-tolerant", got[4].target == {"surface": "memory"})
    check("untagged bullets are named", [b.text for b in notes.untagged_bullets(body)]
          == ["Untagged and visible."])
    fenced = "### Added\n\n```\n- not a bullet\n```\n"
    check("a fenced example is not a bullet", notes.tour_bullets(fenced) == [])


def test_verbatim():
    print("verbatim")
    path = FIXTURES / "good.md"
    text = path.read_text()
    lifted = notes.lift("0.2.0", path)

    check("the lift is a contiguous substring of the file", lifted in text)
    check("the heading line is not in it", "## [0.2.0]" not in lifted)
    check("the next section is not in it", "0.1.0" not in lifted)
    check("every line of the body survives byte-for-byte", lifted == (
        "### Fixed\n"
        "\n"
        "- The microphone no longer stays open after you close the window.\n"
        "\n"
        "### Changed\n"
        "\n"
        "- Tasks you have already seen stop re-announcing themselves. <!-- tour: tasks -->\n"
        "\n"
        "Nothing to do — your settings, vault and downloaded models are untouched."
    ), repr(lifted))
    check("no leading or trailing blank lines are carried into JSON",
          lifted == lifted.strip("\n"))

    with tempfile.TemporaryDirectory() as td:
        # The one string, written to the second destination. This is the
        # /releases/<version>/notes.md half of design §6.
        notes_md = Path(td) / "notes.md"
        notes_md.write_text(lifted, encoding="utf-8")
        check("what the manifest carries and what notes.md carries are the same bytes",
              notes_md.read_bytes() == lifted.encode("utf-8"))

    last = notes.lift("0.1.0", path)
    check("the last section in the file lifts too", last == "First release.", repr(last))


def test_empty_notes_refusal():
    print("the empty-notes refusal (FR-13)")
    msg = refuses(notes.lift, "0.2.0", FIXTURES / "empty-notes.md")
    check("an empty body refuses", bool(msg))
    check("...naming the version", "0.2.0" in msg, msg)
    check("...and where to look", "empty-notes.md:" in msg, msg)

    msg = refuses(notes.lift, "0.2.0", FIXTURES / "headings-only.md")
    check("headings with nothing under them refuse", bool(msg), msg)
    check("...naming the version", "0.2.0" in msg, msg)

    ok = notes.lift("0.1.0", FIXTURES / "headings-only.md")
    check("a real body in the same file still lifts", ok == "First release.", repr(ok))

    check("is_empty_notes: whitespace", notes.is_empty_notes("   \n\n\t\n"))
    check("is_empty_notes: headings only", notes.is_empty_notes("### Fixed\n\n### Added\n"))
    check("is_empty_notes: a horizontal rule is not content", notes.is_empty_notes("---\n"))
    check("is_empty_notes: a bare bullet is not content", notes.is_empty_notes("-\n-\n"))
    check("is_empty_notes: one sentence is content", not notes.is_empty_notes("It works now.\n"))
    check("is_empty_notes: a bullet with words is content",
          not notes.is_empty_notes("### Fixed\n\n- It works now.\n"))


def test_missing_section_refusal():
    print("the missing-section refusal")
    msg = refuses(notes.lift, "0.3.0", FIXTURES / "good.md")
    check("a version with no section refuses", bool(msg))
    check("...naming the version", "`## [0.3.0]`" in msg, msg)
    check("...and naming the fix", "Unreleased" in msg, msg)
    check("...and listing what the file does have", "0.2.0" in msg and "0.1.0" in msg, msg)

    msg = refuses(notes.lift, "Unreleased", FIXTURES / "good.md")
    check("Unreleased is never shippable as notes", "Unreleased" in msg, msg)

    with tempfile.TemporaryDirectory() as td:
        msg = refuses(notes.lift, "0.2.0", Path(td) / "CHANGELOG.md")
        check("no changelog at all refuses", "does not exist" in msg, msg)


def test_undated_refusal():
    print("the undated-heading refusal")
    msg = refuses(notes.lift, "0.2.0", FIXTURES / "undated.md")
    check("a heading with no date refuses", "no date" in msg, msg)

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "CHANGELOG.md"
        path.write_text("## [0.2.0] — sometime\n\nReal words here.\n")
        msg = refuses(notes.lift, "0.2.0", path)
        check("a heading with a non-ISO date refuses", "not an ISO date" in msg, msg)


def test_semver():
    print("SemVer ordering")
    check("0.2.0 > 0.1.9", notes.semver_key("0.2.0") > notes.semver_key("0.1.9"))
    check("0.10.0 > 0.9.0", notes.semver_key("0.10.0") > notes.semver_key("0.9.0"))
    check("release beats its own pre-release",
          notes.semver_key("1.0.0") > notes.semver_key("1.0.0-rc.1"))
    check("rc.2 > rc.1", notes.semver_key("1.0.0-rc.2") > notes.semver_key("1.0.0-rc.1"))
    check("build metadata is ignored",
          notes.semver_key("1.0.0+abc") == notes.semver_key("1.0.0+def"))
    check("v-prefixed is not SemVer", not notes.is_semver("v1.0.0"))
    check("two components is not SemVer", not notes.is_semver("1.0"))
    check("leading zeroes are not SemVer", not notes.is_semver("01.0.0"))


def test_the_real_changelog():
    print("the repo's own CHANGELOG.md")
    path = REPO_ROOT / "CHANGELOG.md"
    check("exists at the repo root", path.exists())
    text = path.read_text()
    names = [s.name for s in notes.parse(text)]
    check("carries an Unreleased section", notes.UNRELEASED in names, str(names))
    check("names all six Keep a Changelog categories",
          all(f"**{c}**" in text for c in notes.CATEGORIES), str(notes.CATEGORIES))
    for section in notes.parse(text):
        if section.is_version:
            check(f"{section.name} has a date", section.date is not None)
            check(f"{section.name} has a non-empty body",
                  not notes.is_empty_notes(section.body))


def test_cli():
    print("the CLI")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "release_notes.py"),
         "0.2.0", "--changelog", str(FIXTURES / "good.md")],
        capture_output=True, text=True)
    check("prints the lift and exits 0", proc.returncode == 0, proc.stderr)
    check("...verbatim", proc.stdout.rstrip("\n") == notes.lift("0.2.0", FIXTURES / "good.md"))

    proc = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "release_notes.py"),
         "0.2.0", "--changelog", str(FIXTURES / "empty-notes.md")],
        capture_output=True, text=True)
    check("a refusal exits non-zero", proc.returncode == 1)
    check("...and says so on stderr", "refused" in proc.stderr, proc.stderr)

    proc = subprocess.run(
        [sys.executable, str(Path(__file__).parent / "release_notes.py"),
         "--list", "--changelog", str(FIXTURES / "good.md")],
        capture_output=True, text=True)
    check("--list prints versions newest first",
          proc.stdout.split() == ["0.2.0", "0.1.0"], proc.stdout)


def main() -> int:
    test_parse()
    test_fenced_examples_are_not_releases()
    test_tour_tags()
    test_verbatim()
    test_empty_notes_refusal()
    test_missing_section_refusal()
    test_undated_refusal()
    test_semver()
    test_the_real_changelog()
    test_cli()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
