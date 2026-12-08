#!/usr/bin/env python3
"""extensions/17 — `vori/extensions/skill_verbs.py`: Skills lifecycle verbs
(Extensions design §3.2.3, decision 11, implementation task 17
`skillverbs`).

Guards, stated from the point of view of whoever is driving the verb, not
this module's internals:

  - install from a pasted block with no use-when line does not save
    anything; it hands back a proposal, and only a second call carrying an
    accepted `use_when=` actually writes the skill
  - install from a source that already has frontmatter and a use-when
    installs directly, and every foreign frontmatter key (an
    `argument-hint`, a `license`, a nested `metadata` block) survives
    byte-for-byte, the same passthrough guarantee an ordinary edit gives
  - install from a directory brings its resource files along, and they
    reach the CLI-visible copy too, not just the vault
  - export of a skill with resources beside its `SKILL.md` produces a zip
    containing all of them; export of one with none produces plain
    markdown; neither ever carries vori's own `vori:` envelope
  - scan finds a skill sitting in some other repo's `.claude/skills/` and
    reads it, but writes nothing anywhere and leaves the found file
    byte-for-byte untouched
  - adopt copies a scanned skill into the vault, where it becomes an
    ordinary managed skill (indexed, CRUD-able, synced to the CLI) — and
    still never writes back to the repo it came from

Run:  python scripts/test_extensions_skill_verbs.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import index as ext_index  # noqa: E402
from vori.extensions.adapters import claude_skills  # noqa: E402
from vori.extensions.adapters.claude_skills import ClaudeSkills  # noqa: E402
from vori.extensions.skill_verbs import SkillVerbs  # noqa: E402
from vori.extensions.skills import Skills  # noqa: E402
from vori.storage import bootstrap, git  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


#: A found skill exactly the shape a real `.claude/skills/*/SKILL.md`
#: takes, foreign frontmatter and all — the same fixture style
#: `test_extensions_skills_store.py` and `test_extensions_skill_sync.py`
#: use, so passthrough is checked against a realistic file, not a toy one.
FOREIGN_SKILL = """---
name: quick-fix
description: Use when applying a quick, scoped code fix.
argument-hint: "[file or symbol]"
license: MIT
metadata:
  author: claudekit
  version: "1.0.0"
---

# Quick Fix

