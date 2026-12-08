"""Stream record format and streams.all() (step 5a).

    python scripts/test_streams_module.py
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import streams
from vori.storage import vault, writer

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mstream record format and streams.all() (step 5a)\033[0m\n")

    # Create a temporary vault for testing
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="test_streams_"))
    try:
        vault_dir = tmpdir / "vault"
        vault_dir.mkdir(parents=True, exist_ok=True)
        v = vault.create(vault_dir, seed=False)
        w = writer.VaultWriter(v)

        # 1. Create a fixture stream
        stream1 = streams.Stream(
            name="my-project",
            slug="my-project",
            kind="project",
            project="my-project",
            state="owned",
            owned_at=1234567890.0,
            parked_at=0.0,
            body="Working on the main project",
        )

        # Write the stream via vault writer
        commit = streams.write(
            stream1,
            w,
            actor="test",
            source="test",
            reason="creating fixture",
        )
        check(commit, "write returns a commit hash")
        check(len(commit) == 40, f"commit hash is 40 chars (got {len(commit)})")

        # 2. Verify file exists in vault
        vault_path = tmpdir / "vault" / "streams" / "my-project.md"
        check(vault_path.exists(), "stream file created in vault")

        # 3. Read back and verify roundtrip
        content = vault_path.read_text()
        check("name: my-project" in content, "frontmatter contains name")
        check("slug: my-project" in content, "frontmatter contains slug")
        check("kind: project" in content, "frontmatter contains kind")
        check("state: owned" in content, "frontmatter contains state")
        check(
            "Working on the main project" in content,
            "body is preserved",
        )

        # 4. Test streams.all() with custom vault path
        import os
        old_home = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = str(tmpdir)
        try:
            all_streams = streams.all()
            check(len(all_streams) == 1, "streams.all() finds one stream")
            s = all_streams[0]
            check(s.name == "my-project", "parsed name matches")
            check(s.slug == "my-project", "parsed slug matches")
            check(s.kind == "project", "parsed kind matches")
            check(s.state == "owned", "parsed state matches")
            check(s.owned_at == 1234567890.0, "parsed owned_at matches")
            check(s.parked_at == 0.0, "parsed parked_at matches")
            check(
                s.body == "Working on the main project",
                "parsed body matches",
            )

            # 5. Create another stream and verify list
            stream2 = streams.Stream(
                name="loose-task",
                slug="loose-task",
                kind="loose",
                project="",
                state="parked",
                owned_at=0.0,
                parked_at=1234567900.0,
                body="A parked loose task",
            )
            streams.write(stream2, w, actor="test")

            all_streams = streams.all()
            check(len(all_streams) == 2, "streams.all() finds two streams")
            check(
                any(s.slug == "loose-task" for s in all_streams),
                "second stream appears in list",
            )

            # 6. Verify vault commits were made
            from vori.storage import git
            history = git.log(vault_dir, max_count=5)
            check(
                "stream: my-project" in history,
                "vault has commit for first stream",
            )
            check(
                "stream: loose-task" in history,
                "vault has commit for second stream",
            )

            # ---------------------------------------------------------
            # The three fields of the owned-work register.
            # ---------------------------------------------------------
            print()

            # A file written before they existed must still parse.
            legacy = vault_dir / "streams" / "legacy.md"
            legacy.write_text(
                "---\nname: Legacy\nslug: legacy\nkind: loose\n"
                "project: ''\nstate: owned\nowned_at: 1111.0\n"
                "parked_at: 0.0\n---\n\nwritten before the new fields\n")
            old_rec = next(x for x in streams.all() if x.slug == "legacy")
            check(old_rec.done_at == 0.0, "an old file defaults done_at to 0")
            check(old_rec.done_when == "", "an old file defaults done_when to ''")
            check(old_rec.touched_at == 1111.0,
                  f"an old file falls back to owned_at for touched_at "
                  f"(got {old_rec.touched_at})")

            # A done_when with a colon in it is the ordinary case, and yaml
            # quotes it. It must survive the round trip intact.
            tricky = ("deployed to beta: the shipped app signs in, "
                      "end to end")
            s3 = streams.Stream(
                name="Beta sign-in", slug="beta-sign-in", kind="loose",
                project="", state="owned", owned_at=2000.0, parked_at=0.0,
                body="the beta sign-in work", done_at=0.0,
                done_when=tricky, touched_at=2500.0)
            streams.write(s3, w, actor="test")
            back = next(x for x in streams.all() if x.slug == "beta-sign-in")
            check(back.done_when == tricky,
                  f"a done_when containing ':' round-trips (got {back.done_when!r})")
            check(back.touched_at == 2500.0, "touched_at round-trips")
            check(back.done_at == 0.0, "done_at round-trips")

            # `done` is a real state now, and a done stream keeps its slug.
            back.state, back.done_at = streams.DONE, 3000.0
            streams.write(back, w, actor="test")
            closed = next(x for x in streams.all() if x.slug == "beta-sign-in")
            check(closed.state == "done", "state accepts done")
            check(closed.done_at == 3000.0, "done_at is written")
            check(closed.slug == "beta-sign-in",
                  "a closed stream keeps its immutable id (0035)")
            check((vault_dir / "streams" / "beta-sign-in.md").exists(),
                  "...and its file: never deleted, so a wrong call is "
                  "reversible")
            check(closed.done_when == tricky,
                  "...and its done_when, so the call can be argued with")

        finally:
            if old_home is not None:
                os.environ["VORI_HOME"] = old_home
            else:
                os.environ.pop("VORI_HOME", None)

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # Summary
    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} checks failed:\033[0m")
        for fail in FAILS:
            print(f"  - {fail}")
        return 1
    else:
        print("\033[32m✓ all checks passed\033[0m\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
