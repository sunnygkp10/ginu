#!/usr/bin/env python3
"""storage/6 — the migrations runner.

Guards (storage spec §14 test 4):
  - older schema with two pending migrations → two commits, `.vori-schema`
    bumped twice, each commit self-contained (revert of the second leaves
    a valid schema-N-1 vault)
  - a failing migration stops the run, rolls its changes back, and leaves
    the vault at the last good schema
  - a gap in available migrations refuses

Run:  .venv/bin/python scripts/test_storage_migrations.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import bootstrap, git
from vori.storage.migrations import Migration, MigrationError, apply_pending

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def real_vault_notes_still_parse() -> None:
    """onboarding 3.3 — `NoteSource` grew four fields; prove it grew them
    additively against the notes that actually exist.

    A model with `extra="forbid"` is exactly the kind of thing that
    passes a fixture and fails a real vault, so this reads the one on
    this machine when there is one. It prints a count and, on failure, a
    path — never a note's content: this test runs against a personal
    vault and has no business quoting it.
    """
    import pathlib

    from vori.memory import notes as note_model

    home = os.environ.get("VORI_HOME") or os.path.expanduser("~/.vori")
    memory = pathlib.Path(home) / "vault" / "memory"
    if not memory.is_dir():
        print("  --   no vault on this machine; skipped")
        return
    bad: list[str] = []
    seen = 0
    for f in sorted(memory.rglob("*.md")):
        if f.name == "MEMORY.md":
            continue
        seen += 1
        try:
            note_model.parse(f.read_text())
        except Exception as e:      # noqa: BLE001
            bad.append(f"{f.relative_to(memory)}: {type(e).__name__}")
    check(f"all {seen} existing notes parse", not bad,
          "; ".join(bad[:3]))


def discover_works_without_source() -> None:
    """A signed bundle ships `compileall -b` .pyc and no .py; discovery
    must still find every migration (it once globbed `*.py` and found none,
    so migration 0002 never ran in shipped builds)."""
    import shutil
    import subprocess
    import textwrap
    import compileall
    src = os.path.dirname(os.path.abspath(__file__))
    pkg_src = os.path.join(os.path.dirname(src), "vori")
    with tempfile.TemporaryDirectory() as td:
        dst = os.path.join(td, "vori")
        shutil.copytree(pkg_src, dst, ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "web", "node_modules"))
        check("compileall -b of the copy", compileall.compile_dir(
            dst, quiet=2, legacy=True))
        for root, _, files in os.walk(dst):
            for f in files:
                if f.endswith(".py"):
                    os.remove(os.path.join(root, f))
        mig = os.path.join(dst, "storage", "migrations")
        check("copy is sourceless", not any(
            f.endswith(".py") for f in os.listdir(mig)), str(os.listdir(mig)))
        code = textwrap.dedent("""
            from vori.storage.migrations import discover
            print([m.version for m in discover()])
        """)
        r = subprocess.run([sys.executable, "-c", code], cwd=td,
                           capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": td,
                                "PYTHONDONTWRITEBYTECODE": "1"})
        check("sourceless discover() finds 0002", r.stdout.strip() == "[2]",
              (r.stdout + r.stderr)[-400:])


def main() -> int:
    print("the real vault's notes against the extended NoteSource")
    real_vault_notes_still_parse()
    discover_works_without_source()

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault

        # pretend this vault is two schemas behind
        (v.path / ".vori-schema").write_text("1\n")
        git.add(v.path)
        git.commit(v.path, "test: reset schema to 1")

        migs = [
            Migration(2, "0002_add_marker", lambda p: (p / "marker-two.md").write_text("2\n")),
            Migration(3, "0003_add_marker", lambda p: (p / "marker-three.md").write_text("3\n")),
        ]

        print("two pending migrations")
        n0 = git.log(v.path).count("\x1e")
        applied = apply_pending(v, from_schema=1, available=migs, target=3)
        check("both applied", applied == [2, 3])
        check("two commits", git.log(v.path).count("\x1e") == n0 + 2)
        check("schema at 3", v.schema_version() == 3)
        check("markers present", v.exists("marker-two.md") and v.exists("marker-three.md"))
        check("migration trailers", "Vori-Actor: migration" in git.log(v.path, max_count=1))

        print("revert of the last migration is self-contained")
        git._run(v.path, "revert", "--no-edit", "HEAD")
        check("schema back to 2", v.schema_version() == 2)
        check("its marker gone, earlier kept",
              not v.exists("marker-three.md") and v.exists("marker-two.md"))

        print("failure mid-run")
        def boom(p):
            (p / "half-written.md").write_text("partial")
            raise RuntimeError("boom")
        bad = [Migration(3, "0003_boom", boom), Migration(4, "0004_never", lambda p: None)]
        head = git.rev_parse(v.path)
        try:
            apply_pending(v, from_schema=2, available=bad, target=4)
            check("raised", False)
        except MigrationError as e:
            check("raised naming version", "0003" in str(e))
        check("tree clean", git.status_porcelain(v.path) == "")
        check("head unchanged", git.rev_parse(v.path) == head)
        check("schema still 2", v.schema_version() == 2)

        print("0002 writes the declared settings defaults")
        import yaml
        from vori.storage import defaults
        from vori.storage.migrations import discover

        mig_0002 = next(m for m in discover() if m.version == 2)
        settings = v.path / "settings" / "settings.yaml"

        # an empty document gains every declared default
        settings.write_text("{}\n")
        mig_0002.up(v.path)
        got = yaml.safe_load(settings.read_text())
        check("{} gains the defaults", got == defaults.merged({}), repr(got))

        # …and a second run writes the same bytes
        before = settings.read_text()
        mig_0002.up(v.path)
        check("idempotent", settings.read_text() == before)

        # an existing engine: key is never overwritten, and its siblings
        # still arrive — this is the case that would silently change a real
        # vault's behaviour if merged() had the precedence backwards
        settings.write_text(yaml.safe_dump(
            {"engine": {"platform": "codex", "platforms": {"codex": {"rows": []}}}}))
        mig_0002.up(v.path)
        got = yaml.safe_load(settings.read_text())
        check("existing engine: kept", got["engine"]["platform"] == "codex"
              and got["engine"]["platforms"] == {"codex": {"rows": []}}, repr(got))
        check("extensions defaults added",
              got["extensions"] == defaults.SETTINGS_DEFAULTS["extensions"], repr(got))

        # unparseable YAML is left alone rather than replaced by defaults
        settings.write_text("engine: [unclosed\n")
        mig_0002.up(v.path)
        check("unparseable settings untouched",
              settings.read_text() == "engine: [unclosed\n")

        print("gap refuses")
        try:
            apply_pending(v, from_schema=2, available=[Migration(4, "0004_x", lambda p: None)], target=4)
            check("gap refused", False)
        except MigrationError as e:
            check("gap refused", "0003" in str(e))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
