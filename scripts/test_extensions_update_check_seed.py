#!/usr/bin/env python3
"""extensions/task 3.1 — vori seeds `trigger:update-check` once, ever
(`vori/extensions/update_check.py:register`, wired from
`vori/extensions/boot.py:_seed_update_check`).

vori may seed the update-check trigger unasked, the
same way it already seeds nine vault directories on first boot — but
unlike the six system agents, it must be an ordinary, visible item the
user can disable and **delete**, not one of vori's own locked ones. Three
build notes, each guarded here:

  - seed it once, on first boot only — the definition lands on disk,
    `system: false`, `source.kind: "vori"`, and the durable marker in
    `settings.yaml` is set
  - never re-seed on a later boot — calling `register()` again does not
    even touch the file, let alone rewrite it, though the in-memory
    callback is re-wired every time (it has to be: that part is process
    memory and does not survive a restart on its own)
  - never re-seed after the user deletes it — the marker, not the file's
    own presence, is what `register()` trusts; a boot with the file gone
    and the marker set leaves it gone

Also checked: SR-2 (the update check itself) really was inert before this
— nothing in `boot.wire()` called `update_check.register()` — and the
seeded trigger's callback actually reaches `run_check`.

Run:  python scripts/test_extensions_update_check_seed.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = pathlib.Path(__file__).resolve().parent.parent
FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _wire_calls_update_check_register() -> bool:
    """SR-2's own inertness, confirmed from the source rather than assumed:
    does `boot.wire()`'s body actually reach `update_check.register`
    before this task, or after it? A source grep rather than an AST walk
    is enough — this only needs to catch the call disappearing again, not
    understand `wire()`'s shape."""
    src = (ROOT / "vori" / "extensions" / "boot.py").read_text()
    return "update_check.register()" in src


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import triggers as engine_mod
        from vori.extensions import boot as ext_boot
        from vori.extensions import triggers as trigger_defs
        from vori.extensions import update_check as uc
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths
        from vori.storage.writer import VaultWriter

        print("SR-2 is wired from boot.py now (it was deliberately not, before task 3.1)")
        check("boot.py's source calls update_check.register()",
              _wire_calls_update_check_register())
        check("_seed_update_check is called from wire(), not left as a stub",
              "_seed_update_check(b)" in
              (ROOT / "vori" / "extensions" / "boot.py").read_text())

        report = bootstrap.start(skip_lock=True)
        vault = storage_paths.vault()
        writer = VaultWriter(report.vault)
        trigger_path = vault / "extensions" / "triggers" / "update-check.yaml"

        print("\nfirst boot: seeds it, deletable, and marks itself seeded")
        check("not seeded yet", uc._seeded() is False)
        check("no definition on disk yet", not trigger_path.exists())
        uc.register()
        row = trigger_defs.get_trigger(uc.SLUG)
        check("the definition landed", row is not None, row)
        check("system: false — visible, disableable, deletable",
              row is not None and row.get("system") is False, row)
        check("source.kind: vori — still marked as vori's own, not the user's",
              row is not None and (row.get("source") or {}).get("kind") == "vori",
              row)
        check("a real schedule source, daily by default",
              row is not None and row.get("trigger_source", {}).get("kind") == "schedule",
              row)
        check("the callback reached the engine",
              engine_mod._system_callbacks.get(uc.SLUG) is not None)
        check("the seeded marker is now set", uc._seeded() is True)

        print("\nsecond boot: does not re-seed")
        # A real second boot forgets the in-memory callback (a fresh
        # process) but the marker and the file both survive on disk.
        engine_mod.unregister_system_trigger(uc.SLUG)
        before_bytes = trigger_path.read_bytes()
        before_mtime_ns = trigger_path.stat().st_mtime_ns
        uc.register()
        check("the file is byte-for-byte unchanged",
              trigger_path.read_bytes() == before_bytes)
        check("...and its mtime is untouched — register() did not even "
              "attempt the write, not merely a no-op write",
              trigger_path.stat().st_mtime_ns == before_mtime_ns)
        check("the callback is wired again regardless — that part must "
              "run every boot",
              engine_mod._system_callbacks.get(uc.SLUG) is not None)
        check("still seeded", uc._seeded() is True)

        print("\nafter deletion: never comes back")
        engine_mod.unregister_system_trigger(uc.SLUG)
        trigger_defs.delete_trigger(uc.SLUG, writer=writer, actor="test")
        check("deleting it succeeds — system: false is not "
              "delete_trigger's lock", trigger_defs.get_trigger(uc.SLUG) is None)
        check("gone from disk", not trigger_path.exists())
        check("the marker survives the deletion — it lives in settings.yaml, "
              "not beside the trigger file", uc._seeded() is True)
        uc.register()
        check("still gone — register() trusts the marker, not "
              "\"does the file exist\"", trigger_defs.get_trigger(uc.SLUG) is None)
        check("the callback is wired even though the definition is gone — "
              "a deleted trigger still shows SR-2 is alive if the user re-adds one",
              engine_mod._system_callbacks.get(uc.SLUG) is not None)

        print("\nSR-2's callback is the real check, not a stand-in")
        # Patched before the next `register()` call, not after: the
        # callback the engine holds is the function object handed over at
        # registration time, so replacing `uc.run_check` afterwards would
        # prove nothing about what is actually wired.
        calls: list[str] = []
        orig = uc.run_check
        uc.run_check = lambda **kw: (calls.append("ran"), {"outcome": "started"})[1]
        try:
            engine_mod.unregister_system_trigger(uc.SLUG)
            uc.register()
            callback, owner = engine_mod._system_callbacks[uc.SLUG]
            check("the wired owner is update_check", owner == uc.OWNER, owner)
            callback()
            check("the wired callback is run_check itself", calls == ["ran"], calls)
        finally:
            uc.run_check = orig

        print()
        if FAILED:
            print(f"{FAILED} check(s) FAILED")
            return 1
        print("ALL PASS")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
