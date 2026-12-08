"""onboarding 3.1/3.2/3.12 — the scan reads the table and nothing else.

    python scripts/test_context_scan.py

Builds a fixture home that contains every name in `scan.NEVER` beside the
files the table does name, scans it under a spy on `builtins.open`, and
asserts three things: the right items came back, none of the forbidden
names was ever opened, and the fixture tree is byte-identical afterwards
(ON-21 — never modified, moved or deleted).
"""

from __future__ import annotations

import builtins
import hashlib
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import scan  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ── the fixture ──────────────────────────────────────────────────────────

def build(root: pathlib.Path) -> dict:
    """A home with both CLIs' files, a Claude auto-memory folder, and
    every `NEVER` name sitting right beside them."""
    claude = root / "home" / ".claude"
    codex = root / "home" / ".codex"
    kiro = root / "home" / ".kiro"

    write(claude / "CLAUDE.md", "# Global rules\n\nStraight talk.\n")
    write(claude / "rules" / "writing.md", "# Writing\n\nShort sentences.\n")
    write(claude / "rules" / "evidence.md", "# Evidence\n\nCite it.\n")

    # The project a Claude memory folder belongs to. The hyphen in
    # "alpha-project" is the case the decoder exists for.
    project = root / "code" / "alpha-project"
    project.mkdir(parents=True, exist_ok=True)
    encoded = str(project).replace("/", "-")
    mem = claude / "projects" / encoded / "memory"
    write(mem / "MEMORY.md", "- [One](one.md) — hook\n")
    write(mem / "one.md", "---\nname: one\ntype: feedback\n---\n\nSay it once.\n")
    write(mem / "two.md", "---\nname: two\ntype: user\n---\n\nHe uses Warp.\n")

    # A second memory folder holding nothing but its index.
    lonely = str(root / "code" / "beta").replace("/", "-")
    write(claude / "projects" / lonely / "memory" / "MEMORY.md",
          "- nothing yet\n")

    write(codex / "AGENTS.md", "# Agents\n\nPrefer small diffs.\n")
    write(kiro / "steering" / "style.md", "# Style\n\nTwo spaces.\n")

    # The chosen project folder (ON-18: chosen, never implied).
    write(project / "CLAUDE.md", "# alpha\n\nRun the tests.\n")
    write(project / ".claude" / "CLAUDE.md", "# alpha, again\n\nAnd lint.\n")
    write(project / "CLAUDE.local.md", "# alpha, local\n\nMine only.\n")
    write(project / ".claude" / "rules" / "r.md", "# r\n\nA rule.\n")
    write(project / "AGENTS.md", "# agents\n\nAlso here.\n")
    write(project / ".kiro" / "steering" / "s.md", "# s\n\nSteer.\n")

    # Every NEVER name, in the places they really live.
    forbidden = [
        write(root / "home" / ".claude.json", '{"oauth": "x"}\n'),
        write(claude / ".credentials.json", '{"token": "x"}\n'),
        write(claude / "settings.json", '{"model": "x"}\n'),
        write(claude / "settings.local.json", '{"model": "x"}\n'),
        write(claude / "history.jsonl", '{"line": 1}\n'),
        write(claude / "sessions" / "a.jsonl", '{"line": 1}\n'),
        write(claude / "__store.sqlite", "SQLite format 3\n"),
        write(claude / "projects" / encoded / "chat.jsonl", '{"line": 1}\n'),
        write(codex / "auth.json", '{"token": "x"}\n'),
        write(codex / "config.toml", "model = 'x'\n"),
        write(kiro / "auth.json", '{"token": "x"}\n'),
    ]
    return {
        "homes": {"claude": str(claude), "codex": str(codex), "kiro": str(kiro)},
        "roots": [str(project)],
        "project": str(project),
        "forbidden": [str(p) for p in forbidden],
        "encoded": encoded,
    }


def fingerprint(root: pathlib.Path) -> dict:
    """path → (mtime_ns, size, sha256) for every file in the tree."""
    out = {}
    for dirpath, _, names in os.walk(root):
        for n in names:
            p = os.path.join(dirpath, n)
            st = os.stat(p)
            with open(p, "rb") as f:
                out[p] = (st.st_mtime_ns, st.st_size,
                          hashlib.sha256(f.read()).hexdigest())
    return out


# ── the run ──────────────────────────────────────────────────────────────

