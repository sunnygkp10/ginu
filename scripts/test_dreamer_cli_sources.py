#!/usr/bin/env python3
"""The dreamer's read of the other CLIs' memory (memory/dreamer/cli_sources.py).

Guards:
  - an empty allow-list opens nothing at all
  - path-exact: a CLI home, or `~/.claude/projects`, is refused; one memory
    folder is read; a project folder containing a CLI home is refused
  - the wall: `never` wins over allow; a symlink out of an allowed folder
    is not followed; nothing outside the allow-list is ever opened
  - provider opt-in: another engine selected reads nothing
  - every candidate carries provenance and lands where the importer would
  - incremental: an unchanged file is not re-read into candidates; an
    edited file re-offers only the section that changed
  - read-only: every vendor file is byte-identical and every open is "r"
  - sections split on headings, never inside a code fence

Run:  python scripts/test_dreamer_cli_sources.py
"""
from __future__ import annotations

import builtins
import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


CLAUDE_MD = """# Global

Intro line that says something useful about working here.

## Straight talk

No buttering, especially on readiness and whether a plan works.

## Commits

Never add attribution trailers to a commit message.
"""

FEEDBACK = """---
name: Recommend, don't survey
description: give the pick and the reason
metadata:
  type: feedback
---
Give the pick and the reason; keep it to one line.
"""


