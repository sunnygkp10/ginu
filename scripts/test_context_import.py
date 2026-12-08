"""onboarding 3.5/3.6/3.13 — importing, superseding, reverting.

    python scripts/test_context_import.py

This is the project's acceptance item 5. A fixture home, a scratch
vault, and the whole round trip: import a selection, re-scan and see it
recognised, change a source and see the re-import supersede, revert and
see the superseded note come back. Throughout, the source files are
never touched.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import importer, scan  # noqa: E402
from vori.storage import bootstrap, git, secrets  # noqa: E402
from vori.storage.index import Index  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def fingerprint(root: pathlib.Path) -> dict:
    out = {}
    for dirpath, _, names in os.walk(root):
        for n in names:
            p = os.path.join(dirpath, n)
            st = os.stat(p)
            out[p] = (st.st_mtime_ns, st.st_size,
                      hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest())
    return out


def commits(vault) -> int:
    return git.log(vault.path).count("\x1e")


def note_at(vault, rel: str):
    from vori.memory import notes
    return notes.parse(vault.read(rel))


def main() -> int:
    print("\n\033[1mthe context import (onboarding 3.5, 3.6, 3.13)\033[0m\n")

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        home = root / "home"
        claude, codex = home / ".claude", home / ".codex"
        instructions = write(claude / "CLAUDE.md",
                             "# Global rules\n\nStraight talk.\n")
        rule = write(claude / "rules" / "writing.md",
                     "# Writing\n\nShort sentences.\n")
        agents = write(codex / "AGENTS.md", "# Agents\n\nSmall diffs.\n")
        leak = write(claude / "rules" / "leak.md",
                     "# leak\n\ntoken: ghp_" + "b" * 36 + "\n")
        homes = {"claude": str(claude), "codex": str(codex), "kiro": ""}
        before = fingerprint(home)

        os.environ["VORI_HOME"] = str(root / "vori")
        vault = bootstrap.start(skip_lock=True).vault
        index = Index.load_or_rebuild(vault)
        writer = VaultWriter(vault, index=index,
                             content_lint=secrets.lint_content)

        # ── the first scan ──────────────────────────────────────────────
        items = scan.scan(homes, [], known=importer.known_from_index(index))
        by_path = {i.path: i for i in items}
        check(len(items) == 4, "four candidates in the fixture home",
              str(len(items)))
        check(by_path[str(leak)].status == "blocked",
              "the token-shaped fixture is blocked before anything is written")
        check(all(i.status == "new" for i in items if i.path != str(leak)),
              "everything else is new")

        # ── import 2 of the 3 importable items ──────────────────────────
        chosen = [by_path[str(instructions)], by_path[str(rule)]]
        n0 = commits(vault)
        progress: list[tuple] = []
        first = importer.run(chosen, writer=writer, index=index,
                             progress=lambda d, t, e: progress.append((d, t, len(e))))
        check(first.done == 2 and not first.errors,
              "two items imported, no errors", str(first.errors))
        check(commits(vault) == n0 + 1,
              "two notes from one CLI are one commit, not two",
              f"{commits(vault) - n0} commits")
        check(progress and progress[-1][:2] == (2, 2),
              "progress reported done/total", str(progress))

        written = sorted(first.written)
        check(len(written) == 2, "two notes on disk", str(written))
        first_note = note_at(vault, written[0])
        src = first_note.meta.source
        check(src.actor == "import" and src.ref == first.ref,
              "the note says it was imported, and by which import")
        check(src.tool == "claude" and src.path in (str(instructions), str(rule)),
              "provenance names the tool and the file it came from")
        check(src.sha256 and src.imported_at,
              "provenance carries the hash it was read at, and when")
        check("imported" in first_note.meta.tags
              and first_note.meta.scope == "conventions",
              "a user instruction file lands in conventions, tagged imported",
              f"{first_note.meta.scope} {first_note.meta.tags}")
        check(agents.name not in "".join(first.written),
              "the item that was not selected was not imported")

        # the codex item is its own group, and therefore its own commit
        n1 = commits(vault)
        second = importer.run([by_path[str(agents)]], writer=writer,
                              index=index)
        check(second.done == 1 and commits(vault) == n1 + 1,
              "a second CLI's items are a second commit")

        # ── the second scan recognises what landed ──────────────────────
        again = {i.path: i for i in
                 scan.scan(homes, [], known=importer.known_from_index(index))}
        check(again[str(instructions)].status == "imported"
              and again[str(rule)].status == "imported",
              "a second scan marks both as imported")
        check(again[str(agents)].status == "imported",
              "and the codex file too")

        # ON-22 — importing the same thing twice writes nothing
        n2 = commits(vault)
        repeat = importer.run([again[str(instructions)]], writer=writer,
                              index=index)
        check(repeat.done == 1 and not repeat.written and not repeat.errors,
              "a repeat import settles the item without writing anything",
              f"{repeat.done} {repeat.written} {repeat.errors}")
        check(commits(vault) == n2, "…and makes no commit")
        check(len(index.list(source_actor="import", status="active")) == 3,
              "…and the vault still holds three active imported notes",
              str(len(index.list(source_actor="import", status="active"))))
        check(importer.revert(repeat.ref, writer=writer, index=index)[0] == 0,
              "reverting an import that wrote nothing removes nothing")

        # ── a changed source supersedes ─────────────────────────────────
        instructions.write_text("# Global rules\n\nStraight talk. And no filler.\n")
        moved = {i.path: i for i in
                 scan.scan(homes, [], known=importer.known_from_index(index))}
        check(moved[str(instructions)].status == "changed",
              "an edited source reads as changed, not new",
              moved[str(instructions)].status)

        old_rel = [rel for rel, e in index.list(source_actor="import")
                   if (e.get("source") or {}).get("path") == str(instructions)][0]
        old_id = index.get(old_rel)["id"]
        third = importer.run([moved[str(instructions)]], writer=writer,
                             index=index)
        check(third.done == 1 and not third.errors,
              "the changed item imports", str(third.errors))
        old = note_at(vault, old_rel)
        check(old.meta.status == "superseded",
              "the note that was there is superseded, not overwritten",
              old.meta.status)
        new_rel = [r for r in third.written if r != old_rel][0]
        new = note_at(vault, new_rel)
        check(new.meta.supersedes == old_id
              and old.meta.superseded_by == new.meta.id,
              "the two point at each other")
        check("And no filler" in new.body,
              "the new note carries the new text")
        check(new.meta.title.endswith("(2)"),
              "the replacement takes a free title; the superseded note keeps its",
              new.meta.title)

        # ── revert restores what it superseded ──────────────────────────
        removed, why = importer.revert(third.ref, writer=writer, index=index)
        check(removed == 1, f"the revert removed one note ({why})")
        check(not vault.exists(new_rel), "the imported note is gone")
        restored = note_at(vault, old_rel)
        check(restored.meta.status == "active"
              and restored.meta.superseded_by is None,
              "the superseded note is active again, with its pointer cleared")
        check("And no filler" not in restored.body,
              "and it is the text it always had")

        # reverting the first import takes both of its notes
        removed, _ = importer.revert(first.ref, writer=writer, index=index)
        check(removed == 2, "reverting an import takes all of its notes as a unit",
              str(removed))
        check(not index.list(source_ref=first.ref),
              "the index agrees nothing is left from that import")
        check(index.list(source_ref=second.ref),
              "the other import is untouched")

        # revert leaves the source re-importable — no forget shield
        back = {i.path: i for i in
                scan.scan(homes, [], known=importer.known_from_index(index))}
        check(back[str(instructions)].status == "new",
              "a reverted file is offered again, not shielded")

        # ── 3.6: the slug comes from the Work project that owns the repo ─
        chosen_root = root / "code" / "Alpha Project"
        write(chosen_root / "CLAUDE.md", "# alpha\n\nRun the tests.\n")
        write(vault.path / "projects" / "alpha" / "project.md",
              "---\nname: Alpha\nstatus: active\nrepos:\n"
              f"  - {chosen_root}\n---\n\nThe alpha project.\n")
        git.add(vault.path)
        git.commit(vault.path, "test: a Work project that owns the folder")
        index = Index.load_or_rebuild(vault)
        writer = VaultWriter(vault, index=index,
                             content_lint=secrets.lint_content)

        class _Work:
            pass
        fake_work = _Work()
        fake_work.vault = vault

        with_work = scan.scan(homes, [str(chosen_root)],
                              slug_for=importer.slug_for_work(fake_work))
        picked = [i for i in with_work if i.scope == "project"][0]
        check(picked.destination.startswith("memory/projects/alpha/"),
              "a chosen folder a Work project claims lands under that project",
              picked.destination)

        without = scan.scan(homes, [str(chosen_root)])
        picked2 = [i for i in without if i.scope == "project"][0]
        check(picked2.destination.startswith("memory/projects/alpha-project/"),
              "with no Work project, the folder's own name is the slug",
              picked2.destination)

        landed = importer.run([picked], writer=writer, index=index,
                              work=fake_work)
        check(landed.written and landed.written[0].startswith(
                  "memory/projects/alpha/"),
              "and that is where the note actually lands",
              str(landed.written))
        check(landed.written[0] == picked.destination,
              "the destination shown before the import is the one written",
              f"{picked.destination} vs {landed.written}")

        # ── a blocked item refuses even if it is handed over anyway ─────
        forced = importer.run([by_path[str(leak)]], writer=writer, index=index)
        check(forced.done == 0 and forced.errors,
              "a blocked item is refused by the importer too", str(forced))

        # ── ON-21: the sources were never touched ───────────────────────
        after = fingerprint(home)
        moved_files = {p for p in after
                       if p != str(instructions) and after[p] != before.get(p)}
        check(not moved_files,
              "every source file except the one the test edited is untouched",
              str(sorted(moved_files)))

        os.environ.pop("VORI_HOME", None)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
