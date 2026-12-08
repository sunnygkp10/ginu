#!/usr/bin/env python3
"""`taskctl work project-edit --repo` reaches the project note.

The CLI parsed `--repo` and the session's `_work_verb` never passed it to
`Work.project_edit`, so the verb answered ok and dropped it.

Run:  python scripts/test_work_project_edit_repo.py
"""
from __future__ import annotations

import contextlib
import io
import os
import pathlib
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from types import SimpleNamespace
        from vori import taskctl, work as work_mod
        from vori.session import VoiceSession
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        work = work_mod.Work(vault=v, writer=w, index=idx, board_open=lambda s: 0)
        ok, slug = work.project_create(name="Retry", problem="Move the retry queue.")
        session = SimpleNamespace(_work=work)

        def ctl(*argv: str) -> int:
            real = taskctl.request
            taskctl.request = lambda payload: VoiceSession._work_verb(session, payload)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    return taskctl.main(list(argv))
            finally:
                taskctl.request = real

        rc = ctl("work", "project-edit", slug, "--repo", "github.com/acme/api")
        check("project-edit --repo exits ok", rc == 0, str(rc))
        check("the repo lands in the project note",
              str((work.project(slug) or {}).get("repo") or "") == "github.com/acme/api",
              str((work.project(slug) or {}).get("repo")))
        check("…and in the file on disk",
              "github.com/acme/api" in v.read(work_mod.project_path(slug)))
        rc = ctl("work", "project-edit", slug, "--repo", "")
        check("an empty --repo clears it",
              not (work.project(slug) or {}).get("repo"))
        res = VoiceSession._work_verb(session, {"action": "project-edit", "slug": slug,
                                                "repo": "/tmp/a/path"})
        check("a path is refused, not silently accepted", res.get("ok") is False, str(res))
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