class OpenSpy:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self._real = builtins.open

    def __enter__(self):
        spy = self

        def fake(file, mode="r", *a, **k):
            spy.calls.append((os.path.realpath(str(file)), mode))
            return spy._real(file, mode, *a, **k)
        builtins.open = fake
        return self

    def __exit__(self, *exc):
        builtins.open = self._real

    def under(self, root: Path) -> list[tuple[str, str]]:
        r = os.path.realpath(root)
        return [c for c in self.calls if c[0].startswith(r + "/")]


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        os.environ["VORI_HOME"] = str(root / "vori")
        from vori.memory.dreamer import cli_sources as cs
        from vori.memory.dreamer.jobs import Ctx
        from vori.storage import bootstrap
        from vori.storage.index import Index

        cli = root / "cli"
        claude, codex, gemini = cli / "claude", cli / "codex", cli / "gemini"
        write(claude / "CLAUDE.md", CLAUDE_MD)
        write(claude / "settings.json", '{"token": "x"}')
        mem = claude / "projects" / "-personal" / "memory"
        write(mem / "MEMORY.md", "- [Recommend](recommend.md) — hook\n")
        write(mem / "recommend.md", FEEDBACK)
        work = root / "work"
        write(work / "internal.md", "---\nname: internal\n---\nEmployer detail.\n")
        os.symlink(work / "internal.md", mem / "linked.md")
        other = claude / "projects" / "-employer" / "memory"
        write(other / "fact.md", "---\nname: employer fact\n---\nNot to be read.\n")
        write(codex / "AGENTS.md", "# Codex rules\n\nAlways run the tests before calling it done.\n")
        write(codex / "auth.json", "{}")
        write(gemini / "GEMINI.md", "## Gemini Added Memories\n- the user prefers DaVinci Resolve\n")
        proj = root / "code" / "proj"
        write(proj / "CLAUDE.md", "## Type\n\nNever write a font size; name the role.\n")
        write(proj / "AGENTS.md", "## Tests\n\nRun the offline suite before merging.\n")
        homes = {"claude": str(claude), "codex": str(codex),
                 "gemini": str(gemini), "kiro": str(cli / "kiro")}
        vendor = [p for p in cli.rglob("*") if p.is_file() and not p.is_symlink()]
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in vendor}

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        ctx = Ctx(vault=v, index=idx, store=None, scope=None)

        def settings(**cfg):
            import yaml
            (v.path / "settings" / "settings.yaml").write_text(
                yaml.safe_dump({"memory": {"cli_sources": cfg}}))

        def run(platform="claude"):
            return list(cs.job(ctx, homes=homes, platform=lambda: platform))

        print("empty allow-list")
        with OpenSpy() as spy:
            acts = run()
        check("reports skipped", acts == [("cli_report", acts[-1][1])]
              and acts[-1][1].get("skipped") == "nothing allow-listed", repr(acts))
        check("opens nothing under any CLI home", spy.under(cli) == [],
              repr(spy.under(cli)))
        check("pending says nothing", cs.pending(v, homes=homes,
                                                 platform=lambda: "claude") == "")

        print("resolution is path-exact")
        cfg = cs.Config(allow=[str(claude), str(claude / "projects"),
                               str(mem), str(claude / "CLAUDE.md"),
                               str(proj), str(cli), str(root / "nope")],
                        never=[str(work)])
        files, refused = cs.resolve(cfg, homes)
        got = {os.path.relpath(f.path, root) for f in files}
        why = {os.path.relpath(r["entry"], root): r["reason"] for r in refused}
        check("the CLI home itself is refused", "cli/claude" in why, repr(why))
        check("the projects folder is refused", "cli/claude/projects" in why)
        check("a folder holding CLI homes is refused",
              "home" in why.get("cli", ""), repr(why))
        check("a missing entry is refused", "nope" in why)
        check("one memory folder is read, index dropped",
              "cli/claude/projects/-personal/memory/recommend.md" in got
              and not any(g.endswith("MEMORY.md") for g in got), repr(got))
        check("a symlink out of the folder is not followed",
              not any("work" in g or "linked" in g for g in got), repr(got))
        check("an unlisted project's memory is invisible",
              not any("-employer" in g for g in got))
        check("a project folder yields its declared files",
              {"code/proj/CLAUDE.md", "code/proj/AGENTS.md"} <= got, repr(got))
        check("vendor config never resolves",
              not any(g.endswith(("settings.json", "auth.json")) for g in got))
        files, _ = cs.resolve(cs.Config(allow=[str(mem)]), homes)
        check("containment alone stops the symlink (no never list)",
              not any("work" in f.path for f in files),
              repr([f.path for f in files]))
        files, refused = cs.resolve(cs.Config(allow=[str(mem)],
                                              never=[str(claude)]), homes)
        check("never wins over allow", files == [] and refused, repr(refused))
        files, _ = cs.resolve(cs.Config(allow=[str(proj / "AGENTS.md")]), homes)
        check("a single project file resolves to its engine",
              [(f.engine, f.source.scope) for f in files] == [("codex", "project")])

        print("provider opt-in")
        settings(allow=[str(mem), str(claude / "CLAUDE.md"), str(proj),
                        str(gemini / "GEMINI.md"), str(codex / "AGENTS.md")],
                 never=[str(work)])
        with OpenSpy() as spy:
            acts = run(platform="deepseek")
        check("another engine reads nothing",
              len(acts) == 1 and "providers" in acts[0][1].get("skipped", "")
              and spy.under(cli) == [], repr(acts))

        print("candidates and provenance")
        with OpenSpy() as spy:
            acts = run()
        opened = {os.path.relpath(p, root) for p, _ in spy.under(root)
                  if not p.startswith(os.path.realpath(root / "vori"))}
        check("only allow-listed files are opened",
              opened <= {"cli/claude/CLAUDE.md",
                         "cli/claude/projects/-personal/memory/recommend.md",
                         "cli/codex/AGENTS.md", "cli/gemini/GEMINI.md",
                         "code/proj/CLAUDE.md", "code/proj/AGENTS.md"},
              repr(opened))
        check("every vendor open is read-only",
              all(m == "r" for p, m in spy.under(cli)), repr(spy.under(cli)))
        cands = [a for a in acts if a[0] == "cli_candidate"]
        titles = [a[1].meta.title for a in cands]
        check("instruction files split per section",
              any(t.endswith("— Straight talk") for t in titles)
              and any(t.endswith("— Commits") for t in titles), repr(titles))
        fb = next((a[1] for a in cands if a[1].meta.title == "Recommend, don't survey"), None)
        check("auto-memory is one note, seated by its type",
              fb is not None and fb.meta.scope == "conventions"
              and fb.meta.kind == "convention", repr(fb and fb.meta))
        check("provenance on every candidate",
              all(a[1].meta.source.actor == "dreamer"
                  and a[1].meta.source.tool in ("claude", "codex", "gemini")
                  and a[1].meta.source.path and len(a[1].meta.source.sha256) == 64
                  and a[1].meta.source.imported_at
                  and a[1].meta.source.ref.startswith("cli-sync:")
                  and "cli-sync" in a[1].meta.tags for a in cands))
        check("Gemini's memory file is read",
              any(a[1].meta.source.tool == "gemini" for a in cands))
        check("project files seat under the project",
              any(a[1].meta.scope == "projects/proj" for a in cands),
              repr({a[1].meta.scope for a in cands}))
        report = acts[-1][1]
        check("report counts the candidates",
              acts[-1][0] == "cli_report" and report["candidates"] == len(cands))

        print("nothing is recorded until the runner says so")
        again = run()
        check("unapplied candidates are re-offered",
              len([a for a in again if a[0] == "cli_candidate"]) == len(cands))
        for a in again:
            if a[0] == "cli_candidate":
                a[2]("new", a[1].path)
        third = run()
        check("applied files are not re-read into candidates",
              [a for a in third if a[0] == "cli_candidate"] == [], repr(third))
        check("pending is quiet once seen",
              cs.pending(v, homes=homes, platform=lambda: "claude") == "")
        log = (root / "vori" / "logs" / "dreamer" / "cli_sources.jsonl")
        check("one provenance line per applied candidate",
              log.exists() and len(log.read_text().splitlines()) == len(cands))

        print("incremental")
        os.utime(claude / "CLAUDE.md", None)        # touched, not changed
        acts = run()
        check("a touched file yields nothing",
              [a for a in acts if a[0] == "cli_candidate"] == [])
        write(claude / "CLAUDE.md", CLAUDE_MD.replace(
            "Never add attribution trailers", "Never add any attribution trailer"))
        before[claude / "CLAUDE.md"] = hashlib.sha256(
            (claude / "CLAUDE.md").read_bytes()).hexdigest()
        check("pending sees the edit",
              "CLAUDE.md" in cs.pending(v, homes=homes, platform=lambda: "claude"))
        acts = run()
        changed = [a[1].meta.title for a in acts if a[0] == "cli_candidate"]
        check("only the edited section is re-offered",
              len(changed) == 1 and changed[0].endswith("— Commits"),
              repr(changed))

        print("the cap defers, never drops")
        settings(allow=[str(mem), str(proj), str(codex / "AGENTS.md")])
        cs.save_ledger({})
        acts = list(cs.job(ctx, homes=homes, platform=lambda: "claude", limit=1))
        rep = acts[-1][1]
        check("files past the cap are deferred",
              rep["deferred"] >= 1 and rep["candidates"] >= 1, repr(rep))

        print("read-only")
        after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in vendor}
        check("every vendor file is byte-identical", after == before)
        check("no file was added under a CLI home",
              {p for p in cli.rglob("*") if p.is_file() and not p.is_symlink()}
              == set(vendor))

        print("sections")
        s = cs.sections("# T\n\n```\n## not a heading\n```\n\n## Real one\n\nbody text that is long enough\n", "markdown")
        check("a fenced heading is text", [h for h, _ in s] == ["T", "Real one"]
              and "## not a heading" in s[0][1], repr(s))
        s = cs.sections("no headings at all but plenty of words here\n", "markdown")
        check("a headless file is one section", len(s) == 1 and s[0][0] == "")
        s = cs.sections("# A\n\nfirst body long enough to keep\n\n# B\n\nsecond body long enough to keep\n", "markdown")
        check("top-level-only headings split at #", [h for h, _ in s] == ["A", "B"], repr(s))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
