#!/usr/bin/env python3
"""What's-new tours from CHANGELOG tags (scripts/whats_new.py, design §5).

  - tagged Added/Changed bullets of released versions only, newest first;
    `none`, untagged, Fixed/Security and [Unreleased] never appear
  - the committed vori-web/src/tours/whats-new.generated.json is in sync
    with CHANGELOG.md, and `--check` goes red the moment it is not

Run:  python scripts/test_whats_new.py
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import whats_new  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


CL = """# Changelog

## [Unreleased]

### Added

- Not shipped. <!-- tour: home -->

## [0.2.0] — 2026-09-22

### Added

- Old thing. <!-- tour: memory -->

## [0.10.0] — 2026-10-02

### Added

- Shown. <!-- tour: profile -->
- Hidden on purpose. <!-- tour: none -->
- Untagged.

### Fixed

- A fix. <!-- tour: tasks -->

### Changed

- Round avatar. <!-- tour: anchor=avatar-rail -->
"""


def main() -> int:
    print("building")
    got = whats_new.build(CL)
    check("released versions only, newest by SemVer first",
          [v["version"] for v in got] == ["0.10.0", "0.2.0"], str(got))
    steps = got[0]["steps"]
    check("only tagged Added/Changed bullets, in order",
          [s["text"] for s in steps] == ["Shown.", "Round avatar."], str(steps))
    check("targets carried through",
          steps[0]["target"] == {"surface": "profile"}
          and steps[1]["target"] == {"anchor": "avatar-rail"})

    print("the committed file")
    check("whats-new.generated.json is in sync with CHANGELOG.md",
          whats_new.main(["--check"]) == 0)
    with tempfile.TemporaryDirectory() as d:
        cl = pathlib.Path(d) / "CHANGELOG.md"
        out = pathlib.Path(d) / "out.json"
        cl.write_text(CL, encoding="utf-8")
        whats_new.main(["--changelog", str(cl), "--out", str(out)])
        check("--check passes on a fresh write",
              whats_new.main(["--check", "--changelog", str(cl), "--out", str(out)]) == 0)
        cl.write_text(CL.replace("- Shown.", "- Shown, reworded."), encoding="utf-8")
        check("--check goes red when the CHANGELOG moves on",
              whats_new.main(["--check", "--changelog", str(cl), "--out", str(out)]) == 1)
    print()
    print("all passed" if not FAILED else f"{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
