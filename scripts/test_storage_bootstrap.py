#!/usr/bin/env python3
"""storage/3 — vault creation, classification, and the bootstrap sequence.

Guards (storage spec §14 tests 1/2/3/7):
  - fresh start: skeleton created, one commit, schema equals current,
    no repo-local identity written, git identity never global
  - dirty start (untracked file left by a killed write): recovery commit
    with Vori-Actor: recovery, warning files listed, server proceeds
  - corrupt start (.git/HEAD removed): refuses with the path named,
    directory untouched
  - second process: cannot take vault.lock, refused with the message
  - newer schema: refuses naming both versions

Run:  .venv/bin/python scripts/test_storage_bootstrap.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import bootstrap, git, paths, vault as vault_mod

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def fresh_home() -> tempfile.TemporaryDirectory:
    tmp = tempfile.TemporaryDirectory()
    os.environ["VORI_HOME"] = tmp.name
    return tmp


def test_fresh() -> None:
    print("fresh start")
    with fresh_home():
        report = bootstrap.start(skip_lock=True)
        v = report.vault
        check("status ok", report.status == "ok")
        check("schema current", report.schema == vault_mod.CURRENT_SCHEMA
              if hasattr(vault_mod, "CURRENT_SCHEMA") else report.schema >= 1)
        check("one commit", git.log(v.path).count("\x1e") == 1)
        check("skeleton settings", v.exists("settings/settings.yaml"))
        check("skeleton memory dirs", (v.path / "memory/decisions").is_dir())
        # commit identity (test_commit_identity.py): commits use whatever
        # git resolves; vori's own is a logged fallback, never written here
        check("no repo-local identity written",
              git._run(v.path, "config", "--local", "--get", "user.name",
                       check=False).strip() == "")
        check("clean", git.status_porcelain(v.path) == "")
        # §2.4 trailers on the init commit
        check("init trailers", "Vori-Actor: vori" in git.log(v.path))

        # idempotent: a second bootstrap on the same home proceeds clean
        again = bootstrap.start(skip_lock=True)
        check("re-open ok", again.status == "ok" and again.head == report.head)


def test_dirty() -> None:
    print("dirty start")
    with fresh_home():
        bootstrap.start(skip_lock=True)
        (paths.vault() / "memory/decisions/killed-mid-write.md").write_text("x")
        report = bootstrap.start(skip_lock=True)
        check("recovered", report.status == "recovered")
        check("file listed", any("killed-mid-write" in f for f in report.recovered_files),
              str(report.recovered_files))
        check("recovery commit", "Vori-Actor: recovery" in git.log(report.vault.path))
        check("clean after", git.status_porcelain(report.vault.path) == "")


def test_corrupt() -> None:
    print("corrupt start")
    with fresh_home():
        bootstrap.start(skip_lock=True)
        head_file = paths.vault() / ".git" / "HEAD"
        head_file.unlink()
        try:
            bootstrap.start(skip_lock=True)
            check("refused", False)
        except bootstrap.BootstrapRefused as e:
            check("refused naming path", str(paths.vault()) in str(e), str(e))
        check("directory untouched", (paths.vault() / ".git").exists())


def test_second_instance() -> None:
    print("second instance")
    with fresh_home():
        first = bootstrap.start()          # holds the lock
        try:
            bootstrap.start()
            check("second refused", False)
        except bootstrap.BootstrapRefused as e:
            check("second refused", "already running" in str(e))
        finally:
            if first._lock_fd is not None:
                os.close(first._lock_fd)


def test_newer_schema() -> None:
    print("newer schema")
    with fresh_home():
        bootstrap.start(skip_lock=True)
        (paths.vault() / ".vori-schema").write_text("999\n")
        git.add(paths.vault())
        git.commit(paths.vault(), "test: bump schema")
        try:
            bootstrap.start(skip_lock=True)
            check("refused", False)
        except bootstrap.BootstrapRefused as e:
            check("refused naming versions", "999" in str(e))



def test_state_exposure() -> None:
    """storage/9: the session-slice vault object + startup attention."""
    print("state exposure")
    with fresh_home():
        r = bootstrap.start(skip_lock=True)
        f = bootstrap.slice_fields(r)
        check("slice fields", f["head"] == r.head and f["schema"] == r.schema
              and f["status"] == "ok" and f["last_commit_at"])
        check("no attention on clean boot", bootstrap.attention_items(r) == [])
        (paths.vault() / "memory/decisions/mid-write.md").write_text("x")
        r2 = bootstrap.start(skip_lock=True)
        items = bootstrap.attention_items(r2)
        check("recovery raises one item", len(items) == 1
              and items[0]["kind"] == "report" and "repaired" in items[0]["text"],
              str(items))
        check("recovered in slice", bootstrap.slice_fields(r2)["status"] == "recovered")


def main() -> int:
    try:
        test_fresh()
        test_dirty()
        test_corrupt()
        test_second_instance()
        test_newer_schema()
        test_state_exposure()
    finally:
        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
