#!/usr/bin/env python3
"""CHANGELOG.md → the what's-new tours (guided-tours design §5).

Reuses the release-notes parser, so a what's-new step is the release's own
words: every tagged Added/Changed bullet of every released version, newest
first, as `vori-web/src/tours/whats-new.generated.json`. Untagged bullets
and `<!-- tour: none -->` ones are left out (preflight refuses the former
at release time); Fixed and Security are never toured; `[Unreleased]` is
not a version and is left out until a release renames it.

    python3 scripts/whats_new.py           # write the file
    python3 scripts/whats_new.py --check   # exit 1 if it is stale

`--check` is the `vori-types/generate.py` pattern: the generated file is
committed, and a stale one fails the build rather than shipping old words.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_notes as notes  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT = REPO_ROOT / "vori-web" / "src" / "tours" / "whats-new.generated.json"


def build(text: str) -> list[dict]:
    versions = []
    for section in notes.parse(text):
        if not section.is_version:
            continue
        steps = [{"text": b.text, "target": b.target, "category": b.category}
                 for b in notes.tour_bullets(section.body) if b.target]
        versions.append({"version": section.name, "date": section.date,
                         "steps": steps})
    versions.sort(key=lambda v: notes.semver_key(v["version"]), reverse=True)
    return versions


def render(text: str) -> str:
    return json.dumps({"_generated_by": "scripts/whats_new.py — do not edit",
                       "versions": build(text)},
                      indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--changelog", type=Path, default=notes.CHANGELOG)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    want = render(args.changelog.read_text(encoding="utf-8"))
    if args.check:
        have = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if have != want:
            print(f"{args.out} is stale against {args.changelog.name} — run "
                  f"python3 scripts/whats_new.py", file=sys.stderr)
            return 1
        print("whats-new in sync")
        return 0
    args.out.write_text(want, encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
