#!/usr/bin/env python3
"""mem/1 — the note model, scopes and slugs.

Guards (memory spec §1–§2):
  - a new note round-trips render→parse; created == last_confirmed,
    confirmations 1; path derives from scope + slugged title
  - scope validation: the five legal shapes pass, everything else
    refuses (a new top level is a schema migration, not a write)
  - slugs are deterministic, bounded, filesystem-safe
  - ids are unique and sortable-by-creation shaped
  - touch() moves last_confirmed and confirmations, never created

Run:  .venv/bin/python scripts/test_memory_notes.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    print("new note + round-trip")
    n = notes.new_note(scope="projects/vori", kind="decision",
                       title="Transport is WebSocket-primary, WebRTC audio-only",
                       body="WebSocket on /ws carries state.",
                       actor="user", ref="session_01", tags=["transport"])
    check("created == last_confirmed", n.meta.created == n.meta.last_confirmed)
    check("confirmations 1", n.meta.confirmations == 1)
    check("path", n.path == "memory/projects/vori/transport-is-websocket-primary-webrtc-audio-only.md",
          n.path)
    n2 = notes.parse(n.render())
    check("round-trip", n2.meta == n.meta and n2.body.strip() == n.body.strip())
    check("embed text", notes.embed_text(n).startswith(n.meta.title + "\n"))

    print("scopes")
    for good in ["about-me", "conventions", "decisions", "products/ai-digest",
                 "projects/vori"]:
        try:
            notes.check_scope(good)
            check(f"pass {good}", True)
        except notes.BadScope:
            check(f"pass {good}", False)
    for bad in ["", "random", "projects", "projects/", "projects/Vori",
                "memory/decisions", "decisions/sub", "projects/a/b", "../x"]:
        try:
            notes.check_scope(bad)
            check(f"refuse {bad!r}", False)
        except notes.BadScope:
            check(f"refuse {bad!r}", True)

    print("slugs + ids")
    check("slug deterministic", notes.slugify("Hello,  World! —ok") == "hello-world-ok")
    check("slug bounded", len(notes.slugify("x" * 500)) <= 60)
    check("slug empty title", notes.slugify("!!!") == "note")
    ids = {notes.mint_id() for _ in range(200)}
    check("ids unique", len(ids) == 200)
    check("ids shaped", all(i.startswith("mem_") and len(i) == 27 for i in ids),
          next(iter(ids)))

    print("touch")
    before = n.meta.model_dump()
    after = notes.touch(before, now="2026-12-01T00:00:00Z")
    check("last_confirmed moves", after["last_confirmed"] == "2026-12-01T00:00:00Z")
    check("confirmations +1", after["confirmations"] == 2)
    check("created immutable", after["created"] == before["created"])

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
