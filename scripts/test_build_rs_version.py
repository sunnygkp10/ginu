#!/usr/bin/env python3
"""The build.rs version-agreement gate (updates-and-distribution §1.3).

Two layers, because the claim has two halves:

1. `version_check.rs`'s own `#[cfg(test)]` unit tests, compiled with
   `rustc --test`. They pin the decision table — agrees, no source,
   unparseable, disagrees — without a toolchain's worth of Tauri.
2. The real `build.rs`, compiled against a one-line `tauri_build` stub
   and actually run, with `CARGO_MANIFEST_DIR` pointed at a throwaway
   tree. This is what proves the gate fires: a tree whose Python version
   disagrees makes the build script panic and name both values, and a
   tree with no `vori/` directory emits `cargo:warning` and exits 0.

Needs `rustc` on PATH. Without it nothing here can be verified, and the
test says so loudly and exits 0 rather than pretending — a Python-only
checkout cannot build the desktop shell either way.

    python scripts/test_build_rs_version.py
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC_TAURI = ROOT / "vori-desktop" / "src-tauri"

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _rustc(args: list[str], cwd: pathlib.Path) -> subprocess.CompletedProcess:
    return subprocess.run(["rustc", *args], cwd=cwd, capture_output=True,
                          text=True, timeout=180)


def toolchain_reason(tmp: pathlib.Path) -> str:
    """'' when rustc can actually build and link something, otherwise the
    reason it cannot, in rustc's own words.

    Asked before anything else so a toolchain that is broken for reasons
    of its own — on this Mac, an Xcode whose licence has not been agreed
    to, which takes the linker's SDK with it — reads as "nothing was
    verified" rather than as "the version gate is wrong". Two very
    different messages to wake up to."""
    probe = tmp / "probe.rs"
    probe.write_text("fn main() {}\n", encoding="utf-8")
    built = _rustc(["--edition", "2021", "-o", str(tmp / "probe"),
                    str(probe)], cwd=tmp)
    if built.returncode == 0:
        return ""
    return " ".join(built.stderr.split())[:300]


def unit_tests(tmp: pathlib.Path) -> None:
    """Layer 1 — version_check.rs on its own."""
    out = tmp / "version_check_tests"
    built = _rustc(["--test", "--edition", "2021", "-o", str(out),
                    str(SRC_TAURI / "version_check.rs")], cwd=tmp)
    if built.returncode != 0:
        check(False, "version_check.rs compiles"
                     f" — rustc said: {built.stderr.strip()[:300]}")
        return
    check(True, "version_check.rs compiles")
    run = subprocess.run([str(out)], capture_output=True, text=True,
                         timeout=120)
    passed = "test result: ok." in run.stdout
    check(passed, "version_check.rs's own unit tests pass"
                  + ("" if passed else f" — {run.stdout.strip()[-400:]}"))

    out = tmp / "legal_check_tests"
    built = _rustc(["--test", "--edition", "2021", "-o", str(out),
                    str(SRC_TAURI / "legal_check.rs")], cwd=tmp)
    if built.returncode != 0:
        check(False, "legal_check.rs compiles"
                     f" — rustc said: {built.stderr.strip()[:300]}")
        return
    check(True, "legal_check.rs compiles")
    run = subprocess.run([str(out)], capture_output=True, text=True,
                         timeout=120)
    passed = "test result: ok." in run.stdout
    check(passed, "legal_check.rs's own unit tests pass"
                  + ("" if passed else f" — {run.stdout.strip()[-400:]}"))


def _build_script(tmp: pathlib.Path, manifest_dir: pathlib.Path,
                  cargo_version: str) -> subprocess.CompletedProcess | None:
    """Compile the real build.rs against a `tauri_build` stub, with the
    two cargo env vars it reads at compile time set to the scenario, then
    run it. `None` if it would not compile."""
    stub = tmp / "tauri_build_stub.rs"
    stub.write_text("pub fn build() {}\n", encoding="utf-8")
    rlib = tmp / "libtauri_build.rlib"
    made = _rustc(["--crate-name", "tauri_build", "--crate-type", "rlib",
                   "--edition", "2021", "-o", str(rlib), str(stub)], cwd=tmp)
    if made.returncode != 0:
        check(False, f"the tauri_build stub compiles — {made.stderr[:200]}")
        return None

    exe = tmp / f"build_script_{abs(hash((str(manifest_dir), cargo_version)))}"
    env_args = ["--edition", "2021",
                "--extern", f"tauri_build={rlib}",
                "-o", str(exe), "build.rs"]
    # CARGO_MANIFEST_DIR and CARGO_PKG_VERSION are read with env!(), i.e.
    # baked in at compile time — so each scenario is its own compile.
    import os
    env = dict(os.environ, CARGO_MANIFEST_DIR=str(manifest_dir),
               CARGO_PKG_VERSION=cargo_version)
    built = subprocess.run(["rustc", *env_args], cwd=SRC_TAURI, env=env,
                           capture_output=True, text=True, timeout=180)
    if built.returncode != 0:
        check(False, "build.rs compiles"
                     f" — rustc said: {built.stderr.strip()[:400]}")
        return None
    return subprocess.run([str(exe)], capture_output=True, text=True,
                          timeout=120)


TERMS_SHA = "5372ad352c990e34ae31de073ea0216bbb4fe409dfecfead631077bb2c8751bd"
PRIVACY_SHA = "e9cd267fa85e34aefd7210b83d8fd43571ed789672557134fa7c3e97196913b3"
STALE_SHA = "a26e3c79cea31e56a098ea88b910364939b583046e02686741145861eb0ec8be"


def _tree(tmp: pathlib.Path, name: str, version: str | None,
          legal: bool = False, dist_hashes: list[str] | None = None,
          ) -> pathlib.Path:
    """A throwaway repo root with `vori-desktop/src-tauri` at the right
    depth, and `vori/__init__.py` present only if `version` is not None.

    `legal` writes a two-notice `legal/legal.json`; `dist_hashes` writes a
    `vori-web/dist` whose one script carries exactly those hashes (an
    empty list is a bundle that carries none; None is no dist at all)."""
    root = tmp / name
    manifest = root / "vori-desktop" / "src-tauri"
    manifest.mkdir(parents=True, exist_ok=True)
    if version is not None:
        init = root / "vori" / "__init__.py"
        init.parent.mkdir(parents=True, exist_ok=True)
        init.write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    if legal:
        lj = root / "vori-web" / "src" / "screens" / "onboarding" / "legal" / "legal.json"
        lj.parent.mkdir(parents=True, exist_ok=True)
        lj.write_text(
            '{\n  "terms": {"version": "2", "status": "effective", '
            f'"sha256": "{TERMS_SHA}"}},\n'
            f'  "privacy": {{"version": "2", "sha256": "{PRIVACY_SHA}"}},\n'
            '  "disclosure_version": "2"\n}\n', encoding="utf-8")
    if dist_hashes is not None:
        assets = root / "vori-web" / "dist" / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (assets.parent / "index.html").write_text("<html></html>\n", encoding="utf-8")
        body = "".join(f'sha256:"{h}",' for h in dist_hashes)
        (assets / "main-TEST.js").write_text(f"var tl={{{body}}};\n", encoding="utf-8")
    return manifest


def gate_fires(tmp: pathlib.Path) -> None:
    """Layer 2 — the real build.rs, run."""
    agree = _build_script(tmp, _tree(tmp, "agree", "0.1.0"), "0.1.0")
    if agree is None:
        return
    check(agree.returncode == 0,
          "an agreeing tree builds quietly"
          + ("" if agree.returncode == 0 else f" — {agree.stderr[:300]}"))

    differ = _build_script(tmp, _tree(tmp, "differ", "0.2.0"), "0.1.0")
    if differ is None:
        return
    check(differ.returncode != 0, "a disagreeing tree fails the build")
    check('"0.2.0"' in differ.stderr and '"0.1.0"' in differ.stderr,
          "…and the panic names both versions")
    check("sync_version.py" in differ.stderr,
          "…and names the command that fixes it")

    bare = _build_script(tmp, _tree(tmp, "bare", None), "0.1.0")
    if bare is None:
        return
    check(bare.returncode == 0,
          "a source tarball with no vori/ directory still builds")
    check("cargo:warning=" in bare.stdout,
          "…and says so with a cargo:warning, not a panic")

    empty = _tree(tmp, "empty", None)
    init = empty.parent.parent / "vori" / "__init__.py"
    init.parent.mkdir(parents=True, exist_ok=True)
    init.write_text("import os\n", encoding="utf-8")
    broken = _build_script(tmp, empty, "0.1.0")
    if broken is None:
        return
    check(broken.returncode != 0,
          "a vori/__init__.py with no __version__ fails the build")

    # The agreement gate between page and shell (legal_check.rs).
    fresh = _build_script(tmp, _tree(tmp, "fresh", "0.1.0", legal=True,
                                     dist_hashes=[TERMS_SHA, PRIVACY_SHA]),
                          "0.1.0")
    if fresh is None:
        return
    check(fresh.returncode == 0,
          "a dist carrying the manifest's hashes builds quietly"
          + ("" if fresh.returncode == 0 else f" — {fresh.stderr[:300]}"))

    stale = _build_script(tmp, _tree(tmp, "stale", "0.1.0", legal=True,
                                     dist_hashes=[STALE_SHA]),
                          "0.1.0")
    if stale is None:
        return
    check(stale.returncode != 0,
          "a dist built from an older legal.json fails the build")
    check(TERMS_SHA in stale.stderr and PRIVACY_SHA in stale.stderr,
          "…and the panic names the hashes the bundle lacks")
    check("pnpm --dir vori-web build" in stale.stderr,
          "…and names the command that fixes it")

    nodist = _build_script(tmp, _tree(tmp, "nodist", "0.1.0", legal=True),
                           "0.1.0")
    if nodist is None:
        return
    check(nodist.returncode == 0 and "cargo:warning=" in nodist.stdout,
          "a tree with a manifest but no dist warns and still builds")


def main() -> int:
    print("\n\033[1mthe build.rs version gate (§1.3)\033[0m\n")
    if shutil.which("rustc") is None:
        print("  \033[33mSKIPPED\033[0m — no rustc on PATH, so nothing here "
              "was verified.\n  The desktop shell cannot be built without "
              "one either.\n")
        return 0

    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        broken = toolchain_reason(tmp)
        if broken:
            print("  \033[33mSKIPPED\033[0m — rustc cannot build anything "
                  "here, so nothing was verified.\n"
                  f"  rustc says: {broken}\n"
                  "  The desktop shell cannot be built in this state "
                  "either.\n")
            return 0
        unit_tests(tmp)
        gate_fires(tmp)

    n = 16
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
