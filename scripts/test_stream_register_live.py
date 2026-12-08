"""The streams register stays live and the per-turn marker reads it whole.

Two faults, one symptom (Home said 54 live streams after the register
changed; the marker said "owned: none; parked: 1" against 3 owned / 42 parked):

  1. a `work stream` verb commits only under `streams/`, and the post-commit
     hook that re-publishes the projects/streams slices ignored that scope;
  2. the marker's flat frontmatter reader refused any record whose long
     `done_when` YAML had folded onto a continuation line, so it skipped
     nearly every real stream.

    python scripts/test_stream_register_live.py
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import nightwatch, streams
from vori.session import projects_sync_wanted
from vori.storage import vault, writer

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'✓' if ok else '✗'} {what}")
    if not ok:
        FAILS.append(what)


tmp = pathlib.Path(tempfile.mkdtemp(prefix="test_stream_live_"))
v = vault.create(tmp / "vault", seed=False)
w = writer.VaultWriter(v)

seen: list[list[str]] = []
w._post_commit.append(lambda paths, _c: seen.append(list(paths)))

LONG = ("requirements, design and tasks written and accepted, and a first "
        "Android build installs and pairs with the Mac over the relay")
streams.write(streams.Stream(name="Android app", slug="android-app", kind="loose",
                             project="", state="owned", owned_at=1.0,
                             parked_at=0.0, body="", done_when=LONG),
              w, actor="test", source="test", reason="own")

print("\nthe hook fires for a stream-only commit")
check(bool(seen) and all(p.startswith("streams/") for p in seen[-1]),
      "the verb's commit touches only streams/")
check(projects_sync_wanted(seen[-1]), "projects_sync_wanted accepts it")
check(not projects_sync_wanted(["notes/x.md"]), "and still ignores unrelated paths")

print("\nthe marker's reader sees a folded done_when")
text = (tmp / "vault" / "streams" / "android-app.md").read_text()
check("\n  " in text.split("---")[1], "fixture really is folded onto a continuation line")
rows, skipped = nightwatch.load_streams(str(tmp / "vault" / "streams"))
check(skipped == 0 and len(rows) == 1, f"record is read, not skipped (skipped={skipped})")
check(bool(rows) and rows[0]["state"] == "owned", "state is owned")
check(bool(rows) and rows[0]["done_when"] == LONG, "folded value rejoined intact")

print()
print("FAIL" if FAILS else "ok")
sys.exit(1 if FAILS else 0)