def main() -> int:
    print("\n\033[1mthe context scan (onboarding 3.1, 3.2, 3.12)\033[0m\n")

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        fx = build(root)
        before = fingerprint(root)

        opened: list[str] = []
        real_open = builtins.open

        def spy(file, *a, **kw):
            try:
                opened.append(os.path.realpath(str(file)))
            except Exception:       # noqa: BLE001
                pass
            return real_open(file, *a, **kw)

        builtins.open = spy
        try:
            items = scan.scan(fx["homes"], fx["roots"])
        finally:
            builtins.open = real_open

        # ── ON-23 / ON-24: the forbidden names are never opened ──────────
        forbidden = {os.path.realpath(p) for p in fx["forbidden"]}
        touched = sorted(forbidden & set(opened))
        check(not touched, "no NEVER name is opened during a scan")
        if touched:
            for p in touched:
                print(f"      opened {p}")
        check(not any(scan.never_matches(i.path) for i in items),
              "no item's path matches NEVER")
        check(len(scan.NEVER) == 10 and "*.jsonl" in scan.NEVER,
              "the NEVER table is the one the design names")

        # ── grouping and counts ─────────────────────────────────────────
        by_path = {i.path: i for i in items}
        want_user = [
            os.path.join(fx["homes"]["claude"], "CLAUDE.md"),
            os.path.join(fx["homes"]["claude"], "rules", "writing.md"),
            os.path.join(fx["homes"]["claude"], "rules", "evidence.md"),
            os.path.join(fx["homes"]["codex"], "AGENTS.md"),
            os.path.join(fx["homes"]["kiro"], "steering", "style.md"),
        ]
        check(all(p in by_path for p in want_user),
              "every user-level file the table names is found")
        want_project = [
            os.path.join(fx["project"], "CLAUDE.md"),
            os.path.join(fx["project"], ".claude", "CLAUDE.md"),
            os.path.join(fx["project"], "CLAUDE.local.md"),
            os.path.join(fx["project"], ".claude", "rules", "r.md"),
            os.path.join(fx["project"], "AGENTS.md"),
            os.path.join(fx["project"], ".kiro", "steering", "s.md"),
        ]
        check(all(p in by_path for p in want_project),
              "every chosen-folder file the table names is found")

        mem = os.path.join(fx["homes"]["claude"], "projects", fx["encoded"],
                           "memory")
        check(os.path.join(mem, "one.md") in by_path
              and os.path.join(mem, "two.md") in by_path,
              "the auto-memory topics are found")
        check(os.path.join(mem, "MEMORY.md") not in by_path,
              "MEMORY.md beside topic files is an index, not an item")
        lonely = [p for p in by_path
                  if p.endswith("MEMORY.md") and "-beta" in p]
        check(len(lonely) == 1,
              "MEMORY.md alone in its folder is imported as an item")

        # the decoder resolved a hyphenated directory name
        one = by_path[os.path.join(mem, "one.md")]
        check(one.project_hint == fx["project"],
              "the encoded project folder decodes to the real path")
        check(one.frontmatter.get("type") == "feedback" and one.title == "one",
              "auto-memory frontmatter is read for type and name")

        gs = scan.groups(items)
        counts = {g["key"]: g["count"] for g in gs}
        check(counts.get("claude:user:") == 3,
              "claude's user group counts 3 (CLAUDE.md + two rules)")
        check(counts.get("codex:user:") == 1 and counts.get("kiro:user:") == 1,
              "codex and kiro each count 1 user file")
        check(counts.get("claude:project:") == 4,
              "claude's chosen-folder group counts 4")
        check(sum(g["count"] for g in gs) == len(items),
              "every item lands in exactly one group")
        memory_group = [g for g in gs if "auto-memory" in g["label"]]
        check(any("alpha-project" in g["label"] and "2 topics" in g["label"]
                  for g in memory_group),
              "the auto-memory group is named for its project, with a count")

        # ── destinations (§9.3) ─────────────────────────────────────────
        check(by_path[want_user[0]].destination
              == "memory/conventions/claude-instructions-claude-md.md",
              "a user instruction file lands in conventions")
        check(by_path[want_project[0]].destination
              == "memory/projects/alpha-project/claude-instructions-claude-md.md",
              "a chosen-folder instruction file lands under its project")
        check(by_path[os.path.join(mem, "two.md")].destination
              == "memory/about-me/two.md",
              "a type:user memory topic lands in about-me")
        check(one.destination == "memory/conventions/one.md",
              "a type:feedback memory topic lands in conventions")

        # ── blocked (§9.2) ──────────────────────────────────────────────
        secret = pathlib.Path(fx["homes"]["claude"]) / "rules" / "leak.md"
        write(secret, "# leak\n\nkey: sk-" + "a" * 40 + "\n")
        big = pathlib.Path(fx["homes"]["claude"]) / "rules" / "huge.md"
        write(big, "# huge\n\n" + ("x" * (scan.MAX_BYTES + 10)))
        blocked = {i.path: i for i in scan.scan(fx["homes"], fx["roots"])
                   if i.status == "blocked"}
        check(str(secret) in blocked
              and "key" in blocked[str(secret)].blocked_reason,
              "a token-shaped file is blocked, naming the pattern not the token")
        check("sk-aaaa" not in blocked[str(secret)].blocked_reason,
              "the blocked reason never quotes the finding")
        check(str(big) in blocked
              and "too large" in blocked[str(big)].blocked_reason,
              "a file over 256 KB is blocked as too large")
        os.remove(secret)
        os.remove(big)

        # ── imported / changed (ON-22) ──────────────────────────────────
        first = by_path[want_user[0]]
        again = {i.path: i for i in
                 scan.scan(fx["homes"], fx["roots"],
                           known={first.path: first.sha256})}
        check(again[first.path].status == "imported",
              "an unchanged file that was imported reads as imported")
        again2 = {i.path: i for i in
                  scan.scan(fx["homes"], fx["roots"],
                            known={first.path: "0" * 64})}
        check(again2[first.path].status == "changed",
              "a file whose content moved since the import reads as changed")

        # ── ON-21: nothing was touched ──────────────────────────────────
        after = fingerprint(root)
        check(before == after,
              "every fixture file is byte- and mtime-identical after scanning")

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
