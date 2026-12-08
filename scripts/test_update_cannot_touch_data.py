#!/usr/bin/env python3
"""An update cannot reach anything the user owns (§5.5, FR-17's data half).

This is true by construction today: a Tauri update replaces the `.app`
bundle and nothing else, and every durable thing vori holds lives under
`~/.vori` (or `$VORI_HOME`), which is not inside any bundle. That is
precisely why it needs a test — a fact that is true by accident of layout
is one refactor away from being false, and nothing else in the repo
asserts it.

Two independent guards, and the test holds both:

1. **Location.** Every root `vori/storage/paths.py` resolves — vault,
   models, cache, recordings, and the machine-local JSON beside them —
   sits under `home()`, and `home()` is never inside a `.app`. An
   installer writes inside the bundle; the bundle and the store do not
   overlap, in either direction.
2. **Packaging.** The hygiene gate's "no models" check (phase 7, FR-16)
   refuses a release whose artefact carries model weights at all, so a
   packaging mistake cannot turn a 1 GB update into a 4 GB one that also
   ships a copy of somebody's cache.

    python scripts/test_update_cannot_touch_data.py
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.storage import paths  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def load_gate():
    """The gate is a script, not a package — import it by path."""
    spec = importlib.util.spec_from_file_location(
        "release_gate", ROOT / "scripts" / "release_gate.py")
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: `@dataclasses.dataclass` resolves annotations
    # through `sys.modules[cls.__module__]`, and a module that is not there
    # yet raises inside the decorator.
    sys.modules["release_gate"] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    print("\n\033[1man update cannot touch user data (§5.5, FR-17)\033[0m\n")

    # ── 1. location ───────────────────────────────────────────────────
    # The roots §5.5 tabulates, by the accessor that owns each of them.
    roots = {
        "vault": paths.vault,
        "models": paths.models,
        "cache": paths.cache,
        "recordings": paths.recordings,
        "logs": paths.logs,
        "local.json": paths.local_json,
        "shells.json": paths.shells_json,
    }

    # A bundle an installer might write into, and a store beside it. The
    # real installer target is /Applications/vori.app; the point being
    # made is about containment, so it is made with paths that exist.
    with tempfile.TemporaryDirectory() as td:
        app = pathlib.Path(td) / "Applications" / "vori.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        store = pathlib.Path(td) / "home" / ".vori"
        store.mkdir(parents=True)

        os.environ["VORI_HOME"] = str(store)
        try:
            home = paths.home().resolve()
            check(home == store.resolve(), "home() follows VORI_HOME")
            for name, fn in roots.items():
                p = pathlib.Path(str(fn())).resolve()
                inside_home = str(p).startswith(str(home) + os.sep)
                inside_app = str(p).startswith(str(app.resolve()) + os.sep)
                check(inside_home and not inside_app,
                      f"{name} resolves under the store and outside the bundle")

            # …and the other direction: nothing an installer writes lands
            # in the store. An installer's whole reach is the bundle.
            written = app / "Contents" / "MacOS" / "vori"
            written.write_text("the new binary")
            check(not str(written.resolve()).startswith(str(home) + os.sep),
                  "what the installer writes is not under the store either — "
                  "the two do not overlap in either direction")
        finally:
            os.environ.pop("VORI_HOME", None)

    # The default, with no override: still outside any bundle. This is the
    # one that matters on a real machine, where nobody sets VORI_HOME.
    default = paths.home().resolve()
    check(".app" not in str(default),
          f"the default store is outside any .app ({default})")

    # ── 2. packaging ──────────────────────────────────────────────────
    gate = load_gate()
    with tempfile.TemporaryDirectory() as td:
        app = pathlib.Path(td) / "vori.app"
        res = app / "Contents" / "Resources"
        res.mkdir(parents=True)
        ctx = gate.GateContext(
            app_path=app, manifest_path=pathlib.Path("/dev/null"), manifest={},
            tauri_manifest_path=None, dmg_path=None, platform="darwin",
            info_panel_source=pathlib.Path("/dev/null"))

        check(gate.check_no_models(ctx).status == "pass",
              "a clean bundle passes the gate's no-models check")

        weights = res / "models" / "whisper"
        weights.mkdir(parents=True)
        (weights / "model.safetensors").write_bytes(b"x")
        result = gate.check_no_models(ctx)
        check(result.status == "fail",
              "a bundle that swept up model weights is REFUSED — the gate is "
              "the independent guard, not the paths module")
        check(any("model.safetensors" in f.path for f in result.findings),
              "…and the refusal names the file")

    n = 13
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
