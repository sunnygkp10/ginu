#!/usr/bin/env python3
"""The shared theme setting (vori/appearance.py).

One value per install: stored in the vault's settings.yaml, mirrored onto
`settings.appearance`, so a change from any screen reaches every client
through the slice push, and a restart (a fresh runtime over the same
vault) still has it.

    python scripts/test_appearance.py
"""

from __future__ import annotations

import pathlib
import sys
import tempfile

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import appearance  # noqa: E402
from vori.state import runtime, settingspen  # noqa: E402
from vori.storage import paths as storage_paths  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'✓' if ok else '✗'} {what}")
    if not ok:
        FAILS.append(what)


class FakeWriter:
    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.fail = False

    def write_sync(self, mutation, *, actor, reason="", summary=None, **kw):
        if self.fail:
            raise RuntimeError("read-only")
        for rel, text in mutation:
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def slice_theme():
    data, _ = runtime.get().snapshot("settings")
    return (data.get("appearance") or {}).get("theme", "<absent>")


def test_new_ids_accepted() -> None:
    """Design-system §5.4: the two bases, six accents and system:<accent> need
    no backend change. All 18 new ids pass the validator as they are."""
    accents = ["iris", "sky", "teal", "ember", "rose", "graphite"]
    ids = [f"{base}-{a}" for base in ("light", "dark") for a in accents]
    ids += [f"system:{a}" for a in accents]
    print("the validator accepts every new theme id")
    check(len(ids) == 18 and len(set(ids)) == 18, "18 distinct new ids")
    for theme_id in ids:
        check(appearance.valid(theme_id), f"{theme_id} is accepted")
    print("and still refuses what is not an id")
    for bad in ("", "Dark-Iris", "dark iris", "system:", "dark_iris", "-dark", None, 3):
        check(not appearance.valid(bad), f"{bad!r} is refused")


def main() -> int:
    test_new_ids_accepted()
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        storage_paths.vault = lambda: root          # type: ignore[assignment]
        writer = FakeWriter(root)
        (root / "settings").mkdir(parents=True)
        (root / "settings/settings.yaml").write_text("{}\n")
        runtime.reset()
        settingspen.reset_for_tests()
        runtime.get()

        print("nothing stored reads as None, never a default")
        check(appearance.stored_theme() is None, "fresh vault: None")

        server = FakeServer()
        appearance.register(server, writer_get=lambda: writer)
        act = server.acts["appearance_set_theme"]
        check(slice_theme() is None, "slice mirrors 'nothing stored'")

        print("a set reaches the slice every client reads, and the vault")
        ok, _ = act({"theme": "cherry"})
        check(ok and slice_theme() == "cherry", "slice carries the new theme")
        check(yaml.safe_load((root / "settings/settings.yaml").read_text())
              ["appearance"]["theme"] == "cherry", "vault has it")

        print("follow-system shares the family")
        ok, _ = act({"theme": "system:tide"})
        check(ok and slice_theme() == "system:tide", "system:<family> stored whole")

        print("merge, not clobber")
        (root / "settings/settings.yaml").write_text(
            yaml.safe_dump({"updates": {"auto_update": True}, "appearance": {"theme": "grove"}}))
        ok, _ = act({"theme": "paper"})
        data = yaml.safe_load((root / "settings/settings.yaml").read_text())
        check(ok and data["updates"]["auto_update"] is True, "other areas kept")

        print("refusals")
        for bad in (None, "", "../x", "Cherry Dark", 3, "system:", "a" * 200):
            ok, _ = act({"theme": bad})
            check(not ok, f"refuses {bad!r}")
        check(slice_theme() == "paper", "a refusal leaves the stored theme")
        writer.fail = True
        ok, _ = act({"theme": "tide"})
        check(not ok and slice_theme() == "paper", "failed write leaves the mirror on the file's value")
        writer.fail = False

        print("a restart keeps it")
        settingspen.reset_for_tests()
        runtime.reset()
        runtime.get()
        appearance.register(FakeServer(), writer_get=lambda: writer)
        check(appearance.stored_theme() == "paper", "a fresh session reads the stored value")
        check(slice_theme() == "paper", "and mirrors it from boot")

        print("a damaged file reads as nothing stored")
        (root / "settings/settings.yaml").write_text("appearance: [oops")
        check(appearance.stored_theme() is None, "unreadable yaml → None")

    print()
    if FAILS:
        print(f"{len(FAILS)} failed")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
