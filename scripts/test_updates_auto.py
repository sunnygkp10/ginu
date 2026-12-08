#!/usr/bin/env python3
"""The auto-update setting and `update_set_auto` (§4.5, FR-9).

Three claims, and the first is the one that matters most.

**A fresh vault is off.** `settings/settings.yaml` is written as `{}` at
skeleton time, so "the key is absent" is the state every new install is
in, and it must read as `false`. So must an unreadable or hand-broken
file: the failure mode of guessing wrong is installing software nobody
agreed to.

**The vault is the record, the slice is the mirror.** The write goes
through the vault writer — journalled like any other edit — and the slice
is re-read from the file afterwards, so a failed write leaves the switch
showing what is stored rather than what was clicked.

**The write is a merge.** `settings.yaml` is shared with every other
area; writing `updates.auto_update` must not take `extensions` with it.

    python scripts/test_updates_auto.py
"""

from __future__ import annotations

import pathlib
import sys
import tempfile

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.updates import acts, pen, prefs  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeWriter:
    """The vault writer's one method this module uses. Records what it was
    asked to write and puts it on disk, so the next read sees it."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.calls: list[tuple] = []
        self.fail = False

    def write_sync(self, mutation, *, actor, reason="", summary=None, **kw):
        if self.fail:
            raise RuntimeError("the vault is read-only right now")
        self.calls.append((mutation, actor, reason, summary))
        for rel, text in mutation:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return "abc123"


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def main() -> int:
    print("\n\033[1mthe auto-update setting (§4.5, FR-9)\033[0m\n")

    with tempfile.TemporaryDirectory() as td:
        vault = pathlib.Path(td) / "vault"
        (vault / "settings").mkdir(parents=True)
        # exactly what the skeleton writes (vori/storage/vault.py:42)
        (vault / "settings" / "settings.yaml").write_text("{}\n")

        from vori.storage import paths as storage_paths
        real_vault = storage_paths.vault
        storage_paths.vault = lambda: vault
        try:
            _run(vault)
        finally:
            storage_paths.vault = real_vault

    n = 15
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


def _run(vault: pathlib.Path) -> None:
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()
    settings = vault / "settings" / "settings.yaml"

    # ── the default ───────────────────────────────────────────────────
    check(prefs.auto_update_enabled() is False,
          "a fresh vault reads auto_update as false")
    settings.write_text("extensions: {auto_update: true}\n")
    check(prefs.auto_update_enabled() is False,
          "…and the extensions switch is a different switch, not this one")
    settings.write_text("updates: [not, a, mapping]\n")
    check(prefs.auto_update_enabled() is False,
          "…and a malformed `updates:` reads as off, never as on")
    settings.write_text(": : not yaml : :\n")
    check(prefs.auto_update_enabled() is False,
          "…and an unparseable file reads as off")

    # ── registration mirrors the file onto the slice ──────────────────
    settings.write_text("updates:\n  auto_update: true\n")
    server = FakeServer()
    writer = FakeWriter(vault)
    acts.register(server, writer_get=lambda: writer)
    check("update_set_auto" in server.acts, "the act is registered")
    check(pen.view().get("auto_update") is True,
          "the slice carries the file's value from the first paint, "
          "not false-until-clicked")

    act = server.acts["update_set_auto"]

    # ── the refusals ──────────────────────────────────────────────────
    ok, why = act({})
    check(ok is False and "no value" in why,
          f"a call with no `on` is refused in words ({why!r})")

    # ── off ───────────────────────────────────────────────────────────
    ok, why = act({"on": False})
    check(ok, f"turning it off is accepted ({why!r})")
    check("ask" in why, "…and the answer says what off means: vori asks")
    data = yaml.safe_load(settings.read_text())
    check(data.get("updates", {}).get("auto_update") is False,
          "settings.updates.auto_update is false in the vault")
    check(pen.view().get("auto_update") is False, "…and on the slice")

    # ── on, and the merge ─────────────────────────────────────────────
    settings.write_text("extensions:\n  auto_update: true\nprofile:\n  x: 1\n")
    ok, why = act({"on": True})
    data = yaml.safe_load(settings.read_text())
    check(ok and data.get("updates", {}).get("auto_update") is True,
          "turning it on writes updates.auto_update: true")
    check(data.get("extensions") == {"auto_update": True}
          and data.get("profile") == {"x": 1},
          "…and every other area's settings survived the write")
    check(writer.calls and writer.calls[-1][1] == "user"
          and "updates.auto_update" in writer.calls[-1][2],
          "…through the vault writer, journalled with a reason")

    # ── a write that fails does not lie ───────────────────────────────
    writer.fail = True
    ok, why = act({"on": False})
    check(ok is False and "could not write" in why,
          f"a failed write is refused in words ({why!r})")
    check(pen.view().get("auto_update") is True,
          "…and the switch is put back to what the vault actually holds")

    pen.reset_for_tests()
    runtime.reset()
    CFG.STATE_STORE = False


if __name__ == "__main__":
    sys.exit(main())
