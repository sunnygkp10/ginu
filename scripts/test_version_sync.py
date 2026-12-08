#!/usr/bin/env python3
"""One version, no silent drift (updates-and-distribution §1).

Drives `scripts/sync_version.py` against a throwaway copy of the four
real files (the source of record plus its three derived copies), so the
"a disagreeing build fails" claim is tested by making one disagree on
purpose rather than by reading the code.

    python scripts/test_version_sync.py
"""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import sync_version  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class Sandbox:
    """The four real files, copied somewhere writable, with
    `sync_version`'s module-level paths pointed at the copies."""

    def __init__(self, td: str) -> None:
        self.root = pathlib.Path(td)
        self.source = self.root / "vori" / "__init__.py"
        self.cargo = self.root / "vori-desktop" / "src-tauri" / "Cargo.toml"
        self.pkg = self.root / "vori-web" / "package.json"
        self.desktop_pkg = self.root / "vori-desktop" / "package.json"
        for dest, src in ((self.source, ROOT / "vori" / "__init__.py"),
                          (self.cargo, ROOT / "vori-desktop" / "src-tauri"
                           / "Cargo.toml"),
                          (self.pkg, ROOT / "vori-web" / "package.json"),
                          (self.desktop_pkg, ROOT / "vori-desktop"
                           / "package.json")):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        self._saved = (sync_version.ROOT, sync_version.SOURCE,
                       sync_version.CARGO_TOML, sync_version.WEB_PACKAGE_JSON,
                       sync_version.DESKTOP_PACKAGE_JSON)
        sync_version.ROOT = self.root
        sync_version.SOURCE = self.source
        sync_version.CARGO_TOML = self.cargo
        sync_version.WEB_PACKAGE_JSON = self.pkg
        sync_version.DESKTOP_PACKAGE_JSON = self.desktop_pkg

    def restore(self) -> None:
        (sync_version.ROOT, sync_version.SOURCE, sync_version.CARGO_TOML,
         sync_version.WEB_PACKAGE_JSON,
         sync_version.DESKTOP_PACKAGE_JSON) = self._saved

    def set_record(self, version: str) -> None:
        text = self.source.read_text(encoding="utf-8")
        self.source.write_text(
            sync_version._VERSION_RE.sub(
                f'__version__ = "{version}"', text, count=1),
            encoding="utf-8")

    def cargo_version(self) -> str:
        m = sync_version._CARGO_RE.search(
            self.cargo.read_text(encoding="utf-8"))
        return m.group("version") if m else ""

    def pkg_version(self) -> str:
        return json.loads(self.pkg.read_text(encoding="utf-8"))["version"]

    def desktop_pkg_version(self) -> str:
        return json.loads(
            self.desktop_pkg.read_text(encoding="utf-8"))["version"]


def _with_version(text: str, version: str) -> str:
    """`text` with only its top-level version swapped, whatever it was."""
    return sync_version._PACKAGE_JSON_RE.sub(
        lambda m: m.group("head") + version + m.group("tail"), text, count=1)


def main() -> int:
    print("\n\033[1mone version, no silent drift (§1)\033[0m\n")

    # 1.1 — the Tauri copy is gone, not synced. A copy that does not exist
    # cannot drift, so this is an assertion about absence.
    conf = json.loads(
        (ROOT / "vori-desktop" / "src-tauri" / "tauri.conf.json")
        .read_text(encoding="utf-8"))
    check("version" not in conf,
          "tauri.conf.json carries no version field at all")

    # 1.3 — the check is in the build chain, beside the generate:check it
    # copies. Asserted on the manifest rather than by running `pnpm build`,
    # which would need an install and would build the whole web app.
    scripts = json.loads(
        (ROOT / "package.json").read_text(encoding="utf-8"))["scripts"]
    check(scripts.get("version:check") == "python3 scripts/sync_version.py "
          "--check",
          "package.json exposes version:check, like generate:check")
    check("pnpm run version:check" in scripts.get("build", ""),
          "the build chain runs it before building the web app")
    check(scripts["build"].index("version:check")
          < scripts["build"].index("vori-web build"),
          "…and runs it before, not after, so a drifting build never starts")

    with tempfile.TemporaryDirectory() as td:
        box = Sandbox(td)
        try:
            check(sync_version.version_of_record() == "0.1.0"
                  or bool(sync_version.version_of_record()),
                  "the version of record is read from vori/__init__.py")

            # In sync to begin with — the real files, as committed.
            check(sync_version.main(["sync_version.py", "--check"]) == 0,
                  "--check passes when all three agree")

            # One file made to disagree on purpose.
            box.set_record("9.9.9")
            check(sync_version.main(["sync_version.py", "--check"]) == 1,
                  "--check fails when Cargo.toml disagrees with the record")

            # And the write path fixes exactly that.
            check(sync_version.main(["sync_version.py"]) == 0,
                  "the write pass reports success")
            check(box.cargo_version() == "9.9.9",
                  "Cargo.toml's [package] version is written from the record")
            check(box.pkg_version() == "9.9.9",
                  "vori-web/package.json's version is written from the record")
            check(box.desktop_pkg_version() == "9.9.9",
                  "vori-desktop/package.json's version is written from the "
                  "record — the copy Tauri never reads but nothing else "
                  "checked either, until now")
            check(sync_version.main(["sync_version.py", "--check"]) == 0,
                  "--check passes again once they have been written")

            # The anchored Cargo substitution must not have touched a
            # dependency's own `version = "…"`.
            cargo_text = box.cargo.read_text(encoding="utf-8")
            check('tauri = { version = "2.3"' in cargo_text,
                  "a dependency's own version is left alone")
            check(cargo_text.count('version = "9.9.9"') == 1,
                  "exactly one line in Cargo.toml carries the new version")

            # package.json is edited, not re-emitted: everything else about
            # the file is byte-identical to the original.
            # The committed version is read from each file, never assumed:
            # the files carry whatever the last release left in them.
            original = (ROOT / "vori-web" / "package.json").read_text(
                encoding="utf-8")
            check(box.pkg.read_text(encoding="utf-8")
                  == _with_version(original, "9.9.9"),
                  "package.json is edited in place, not reformatted")

            original_desktop = (
                ROOT / "vori-desktop" / "package.json").read_text(
                encoding="utf-8")
            check(box.desktop_pkg.read_text(encoding="utf-8")
                  == _with_version(original_desktop, "9.9.9"),
                  "vori-desktop/package.json is edited in place too")
        finally:
            box.restore()

    n = 15
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