Steps for a scoped fix.
"""

_PASSTHROUGH_LINES = (
    'argument-hint: "[file or symbol]"\n',
    "license: MIT\n",
    "metadata:\n",
    "  author: claudekit\n",
    '  version: "1.0.0"\n',
)


def main() -> int:
    global FAILED
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        root = Path(tmp) / "claude-skills"
        os.environ[claude_skills.ENV_ROOT] = str(root)

        report = bootstrap.start(skip_lock=True)
        v = report.vault
        adapter = ClaudeSkills(vault=v)
        w = VaultWriter(v, post_commit=[adapter.hook()])
        store = Skills(vault=v, writer=w)
        ext_index.reset()
        store.register()
        verbs = SkillVerbs(store=store)

        # ── install: no use-when proposes, writes nothing ──────────────
        print("install — a pasted block with no use-when proposes instead of saving")
        commits_before = git.log(v.path).count("\x1e")
        paste_no_use_when = "# On-call Helper\n\nDoes a thing when paged.\n"

        r1 = verbs.install(text=paste_no_use_when)
        check("status is proposed, not installed", r1.get("status") == "proposed", str(r1))
        check("a proposed use-when is handed back",
              bool(r1.get("proposed_use_when")), str(r1))
        check("the proposal is drawn from the body, not the heading",
              r1.get("proposed_use_when") == "Does a thing when paged.", str(r1))
        check("nothing was written to the vault",
              store.list_slugs() == [], store.list_slugs())
        check("no commit was made for the proposal",
              git.log(v.path).count("\x1e") == commits_before, "")

        print("install — a second call with the accepted use-when finishes it")
        r2 = verbs.install(text=paste_no_use_when, use_when=r1["proposed_use_when"])
        check("status is installed", r2.get("status") == "installed", str(r2))
        slug1 = r2["slug"]
        check("slug derived from the heading", slug1 == "on-call-helper", slug1)
        parsed1 = store.get(slug1)
        check("the accepted text is the saved use-when",
              parsed1 is not None
              and parsed1.native.get("description") == "Does a thing when paged.")
        check("the body is verbatim",
              parsed1 is not None and "Does a thing when paged." in parsed1.body)
        check("it is a real vault commit now",
              git.log(v.path).count("\x1e") == commits_before + 1, "")

        # ── install: already has a use-when installs directly, verbatim ─
        print("install — a source with a use-when installs directly, passthrough intact")
        r3 = verbs.install(text=FOREIGN_SKILL)
        check("status is installed on the first call", r3.get("status") == "installed", str(r3))
        slug2 = r3["slug"]
        check("slug derived from the native name", slug2 == "quick-fix", slug2)
        raw_text = v.read(f"extensions/skills/{slug2}/SKILL.md")
        for line in _PASSTHROUGH_LINES:
            check(f"{line.strip()!r} survives byte-for-byte", line in raw_text, raw_text)
        check("the original description is unchanged, not re-proposed",
              "Use when applying a quick, scoped code fix." in raw_text, raw_text)
        check("the vault write carries a fresh vori: envelope",
              "vori:" in raw_text and f"slug: {slug2}" in raw_text, raw_text)

        # ── install: from a directory, resources come along ────────────
        print("install — a directory source brings its resources along")
        src_dir = Path(tmp) / "source-skill"
        (src_dir / "scripts").mkdir(parents=True)
        (src_dir / "SKILL.md").write_text(
            "---\nname: escalate\ndescription: Use to escalate a live incident.\n---\n\n"
            "# Escalate\n\nRun the script.\n")
        (src_dir / "scripts" / "page.sh").write_text("#!/bin/sh\necho page\n")

        r4 = verbs.install(path=src_dir)
        check("directory install writes directly (use-when was present)",
              r4.get("status") == "installed", str(r4))
        slug3 = r4["slug"]
        check("resource file reached the vault",
              v.exists(f"extensions/skills/{slug3}/scripts/page.sh"))
        check("resource file content is verbatim",
              v.read(f"extensions/skills/{slug3}/scripts/page.sh")
              == "#!/bin/sh\necho page\n")
        check("resource file reached the CLI-visible copy too",
              (root / slug3 / "scripts" / "page.sh").read_text() == "#!/bin/sh\necho page\n")
        check("the original source directory is untouched",
              (src_dir / "SKILL.md").read_text().startswith("---\nname: escalate"))

        # ── install: from a URL, via an injected fetcher ────────────────
        print("install — a URL source, fetched through an injected door")
        fetched_urls: list[str] = []

        def fake_fetch(url: str) -> str:
            fetched_urls.append(url)
            return ("---\nname: from-url\ndescription: Use after fetching from a URL.\n"
                    "---\n\n# From URL\n\nBody from the web.\n")

        verbs_with_fetch = SkillVerbs(store=store, fetch_url=fake_fetch)
        r5 = verbs_with_fetch.install(url="https://example.invalid/skill.md")
        check("the injected fetcher was called with the given URL",
              fetched_urls == ["https://example.invalid/skill.md"], fetched_urls)
        check("the fetched skill was installed", r5.get("status") == "installed", str(r5))
        slug4 = r5["slug"]
        check("body from the fetch is verbatim",
              "Body from the web." in store.get(slug4).body)

        # ── export ───────────────────────────────────────────────────────
        print("export — plain markdown when there are no resources")
        name_plain, bytes_plain = verbs.export(slug2)  # quick-fix, no resources
        check("filename is .md", name_plain == f"{slug2}.md", name_plain)
        text_plain = bytes_plain.decode("utf-8")
        check("native description is present",
              "Use when applying a quick, scoped code fix." in text_plain, text_plain)
        check("vori's envelope never appears in an export",
              "vori:" not in text_plain, text_plain)
        for line in _PASSTHROUGH_LINES:
            check(f"export carries {line.strip()!r} too", line in text_plain, text_plain)

        print("export — a zip when resource files sit beside SKILL.md")
        name_zip, bytes_zip = verbs.export(slug3)  # escalate, has scripts/page.sh
        check("filename is .zip", name_zip == f"{slug3}.zip", name_zip)
        with zipfile.ZipFile(BytesIO(bytes_zip)) as zf:
            names = sorted(zf.namelist())
            check("zip contains SKILL.md", f"{slug3}/SKILL.md" in names, names)
            check("zip contains the resource script",
                  f"{slug3}/scripts/page.sh" in names, names)
            check("zip's SKILL.md has no vori: block either",
                  "vori:" not in zf.read(f"{slug3}/SKILL.md").decode("utf-8"))
            check("zip's resource file is byte-identical",
                  zf.read(f"{slug3}/scripts/page.sh").decode("utf-8")
                  == "#!/bin/sh\necho page\n")

        check("export of a nonexistent skill is a clean miss",
              verbs.export("does-not-exist") is None)

        # ── scan — list and read, never write ───────────────────────────
        print("scan — finds a repo skill, reads it, writes nowhere")
        repo = Path(tmp) / "some-repo"
        found_dir = repo / ".claude" / "skills" / "found-skill"
        found_dir.mkdir(parents=True)
        found_md = found_dir / "SKILL.md"
        found_md.write_text(
            "---\nname: Found Skill\ndescription: Use when it was found in a repo.\n"
            "---\n\n# Found Skill\n\nBody.\n")
        (found_dir / "notes.md").write_text("a resource\n")

        before_scan_bytes = found_md.read_bytes()
        commits_before_scan = git.log(v.path).count("\x1e")
        slugs_before_scan = store.list_slugs()

        results = verbs.scan([repo, Path(tmp) / "no-such-repo"])
        check("scan finds exactly the one skill", len(results) == 1, results)
        row = results[0] if results else {}
        check("scan reports the right slug", row.get("slug") == "found-skill", row)
        check("scan reports the native name", row.get("name") == "Found Skill", row)
        check("scan reports the use-when",
              row.get("use_when") == "Use when it was found in a repo.", row)
        check("scan names which repo it came from", row.get("repo") == str(repo), row)

        check("scan wrote nothing to the vault",
              store.list_slugs() == slugs_before_scan, store.list_slugs())
        check("scan made no commit",
              git.log(v.path).count("\x1e") == commits_before_scan, "")
        check("the found file is byte-for-byte untouched by scan",
              found_md.read_bytes() == before_scan_bytes)

        check("a root with no .claude/skills is skipped cleanly, not an error",
              verbs.scan([Path(tmp) / "no-such-repo"]) == [])

        # ── adopt — copies in, never edits the source, decision 11 ──────
        print("adopt — copies the found skill into the vault as a normal one")
        r6 = verbs.adopt(repo=repo, slug="found-skill")
        check("adopt reports success", r6[0] is True, r6)
        adopted_slug = r6[1]

        check("the adopted skill is now in the vault store",
              adopted_slug in store.list_slugs(), store.list_slugs())
        adopted = store.get(adopted_slug)
        check("its use-when matches the source, verbatim",
              adopted is not None
              and adopted.native.get("description") == "Use when it was found in a repo.")
        check("its body matches the source, verbatim",
              adopted is not None and "Body." in adopted.body)
        check("its resource file came along too",
              v.exists(f"extensions/skills/{adopted_slug}/notes.md")
              and v.read(f"extensions/skills/{adopted_slug}/notes.md") == "a resource\n")

        print("adopted skill is ordinary — indexed and synced like any managed skill")
        rows = ext_index.list("skill")
        check("adopt's row shows up in the shared index",
              any(row["slug"] == adopted_slug for row in rows), rows)
        check("the CLI-visible copy exists after adopt",
              (root / adopted_slug / "SKILL.md").is_file())
        ok, _ = store.disable(adopted_slug)
        check("an adopted skill responds to ordinary CRUD (disable)", ok)
        check("disabling it takes it off the CLI's search path",
              not (root / adopted_slug).exists())
        store.enable(adopted_slug)

        print("adopt never writes back to the source repo")
        check("the source SKILL.md is still there, byte-for-byte",
              found_md.read_bytes() == before_scan_bytes)
        check("the source repo has no vori: block written into it",
              "vori:" not in found_md.read_text())

        check("adopting a skill that doesn't exist is a clean miss",
              verbs.adopt(repo=repo, slug="nope") == (False, "no skill 'nope' found under "
                                                        f"{repo / '.claude' / 'skills' / 'nope'}"))

        # ── the plain CRUD doors are thin, working delegations ──────────
        print("create/edit/enable/disable/list/show/delete — thin doors onto the store")
        ok, cslug = verbs.create(name="Smoke Test Skill", use_when="Reach for this in a smoke test.")
        check("create delegates to the store", ok, cslug)
        rows = verbs.list()
        check("list() surfaces the created skill",
              any(r["slug"] == cslug and r["use_when"] == "Reach for this in a smoke test."
                  for r in rows), rows)
        shown = verbs.show(cslug)
        check("show() returns the skill's shape",
              shown is not None and shown["slug"] == cslug
              and shown["use_when"] == "Reach for this in a smoke test.", shown)
        check("show() of a missing slug is a clean None", verbs.show("nope-nope") is None)
        ok, _ = verbs.edit(cslug, use_when="A different use-when now.")
        check("edit delegates to the store's update",
              ok and store.get(cslug).native.get("description") == "A different use-when now.")
        ok, _ = verbs.disable(cslug)
        check("disable delegates", ok and store.get(cslug).vori.get("enabled") is False)
        ok, _ = verbs.enable(cslug)
        check("enable delegates", ok and store.get(cslug).vori.get("enabled") is True)
        ok, _ = verbs.delete(cslug)
        check("delete delegates", ok and store.get(cslug) is None)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
