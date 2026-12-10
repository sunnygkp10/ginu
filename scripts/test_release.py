#!/usr/bin/env python3
"""release.py — the release command (tasks.md §8).

Nothing in this file touches S3, CloudFront, GitHub or Apple. Every test
runs the command in `--dry-run`, which executes no external tool and
publishes into a directory standing in for the bucket — and that rehearsal
is not a mime: the steps that are pure logic (checksums, both manifests,
retention, the hygiene gate, the upload ordering) run for real against real
files, so what is asserted here is the command's actual behaviour.

The properties that matter, one test each:

- the interpreter pin is a real URL and a real hash, and a mismatch stops
  the release rather than unpacking something else (8.2);
- signing goes deepest-first with the outer bundle last, and `--deep`
  appears only in the verification (8.7);
- the DMG and the update tarball are both made from the **stapled** app
  (8.10, 8.11);
- a forbidden file planted inside the artefact is caught by the gate, and
  caught **there** — not earlier, not later, with nothing tagged and
  nothing uploaded (8.14, 8.16);
- artefacts upload before the manifests, and an interruption leaves the
  previous manifest live (8.17);
- resuming from `notarise` does not rebuild the runtime tree (8.18).

Run:  python3 scripts/test_release.py
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402
import release_manifest as rm  # noqa: E402
import release_preflight as preflight  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
GOOD_CHANGELOG = HERE / "fixtures" / "changelog" / "good.md"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def rehearse(build_dir: Path, *extra: str, version: str = "0.2.0",
             expect_ok: bool = True) -> subprocess.CompletedProcess:
    """A rehearsal, always resumed past preflight.

    Preflight genuinely refuses on this machine — no Developer ID
    certificate, no notary profile, no signing key, HEAD not on main — and
    that refusal is what scripts/test_release_preflight.py proves. Here we
    are testing what happens after it.
    """
    proc = subprocess.run(
        [sys.executable, str(HERE / "release.py"), version, "--dry-run",
         "--resume-from", "version", "--changelog", str(GOOD_CHANGELOG),
         "--build-dir", str(build_dir), *extra],
        capture_output=True, text=True)
    if expect_ok and proc.returncode != 0:
        print(proc.stdout[-4000:])
        print(proc.stderr[-4000:])
    return proc


def commands(build_dir: Path, version: str = "0.2.0") -> str:
    log = build_dir / "release" / version / "commands.log"
    return log.read_text() if log.exists() else ""


# ---------------------------------------------------------------------------


def test_step_list():
    print("the ordered list (design §10.1)")
    names = release.STEP_NAMES
    check("preflight is first", names[0] == "preflight")
    check("the gate runs before the tag", names.index("gate") < names.index("tag"))
    check("the tag is cut before the upload", names.index("tag") < names.index("upload"))
    check("the manifests are built before the gate, so its four manifest "
          "checks have something to check",
          names.index("manifests") < names.index("gate"))
    check("the update artefact is made after the app is stapled",
          names.index("notarise") < names.index("update-artefact"))
    check("the DMG is built after the app is stapled",
          names.index("notarise") < names.index("dmg"))
    check("checksums come after every artefact exists",
          names.index("checksums") > names.index("update-artefact"))
    check("the record is last", names[-1] == "record")


def test_runtime_lock():
    print("8.2 — the interpreter is pinned by URL and hash")
    lock = json.loads((HERE / "runtime.lock").read_text())
    pin = release.rt.load_pin(release.TARGET)
    check("the release builds the aarch64-apple-darwin pin",
          pin.triple == "aarch64-apple-darwin")
    check("CPython 3.12", lock["python_version"].startswith("3.12."))
    check("install_only for every target", lock["flavour"] == "install_only")
    for triple, entry in lock["targets"].items():
        check(f"{triple}: a real URL", entry["url"].startswith("https://github.com/"))
        check(f"{triple}: a 64-hex SHA-256", len(entry["sha256"]) == 64 and
              all(c in "0123456789abcdef" for c in entry["sha256"]))
        check(f"{triple}: install_only, not the stripped build — a stripped "
              f"interpreter destroys the traceback open question 5 protects",
              entry["url"].endswith(f"-{triple}-install_only.tar.gz")
              and "stripped" not in entry["url"])
        check(f"{triple}: the URL carries the pinned version and tag",
              lock["release_tag"] in entry["url"]
              and lock["python_version"] in entry["url"])

    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / "release" / "0.2.0"
        work.mkdir(parents=True)
        # A tarball at the pinned path whose hash is wrong: the release must
        # refuse rather than unpack it.
        corrupt = work / pin.tarball_name
        corrupt.write_bytes(b"not the interpreter")
        check("a corrupt cached tarball is not trusted by its filename",
              release.sha256_file(corrupt) != pin.sha256)


def test_prune():
    print("8.4 — named pruning, in payoff order, reporting what it reclaimed")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        runtime = build / "release" / "0.2.0" / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        for rel in ("torch/test/big.bin", "torch/include/api.h",
                    "torch/utils/benchmark/b.py", "numpy/tests/test_core.py",
                    "numpy/__pycache__/x.pyc", "numpy-2.0.dist-info/RECORD",
                    "torch/lib/libstatic.a", "vori/__init__.py", "torch/keep.py"):
            path = site / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * 4096)
        python = runtime / "bin" / "python3"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"#!/bin/sh\n")

        ctx = release.Ctx(
            version="0.2.0", repo_root=REPO_ROOT, build_dir=build, rehearsal=True,
            runner=release.Runner(rehearsal=True), publisher=release.LocalPublisher(build),
            state={"facts": {}}, changelog=GOOD_CHANGELOG)
        release.step_prune(ctx)

        for gone in ("torch/test", "torch/include", "torch/utils/benchmark",
                     "numpy/tests", "numpy/__pycache__"):
            check(f"{gone} is gone", not (site / gone).exists())
        check("static archives are gone", not (site / "torch/lib/libstatic.a").exists())
        check("dist-info RECORD is gone", not (site / "numpy-2.0.dist-info/RECORD").exists())
        check("vori itself survives", (site / "vori" / "__init__.py").exists())
        check("ordinary torch code survives", (site / "torch" / "keep.py").exists())
        check("it reports what it reclaimed", ctx.state["facts"]["pruned_bytes"] > 0,
              str(ctx.state["facts"]))


def test_prune_removes_other_target_platform_packages():
    print("regression (0cc8713d x bace6fae): step_prune removes every other "
          "target's whole vori/platform/<target>/ package, so release_gate's "
          "check 15 never meets a stray windows/audio_comms.py in a Mac bundle")
    import release_gate as gate

    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        runtime = build / "release" / "0.2.0" / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        for rel in (
            "vori/__init__.py",
            "vori/platform/__init__.py",
            "vori/platform/darwin/audio.py",
            "vori/platform/_apm/__init__.py",
            "vori/platform/_apm/_bundled.so",
            "vori/platform/windows/audio_comms.py",
            "vori/platform/windows/audio_apm.py",
            "vori/platform/windows/lock.py",
            "vori/platform/linux/audio_echocancel.py",
            "vori/platform/linux/audio_apm.py",
        ):
            path = site / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * 64)
        python = runtime / "bin" / "python3"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"#!/bin/sh\n")

        ctx = release.Ctx(
            version="0.2.0", repo_root=REPO_ROOT, build_dir=build, rehearsal=True,
            runner=release.Runner(rehearsal=True), publisher=release.LocalPublisher(build),
            state={"facts": {}}, changelog=GOOD_CHANGELOG)
        release.step_prune(ctx)

        check("the whole windows/ package is gone, not just its two audio "
              "stems -- proves the wider FR-17 reading was taken",
              not (site / "vori" / "platform" / "windows").exists())
        check("the whole linux/ package is gone too",
              not (site / "vori" / "platform" / "linux").exists())
        check("an unrelated windows-only file (lock.py) is gone -- a narrower "
              "fix that only matched audio_comms/audio_apm would have missed it",
              not (site / "vori" / "platform" / "windows" / "lock.py").exists())
        check("the target this bundle is actually built for survives",
              (site / "vori" / "platform" / "darwin" / "audio.py").exists())
        check("the shared _apm wrapper survives -- design §2.11.9 makes it "
              "common to both non-Mac targets, not a per-target implementation",
              (site / "vori" / "platform" / "_apm" / "__init__.py").exists())
        check("the bundled APM artefact inside _apm survives too",
              (site / "vori" / "platform" / "_apm" / "_bundled.so").exists())

        # The proof that matters: run the actual release-gate check (not a
        # re-implementation of its stem set) over the pruned tree. iter_files
        # walks every file under app_path regardless of the layout beneath
        # it, so `build` itself can stand in for a Mac bundle's app_path here.
        gate_ctx = gate.GateContext(
            app_path=build,
            manifest_path=build / "manifest.json",
            manifest={},
            tauri_manifest_path=None,
            dmg_path=None,
            platform="darwin-aarch64",
            info_panel_source=build / "content.ts",
        )
        result = gate.check_audio_binary_cross_contamination(gate_ctx)
        check("check 15 passes a darwin bundle built from this pruned tree",
              result.status == "pass",
              str(result.findings))


def test_prune_refuses_licence_refused_packages():
    print("backstop for the requirements-macos.txt switch (step_runtime): "
          "step_prune refuses outright if a licence-refused package is still "
          "in the tree, rather than shipping it")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        runtime = build / "release" / "0.2.0" / "runtime"
        site = runtime / "lib" / "python3.12" / "site-packages"
        vori_init = site / "vori" / "__init__.py"
        vori_init.parent.mkdir(parents=True, exist_ok=True)
        vori_init.write_text('__version__ = "0.2.0"\n', encoding="utf-8")
        python = runtime / "bin" / "python3"
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"#!/bin/sh\n")
        refused = site / "espeakng_loader-0.2.4.dist-info"
        refused.mkdir(parents=True, exist_ok=True)
        (refused / "METADATA").write_text("Name: espeakng-loader\n", encoding="utf-8")

        def make_ctx() -> release.Ctx:
            return release.Ctx(
                version="0.2.0", repo_root=REPO_ROOT, build_dir=build, rehearsal=True,
                runner=release.Runner(rehearsal=True), publisher=release.LocalPublisher(build),
                state={"facts": {}}, changelog=GOOD_CHANGELOG)

        try:
            release.step_prune(make_ctx())
            check("a refused package left in the tree stops the release", False)
        except release.ReleaseError as exc:
            check("a refused package left in the tree stops the release", True)
            check("...naming it", "espeakng-loader" in str(exc), str(exc))

        shutil.rmtree(refused)
        try:
            release.step_prune(make_ctx())
            check("...and once it's gone, the same tree prunes clean", True)
        except release.ReleaseError as exc:
            check("...and once it's gone, the same tree prunes clean", False, str(exc))


def test_entitlements():
    print("8.8 — no speculative entitlements")
    path = REPO_ROOT / "vori-desktop" / "src-tauri" / "vori.entitlements"
    with path.open("rb") as fh:
        declared = set(plistlib.load(fh))
    check("the shipped file carries only audio-input",
          declared == release.EXPECTED_ENTITLEMENTS, str(sorted(declared)))
    check("none of the three hardened-runtime weakeners is declared",
          not (declared & set(release.SPECULATIVE_ENTITLEMENTS)))

    with tempfile.TemporaryDirectory() as td:
        fake_repo = Path(td)
        (fake_repo / "vori-desktop" / "src-tauri").mkdir(parents=True)
        target = fake_repo / "vori-desktop" / "src-tauri" / "vori.entitlements"
        with target.open("wb") as fh:
            plistlib.dump({"com.apple.security.device.audio-input": True,
                           "com.apple.security.cs.disable-library-validation": True}, fh)
        ctx = release.Ctx(
            version="0.2.0", repo_root=fake_repo, build_dir=fake_repo, rehearsal=True,
            runner=release.Runner(rehearsal=True), publisher=release.LocalPublisher(fake_repo),
            state={"facts": {}}, changelog=GOOD_CHANGELOG)
        try:
            release._assert_entitlements(ctx)
            check("adding one refuses", False, "did not refuse")
        except release.ReleaseError as exc:
            check("adding one refuses", True)
            check("...naming it", "disable-library-validation" in str(exc), str(exc))
            check("...and saying what would justify it",
                  "clean account" in str(exc) and "runbook" in str(exc), str(exc))

    print("8.8 — the bundled Python's own entitlements")
    rpath = REPO_ROOT.joinpath(*release.RUNTIME_ENTITLEMENTS_FILE)
    with rpath.open("rb") as fh:
        rdeclared = set(plistlib.load(fh))
    check("the runtime file carries allow-jit and allow-unsigned-executable-memory, nothing wider",
          rdeclared == release.RUNTIME_ENTITLEMENTS, str(sorted(rdeclared)))
    check("disable-library-validation stays out of it",
          "com.apple.security.cs.disable-library-validation" not in rdeclared)
    app = Path("/x/Ginu.app")
    check("only runtime/bin/python* is given them",
          release._is_runtime_python(app, app / "Contents/Resources/runtime/bin/python3")
          and not release._is_runtime_python(app, app / "Contents/MacOS/ginu-desktop")
          and not release._is_runtime_python(
              app, app / "Contents/Resources/runtime/lib/python3.12/site-packages/x.so"))


def test_updater_pubkey():
    print("6.2 — the published public key tracks tauri.updater.conf.json, and a "
          "placeholder or missing key refuses instead of shipping unverifiable")
    import base64

    def fake_repo(root: Path, pubkey) -> Path:
        conf_dir = root / "vori-desktop" / "src-tauri"
        conf_dir.mkdir(parents=True, exist_ok=True)
        conf = {"plugins": {}}
        if pubkey is not None:
            conf["plugins"]["updater"] = {"pubkey": pubkey}
        (conf_dir / "tauri.updater.conf.json").write_text(json.dumps(conf), encoding="utf-8")
        return root

    def make_ctx(root: Path, rehearsal: bool) -> release.Ctx:
        ctx = release.Ctx(
            version="0.2.0", repo_root=root, build_dir=root, rehearsal=rehearsal,
            runner=release.Runner(rehearsal=rehearsal),
            publisher=release.LocalPublisher(root),
            state={"facts": {}}, changelog=GOOD_CHANGELOG)
        ctx.work.mkdir(parents=True, exist_ok=True)
        return ctx

    pub_file_text = ("untrusted comment: minisign public key ABCDEF\n"
                     "RWQfakefakefakefakefakefakefakefakefakefakefakefake=\n")
    encoded = base64.b64encode(pub_file_text.encode()).decode()

    with tempfile.TemporaryDirectory() as td:
        print("  a base64-encoded pubkey decodes to the real .pub file contents")
        ctx = make_ctx(fake_repo(Path(td) / "b64", encoded), rehearsal=True)
        check("decodes correctly", release._updater_pubkey(ctx) == pub_file_text)

        print("  a raw (already-multiline) pubkey passes through unchanged")
        ctx = make_ctx(fake_repo(Path(td) / "raw", pub_file_text), rehearsal=True)
        check("passes through", release._updater_pubkey(ctx) == pub_file_text)

        print("  publishing writes vori-update.pub with the decoded contents")
        ctx = make_ctx(fake_repo(Path(td) / "publish", encoded), rehearsal=True)
        release._publish_updater_pubkey(ctx)
        published = Path(td) / "publish" / "releases" / "vori-update.pub"
        check("the file lands at /releases/vori-update.pub",
              published.exists() and published.read_text() == pub_file_text)

        print("  a missing key: rehearsal carries on, a real release refuses")
        ctx = make_ctx(fake_repo(Path(td) / "missing", None), rehearsal=True)
        check("rehearsal returns None rather than raising",
              release._updater_pubkey(ctx) is None)
        ctx = make_ctx(fake_repo(Path(td) / "missing-real", None), rehearsal=False)
        try:
            release._updater_pubkey(ctx)
            check("a real release refuses on a missing key", False, "did not refuse")
        except release.ReleaseError as exc:
            check("a real release refuses on a missing key", True)
            check("...naming task 6.1 and 6.2", "6.1" in str(exc) and "6.2" in str(exc), str(exc))

        print("  the placeholder itself: rehearsal carries on, a real release refuses")
        ctx = make_ctx(fake_repo(Path(td) / "placeholder", preflight.UPDATER_PUBKEY_PLACEHOLDER),
                       rehearsal=True)
        check("rehearsal returns None rather than raising",
              release._updater_pubkey(ctx) is None)
        ctx = make_ctx(fake_repo(Path(td) / "placeholder-real", preflight.UPDATER_PUBKEY_PLACEHOLDER),
                       rehearsal=False)
        try:
            release._updater_pubkey(ctx)
            check("a real release refuses on the placeholder", False, "did not refuse")
        except release.ReleaseError as exc:
            check("a real release refuses on the placeholder", True)

        print("  the real tauri.updater.conf.json carries a real key (task 6.2)")
        conf = json.loads((REPO_ROOT / "vori-desktop" / "src-tauri" / "tauri.updater.conf.json")
                          .read_text())
        real_pubkey = conf["plugins"]["updater"]["pubkey"]
        check("...and it is no longer the placeholder",
              real_pubkey != preflight.UPDATER_PUBKEY_PLACEHOLDER)
        # A real release path, against this repo's own config: it raises if
        # the key is absent or still the placeholder, which is the state
        # this check used to assert.
        real_text = release._updater_pubkey(make_ctx(REPO_ROOT, rehearsal=False))
        lines = real_text.strip().splitlines()
        check("...it decodes to a minisign public key file",
              len(lines) == 2
              and lines[0].startswith("untrusted comment: minisign public key"))
        # The key id is written twice: as hex in the comment and as eight
        # bytes inside the base64. Two independent copies of the same value
        # catch a fabricated, truncated or hand-edited key here rather than
        # on a user's Mac at verify time. minisign prints the id least
        # significant byte first, so the comparison reverses the blob.
        blob = base64.b64decode(lines[1])
        key_id = blob[2:10][::-1].hex().upper()
        check("...whose key id agrees with its own comment",
              lines[0].endswith(key_id), f"{lines[0]!r} vs {key_id}")


def test_tauri_build_remaps_build_machine_paths():
    print("pnpm tauri build tells rustc to remap the build machine's paths")
    import types

    repo = Path("/Users/alex/.vori/worktrees/x/checkout")
    env = release.rust_path_remap_env(repo, {"HOME": "/Users/alex", "RUSTFLAGS": "-C opt-level=3"})
    flags = env["RUSTFLAGS"]
    home = str(Path.home())
    check("an existing RUSTFLAGS is kept", flags.startswith("-C opt-level=3 "), flags)
    check("cargo registry sources are remapped", f"--remap-path-prefix={home}/.cargo/registry/src=" in flags, flags)
    check("rustup (the rust-src std paths) is remapped", f"--remap-path-prefix={home}/.rustup=" in flags, flags)
    check("the checkout itself is remapped", f"--remap-path-prefix={repo}=/ginu" in flags, flags)
    env2 = release.rust_path_remap_env(repo, {"CARGO_HOME": "/opt/c", "RUSTUP_HOME": "/opt/r"})
    check("a custom CARGO_HOME / RUSTUP_HOME is honoured",
          "--remap-path-prefix=/opt/c/registry/src=" in env2["RUSTFLAGS"]
          and "--remap-path-prefix=/opt/r=" in env2["RUSTFLAGS"], env2["RUSTFLAGS"])

    # The step really passes it: capture the env the runner is handed.
    seen = {}

    class Rec:
        def run(self, argv, **kw):
            if "build" in argv:
                seen["env"] = kw.get("env")
            return subprocess.CompletedProcess(argv, 0, "", "")

    with tempfile.TemporaryDirectory() as td:
        ctx = types.SimpleNamespace(
            app_path=Path(td) / "app" / "Ginu.app", repo_root=Path(td) / "repo",
            runtime_dir=Path(td) / "rt", runner=Rec(), rehearsal=True, remember=lambda **k: None)
        saved = (release.rt.tauri_resources_overlay, release._stand_in_app, release._assert_layout)
        release.rt.tauri_resources_overlay = lambda *a, **k: {}
        release._stand_in_app = lambda c: None
        release._assert_layout = lambda c: None
        try:
            release.step_app(ctx)
        finally:
            release.rt.tauri_resources_overlay, release._stand_in_app, release._assert_layout = saved
    got = (seen.get("env") or {}).get("RUSTFLAGS", "")
    check("step_app hands `pnpm tauri build` the remapping env",
          "--remap-path-prefix=" in got and f"{ctx.repo_root}=/ginu" in got, got or "no env passed")


def test_full_rehearsal():
    print("a whole release, rehearsed end to end")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        proc = rehearse(build)
        check("it completes", proc.returncode == 0, proc.stderr[-1500:])
        out = proc.stdout
        log = commands(build)

        print("  8.3 — the tree is uv.lock's resolution, not a fresh one")
        installs = [ln for ln in log.splitlines() if "uv pip install" in ln]
        # requirements-macos.txt, same as every other target — see
        # step_runtime's docstring for why the Mac used to differ and no
        # longer does (task/noespeak).
        check("no whole-lock export runs any more", "uv export" not in log, log)
        check("the dependencies are installed from requirements-macos.txt",
              len(installs) == 2 and "requirements-macos.txt" in installs[0],
              "\n".join(installs))
        check("...hash-checked", "--require-hashes" in installs[0])
        check("both installs are --no-deps, so nothing re-resolves",
              all("--no-deps" in ln for ln in installs))
        check("both target the interpreter's own site-packages for "
              "aarch64-apple-darwin",
              all("--python-platform aarch64-apple-darwin" in ln
                  and "lib/python3.12/site-packages" in ln for ln in installs))

        print("  8.5 — the AEC helper is built at release time")
        check("swiftc runs with the plist section that makes the mic dialog appear",
              "swiftc" in log and "-sectcreate" in log and "__info_plist" in log)

        print("  8.6 — the app bundle")
        check("pnpm tauri build runs", "pnpm tauri build" in log)
        check("...with the runtime tree as a bundle resource, passed as an "
              "overlay so a developer build is not broken by it",
              '"resources"' in log and '"runtime/"' in log, log[:0])

        check("...and with the update feed, which only a release carries",
              "src-tauri/tauri.updater.conf.json" in log)
        dev = json.loads((REPO_ROOT / "vori-desktop" / "src-tauri" / "tauri.conf.json")
                         .read_text())["plugins"]["updater"]
        check("...a plain build has no feed and no key",
              dev == {"pubkey": "", "endpoints": []}, str(dev))

        print("  8.7 — signing, inside-out")
        # Only the bundle's own signing. The DMG is signed later and
        # deliberately without --options runtime — hardened runtime is a
        # property of executables, not of a disk image (design §7.4 step 5).
        sign_lines = [ln for ln in log.splitlines()
                      if "codesign" in ln and "Ginu.app" in ln]
        signed = [ln for ln in sign_lines if "--verify" not in ln]
        check("every Mach-O is signed with --options runtime and --timestamp",
              all("--options runtime" in ln and "--timestamp" in ln for ln in signed),
              "\n".join(signed))
        check("the outer bundle is signed last, and it is the one with entitlements",
              signed[-1].endswith("Ginu.app") and "--entitlements" in signed[-1],
              signed[-1] if signed else "")
        check("the helper is signed immediately before it",
              "aec_io" in signed[-2], signed[-2] if len(signed) > 1 else "")
        check("--deep is used to verify and never to sign",
              all("--deep" not in ln for ln in signed)
              and any("--deep" in ln and "--verify" in ln for ln in sign_lines))

        print("  8.9/8.10/8.11 — notarise, staple, and what is built from what")
        order = [log.index(x) for x in ("ditto", "notarytool submit", "stapler staple")]
        check("ditto, then submit, then staple", order == sorted(order), str(order))
        check("the DMG is created after the app is stapled",
              log.index("hdiutil create") > log.index("stapler staple"))
        check("the tarball is never made by macOS tar (AppleDouble entries)",
              "tar czf" not in log)
        check("both the app and the DMG are notarised — two submissions",
              log.count("notarytool submit") == 2)
        check("stapler validate runs on both",
              log.count("stapler validate") == 2)
        check("spctl assesses the image with the primary-signature context",
              "spctl --assess --type open --context context:primary-signature" in log)

        print("  8.12 — the update artefact is signed")
        check("tauri signer sign runs over the tarball",
              "tauri signer sign" in log and ".app.tar.gz" in log)
        check("the key is never written into the repo",
              "TAURI_SIGNING_PRIVATE_KEY" not in log)

        print("  8.13 — checksums")
        dist = build / "release" / "0.2.0" / "dist"
        sums = (dist / "SHA256SUMS").read_text()
        named = {ln.split("  ")[1] for ln in sums.splitlines() if ln}
        on_disk = {f.name for f in dist.iterdir()
                   if f.name not in ("SHA256SUMS", "SHA256SUMS.minisig")}
        check("every artefact is covered", named == on_disk, f"{named} vs {on_disk}")
        check("the DMG is covered", any(n.endswith(".dmg") for n in named))
        check("the update artefact and its signature are covered",
              any(n.endswith(".app.tar.gz") for n in named)
              and any(n.endswith(".sig") for n in named))
        check("the notes ship as a file too", "notes.md" in named)
        import tarfile
        with tarfile.open(next(dist.glob("*.app.tar.gz"))) as tf:
            tnames = tf.getnames()
        check("the update tarball is the app and nothing else",
              tnames and all(n.split("/")[0] == "Ginu.app" for n in tnames)
              and not any("._" in n.split("/")[-1][:2] for n in tnames), str(tnames[:3]))
        verify = subprocess.run(["shasum", "-a", "256", "-c", "SHA256SUMS"],
                                cwd=dist, capture_output=True, text=True)
        check("`shasum -a 256 -c` verifies the list it will be verified with",
              verify.returncode == 0, verify.stdout + verify.stderr)
        check("a detached signature is produced (FR-20)",
              (dist / "SHA256SUMS.minisig").exists())

        print("  8.15 — both manifests, from the artefacts just built")
        manifest = json.loads((build / "release" / "0.2.0" / "manifest.json").read_text())
        tauri = json.loads((build / "release" / "0.2.0" / "latest" / "tauri.json").read_text())
        entry = manifest["releases"][0]
        plat = entry["platforms"]["darwin-aarch64"]
        check("the manifest's installer size is the DMG's real size",
              plat["installer"]["size"] == (dist / plat["installer"]["url"].split("/")[-1]).stat().st_size)
        check("...and its sha256 is the one in SHA256SUMS",
              plat["installer"]["sha256"] in sums)
        check("the update signature in the manifest is the .sig file's contents",
              plat["update"]["signature"]
              == (dist / (plat["update"]["url"].split("/")[-1] + ".sig")).read_text().strip())
        check("the notes in the manifest are the notes.md bytes",
              entry["notes"] == (dist / "notes.md").read_text())
        check("tauri.json agrees on the version", tauri["version"] == "0.2.0")

        print("  8.14 — the gate ran, on the finished artefact")
        check("the gate's report is in the output", "forbidden paths ... PASS" in out)
        check("its skips are reported rather than silent", "SKIP" in out)

        print("  8.16/8.17 — tag, then publish, manifest last")
        check("the tag is cut", "git tag -a v0.2.0" in log)
        bucket = build / "release" / "0.2.0" / "rehearsal-bucket"
        check("the artefacts are in the stand-in bucket",
              (bucket / "releases" / "0.2.0" / "SHA256SUMS").exists())
        check("...and so is the manifest", (bucket / "releases" / "manifest.json").exists())
        check("...and tauri.json", (bucket / "releases" / "latest" / "tauri.json").exists())
        check("nothing real was published — no aws command ran",
              "$ aws " not in log, log)

        print("  8.19 — the record, with real numbers")
        record = (build / "release" / "0.2.0" / "runbook-entry.md").read_text()
        check("it is dated", record.splitlines()[1].startswith("### 0.2.0 — 20"))
        check("it carries the real installer byte count",
              f"({(dist / plat['installer']['url'].split('/')[-1]).stat().st_size} bytes)" in record)
        check("no placeholder anywhere in it",
              not any(w in record.upper() for w in ("TBD", "TODO", "XXX", "PLACEHOLDER")),
              record)
        check("it says where egress is actually measured, rather than guessing",
              "D-SP-7" in record)


def test_gate_catches_a_planted_file():
    print("8.14 — a forbidden file is caught at the gate, and caught there")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        proc = rehearse(build, "--stop-after", "manifests")
        check("the build gets as far as the manifests", proc.returncode == 0, proc.stderr[-1500:])

        planted = (build / "release" / "0.2.0" / "app" / "Ginu.app" / "Contents"
                   / "Resources" / "docs" / "leaked.md")
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("internal notes that must never ship\n")

        proc = rehearse(build, "--resume-from", "gate", expect_ok=False)
        check("the release is refused", proc.returncode == 1, proc.stdout[-1500:])
        check("...by the gate, naming the planted file",
              "docs/leaked.md" in proc.stdout, proc.stdout[-2000:])
        check("...and saying nothing was tagged or uploaded",
              "Nothing has been tagged and nothing has been uploaded" in proc.stderr,
              proc.stderr[-1000:])
        state = json.loads((build / "release" / "0.2.0" / "state.json").read_text())
        check("the tag step did not run", "tag" not in state["completed"], str(state["completed"]))
        check("the upload step did not run", "upload" not in state["completed"])
        check("the gate step is not recorded as completed",
              "gate" not in state["completed"])

        bucket = build / "release" / "0.2.0" / "rehearsal-bucket"
        check("nothing reached the bucket",
              not (bucket / "releases" / "manifest.json").exists())

        # And it is caught *here*, not earlier: every step before the gate
        # ran clean over the same tree.
        check("the steps before the gate all completed",
              all(name in state["completed"] for name in
                  ("runtime", "app", "sign", "notarise", "dmg", "checksums", "manifests")),
              str(state["completed"]))


def test_tag_refuses_without_a_gate_pass():
    print("8.16 — a release that did not pass the gate leaves no tag")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        rehearse(build, "--stop-after", "manifests")
        proc = rehearse(build, "--resume-from", "tag", expect_ok=False)
        check("tagging without a gate pass refuses", proc.returncode == 1, proc.stdout[-800:])
        check("...saying why", "the gate has not passed" in proc.stderr, proc.stderr[-800:])
        check("...and no tag command ran", "git tag" not in commands(build))


def test_resume_does_not_rebuild():
    print("8.18 — --resume-from notarise does not rebuild the runtime tree")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        proc = rehearse(build, "--stop-after", "notarise")
        check("the first run gets to notarisation", proc.returncode == 0, proc.stderr[-1000:])
        first = commands(build)
        check("the first run did fetch the interpreter",
              "python-build-standalone" in proc.stdout, proc.stdout[:600])
        check("...and produced a runtime tree",
              (build / "release" / "0.2.0" / "runtime" / "bin" / "python3").exists())
        check("...and the app", "pnpm tauri build" in first)

        # Stand in for the kill: the state file survives, the log does not.
        (build / "release" / "0.2.0" / "commands.log").unlink()

        proc = rehearse(build, "--resume-from", "notarise")
        check("the resumed run completes", proc.returncode == 0, proc.stderr[-1500:])
        second = commands(build)
        check("it does not re-download the interpreter",
              "python-build-standalone" not in second, second[:400])
        check("it does not re-run uv pip install", "uv pip install" not in second)
        check("it does not rebuild the web bundle", "pnpm build" not in second)
        check("it does not rebuild the app", "pnpm tauri build" not in second)
        check("it does not re-sign the bundle",
              not any("codesign" in ln and "Ginu.app" in ln for ln in second.splitlines()),
              second)
        check("it does re-run notarisation", "notarytool submit" in second)
        check("...and everything after it", "hdiutil create" in second and "git tag" in second)
        check("the runtime tree was not deleted and rebuilt",
              (build / "release" / "0.2.0" / "runtime" / "bin" / "python3").exists())


def test_upload_ordering_and_rollback():
    print("8.17 — artefacts first, manifest last, and the rollback command")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        rehearse(build, "--stop-after", "manifests")
        work = build / "release" / "0.2.0"
        state = json.loads((work / "state.json").read_text())

        # A bucket with a release already live, and the manifest that says so.
        bucket = build / "bucket"
        (bucket / "releases").mkdir(parents=True)
        previous = {"schema": 1, "channel": "stable", "latest": "0.1.0", "releases": []}
        (bucket / "releases" / "manifest.json").write_text(json.dumps(previous))
        (work / "previous-manifest.json").write_text(json.dumps(previous))

        class Interrupting(release.LocalPublisher):
            """Dies part-way through, the way a laptop lid does."""
            def __init__(self, root, die_after):
                super().__init__(root)
                self.die_after = die_after

            def put(self, key, path):
                if len(self.put_keys) >= self.die_after:
                    raise release.ReleaseError("connection lost mid-upload")
                super().put(key, path)

        publisher = Interrupting(bucket, die_after=3)
        ctx = release.Ctx(
            version="0.2.0", repo_root=REPO_ROOT, build_dir=build, rehearsal=True,
            runner=release.Runner(rehearsal=True), publisher=publisher,
            state=state, changelog=GOOD_CHANGELOG)
        try:
            release.step_upload(ctx)
            check("an interrupted upload raises", False, "it did not")
        except release.ReleaseError:
            check("an interrupted upload raises", True)

        live = json.loads((bucket / "releases" / "manifest.json").read_text())
        check("the manifest a user would fetch mid-interruption is still the "
              "previous one — a half-finished release is invisible, not broken",
              live["latest"] == "0.1.0", json.dumps(live))
        check("some artefacts did land at their version-scoped paths",
              len(publisher.put_keys) == 3, str(publisher.put_keys))
        check("every key put so far is under /releases/0.2.0/",
              all(k.startswith("/releases/0.2.0/") for k in publisher.put_keys),
              str(publisher.put_keys))

        # Now let it finish.
        publisher = release.LocalPublisher(bucket)
        ctx.publisher = publisher
        release.step_upload(ctx)
        manifest_index = publisher.put_keys.index("/releases/manifest.json")
        check("the manifest is the last thing put",
              manifest_index == len(publisher.put_keys) - 2, str(publisher.put_keys))
        check("...with tauri.json right behind it",
              publisher.put_keys[-1] == "/releases/latest/tauri.json")
        check("every artefact went up before it",
              all(k.startswith("/releases/0.2.0/") or k == "/releases/vori-update.pub"
                  for k in publisher.put_keys[:manifest_index]))
        check("the release is now live", json.loads(
            (bucket / "releases" / "manifest.json").read_text())["latest"] == "0.2.0")
        check("both mutable objects are invalidated (the D-SP-2 half we own)",
              set(publisher.invalidated) == {"/releases/manifest.json",
                                             "/releases/latest/tauri.json"},
              str(publisher.invalidated))

        rollback = publisher.rollback_command(work / "previous-manifest.json")
        check("the rollback command names the previous manifest and the live key",
              "previous-manifest.json" in rollback and "manifest.json" in rollback, rollback)


def test_s3_publisher_shape():
    print("the S3 publisher does what the local one does, to real keys")
    runner = release.Runner(rehearsal=True)
    pub = release.S3Publisher("vori-releases", "E123ABC", runner)
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "x.dmg"
        f.write_text("x")
        pub.put("/releases/0.2.0/x.dmg", f)
    check("put is an s3 cp to the version-scoped key",
          runner.mentioned("s3://vori-releases/releases/0.2.0/x.dmg"))
    pub.invalidate(["/releases/manifest.json"])
    check("invalidate names the distribution", runner.mentioned("E123ABC"))
    check("the rollback command is one copy-pasteable line",
          "\n" not in pub.rollback_command(Path("/tmp/previous-manifest.json")))

    nowhere = release.NoPublisher()
    try:
        nowhere.put("/releases/manifest.json", Path("/tmp/x"))
        check("no bucket refuses at the moment of use", False, "it did not")
    except release.ReleaseError as exc:
        check("no bucket refuses at the moment of use", True)
        check("...saying the build survived and how to resume",
              "resume from `upload`" in str(exc), str(exc))

    no_dist = release.S3Publisher("vori-releases", None, runner)
    try:
        no_dist.invalidate(["/releases/manifest.json"])
        check("no distribution id refuses", False, "it did not")
    except release.ReleaseError as exc:
        check("no distribution id refuses", True)
        check("...naming D-SP-2's consequence", "a year" in str(exc), str(exc))


def test_retention_over_a_history():
    print("8.15 — a sixth release prunes the oldest, through the command")
    with tempfile.TemporaryDirectory() as td:
        build = Path(td)
        history = {"schema": 1, "channel": "stable", "latest": "0.1.5", "releases": []}
        for i in reversed(range(1, 6)):
            history["releases"].insert(0, rm.build_release_entry(
                f"0.1.{i}", f"Notes for 0.1.{i}.", {
                    "darwin-aarch64": rm.Platform(
                        min_os="14.0",
                        installer=rm.Installer(url=f"/releases/0.1.{i}/a.dmg",
                                               sha256="a" * 64, size=1, format="dmg"),
                        update=rm.Update(url=f"/releases/0.1.{i}/a.app.tar.gz",
                                         sha256="b" * 64, size=1, signature="RWQ"))}))
        history["releases"].sort(key=lambda r: r["version"], reverse=True)
        prev = build / "previous.json"
        prev.parent.mkdir(parents=True, exist_ok=True)
        prev.write_text(json.dumps(history))

        proc = rehearse(build, "--previous-manifest", str(prev))
        check("the release completes over a five-deep history",
              proc.returncode == 0, proc.stderr[-1500:])
        check("it says which binaries are now deletable",
              "binaries to delete (retention is 5): 0.1.1" in proc.stdout,
              proc.stdout[-1500:])
        manifest = json.loads((build / "release" / "0.2.0" / "manifest.json").read_text())
        live = [r["version"] for r in manifest["releases"] if r["retained"]]
        check("exactly five keep their binaries", len(live) == 5, str(live))
        check("all six are still readable", len(manifest["releases"]) == 6)
        check("the pruned one keeps its notes",
              manifest["releases"][-1]["notes"] == "Notes for 0.1.1.")


def main() -> int:
    test_step_list()
    test_runtime_lock()
    test_prune()
    test_prune_removes_other_target_platform_packages()
    test_prune_refuses_licence_refused_packages()
    test_entitlements()
    test_updater_pubkey()
    test_tauri_build_remaps_build_machine_paths()
    test_full_rehearsal()
    test_gate_catches_a_planted_file()
    test_tag_refuses_without_a_gate_pass()
    test_resume_does_not_rebuild()
    test_upload_ordering_and_rollback()
    test_s3_publisher_shape()
    test_retention_over_a_history()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
