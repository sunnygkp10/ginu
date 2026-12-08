#!/usr/bin/env python3
"""A binary file in notes/ must not abort the memory index.

A PNG dropped into the notes folder made `memmeta.reindex()` raise
UnicodeDecodeError, which aborted `_state_register_acts` and, behind it, the
browser feed's start — so no level meter and no pairing QR in the scratchpad.
Run:  uv run scripts/test_memmeta_binary_file.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.state import memmeta  # noqa: E402


def main() -> int:
    fails: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        notes = os.path.join(td, "notes")
        os.makedirs(notes)
        Path(notes, "a.md").write_text("one\ntwo\n", encoding="utf-8")
        Path(notes, "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
        memmeta.NOTES_DIR, memmeta.PRIMERS_DIR = notes, os.path.join(td, "none")
        try:
            memmeta.reindex()
        except Exception as e:  # noqa: BLE001
            fails.append(f"reindex raised on a binary file: {e!r}")
        if memmeta.read_file("shot.png") is not None:
            fails.append("read_file returned content for a binary file")
        if memmeta.read_file("a.md") != ["one", "two"]:
            fails.append("a text file stopped reading")
        if not any(h["name"] == "a.md" for h in memmeta.search("two")):
            fails.append("search lost the text hit")
        ok, _ = memmeta.delete_line("shot.png", 1)
        if ok:
            fails.append("delete_line edited a binary file")
    for f in fails:
        print(f"  ✗ {f}")
    if not fails:
        print("  ✓ a binary file in notes/ is skipped, never fatal")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
