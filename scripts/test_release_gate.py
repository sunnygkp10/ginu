#!/usr/bin/env python3
"""release_gate.py — the hygiene gate (design §9, tasks.md §7).

Guards: every check both passes clean input and rejects a deliberately
bad fixture, naming what was wrong. A gate tested only against good
input is not a gate — see tasks.md's framing for this section.

Run:  .venv/bin/python scripts/test_release_gate.py
"""
from __future__ import annotations

import json
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_gate as gate  # noqa: E402
import release_manifest as rm  # noqa: E402
from test_manifest_schema import mac_manifest  # noqa: E402

from vori.manifest.validate import ManifestError, validate_manifest  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def findings_text(result: gate.CheckResult) -> str:
    return "\n".join(f.render() for f in result.findings)


def make_ctx(
    app_path: Path,
    manifest: dict | None = None,
    manifest_path: Path | None = None,
    tauri_manifest_path: Path | None = None,
    dmg_path: Path | None = None,
    platform: str = "darwin-aarch64",
    info_panel_source: Path | None = None,
    bundle_manifest_path: Path | None = None,
    update_tarball: Path | None = None,
) -> gate.GateContext:
    return gate.GateContext(
        app_path=app_path,
        manifest_path=manifest_path or app_path / "manifest.json",
        manifest=manifest if manifest is not None else {},
        tauri_manifest_path=tauri_manifest_path,
        dmg_path=dmg_path,
        platform=platform,
        info_panel_source=info_panel_source or (app_path / "content.ts"),
        bundle_manifest_path=bundle_manifest_path,
        update_tarball=update_tarball,
    )


# ---------------------------------------------------------------------------
# Check 1 — forbidden paths
# ---------------------------------------------------------------------------


def test_forbidden_paths() -> None:
    print("check 1 — forbidden paths")
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/ginu-desktop", "binary")
        write(app / "Contents/Resources/dist/index.js", "console.log(1)")
        ctx = make_ctx(app)
        result = gate.check_forbidden_paths(ctx)
        check("a clean bundle passes", result.status == "pass")

        planted = {
            "docs/readme.md": "docs/",
            "notes/scratch.txt": "notes/",
            "scratch/tmp.txt": "scratch/",
            ".git/HEAD": ".git/",
            "test_foo.py": "test_*.py",
            "foo_test.py": "*_test.py",
            "src/x.test.ts": "*.test.ts",
            "src/x.test.tsx": "*.test.tsx",
            "conftest.py": "conftest.py",
            "scripts/fixtures/thing.json": "scripts/fixtures/",
            "Contents/Resources/dist/index.js.map": "*.map",
            ".env": ".env*",
            ".env.local": ".env*",
            "config.local.json": "*.local.json",
            "native/aec_io.swift": "native/aec_io.swift",
            "tools/swiftc": "NFR-7 toolchain",
            "tools/codesign": "NFR-7 toolchain",
            "tools/cl.exe": "NFR-7 toolchain",
            "toolchain/gcc": "NFR-7 toolchain",
            "toolchain/cmake": "NFR-7 toolchain",
        }
        for relpath in planted:
            write(app / relpath, "x")
        result = gate.check_forbidden_paths(ctx)
        check("a planted violation of every kind fails", result.status == "fail")
        text = findings_text(result)
        for relpath in planted:
            check(f"names {relpath}", relpath in text)


def test_forbidden_paths_exempts_real_runtime_modules_despite_test_shaped_names() -> None:
    print("check 1 — the three test-shaped names that are real runtime "
          "modules: the prune step already knows "
          "to leave them, so the gate must not flag what it just agreed "
          "not to remove")
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        site = "Contents/Resources/runtime/lib/python3.12/site-packages"
        exempt = (
            f"{site}/torch/_inductor/test_operators.py",
            f"{site}/scipy/stats/_bws_test.py",
            f"{site}/scipy/stats/_page_trend_test.py",
        )
        for relpath in exempt:
            write(app / relpath, "x")
        # a sibling that is NOT on the exception list, to prove the gate
        # still catches an ordinary test file right next to the real ones
        write(app / f"{site}/torch/_inductor/test_case.py", "x")
        result = gate.check_forbidden_paths(make_ctx(app))
        check("the exempt three do not fail the gate",
              result.status == "fail" and not any(p in findings_text(result) for p in exempt),
              findings_text(result))
        check("an ordinary test file beside them still does",
              "test_case.py" in findings_text(result))


# ---------------------------------------------------------------------------
# Check 2 — the info-panel exemption
# ---------------------------------------------------------------------------

INFO_PANEL_MARKER = "This is the distinctive info panel body copy that ships with the product."


def test_info_panel_exemption() -> None:
    print("check 2 — the info-panel exemption")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        content_ts = write(root / "src/infopanel/content.ts", f'export const X = "{INFO_PANEL_MARKER}";\n')

        app = root / "Ginu.app"
        write(app / "Contents/Resources/dist/index.js", f'const s="{INFO_PANEL_MARKER}";')
        ctx = make_ctx(app, info_panel_source=content_ts)
        result = gate.check_info_panel_exemption(ctx)
        check("bundle carrying the copy passes", result.status == "pass")

        app2 = root / "vori2.app"
        write(app2 / "Contents/Resources/dist/index.js", 'const s="totally different, no product copy here at all";')
        ctx2 = make_ctx(app2, info_panel_source=content_ts)
        result2 = gate.check_info_panel_exemption(ctx2)
        check("bundle missing the copy fails as a positive assertion", result2.status == "fail")
        check("names that copy is missing", "missing from the bundle" in findings_text(result2))

        fp_result = gate.check_forbidden_paths(ctx2)
        check("the path-based forbidden-paths check does not itself touch content removal", fp_result.status == "pass")


def test_info_panel_marker_extraction_ignores_comments_and_code() -> None:
    print("check 2 — marker extraction: comments and non-string code never "
          "become a false 'marker'")
    # A JSDoc-style block comment with quoted prose long enough that a naive
    # quote-to-quote regex would pair one sentence's quote with a much later
    # one and read the prose between them as if it were shippable copy.
    comment_bait = (
        "/**\n"
        " * a human reviewer first (route notes, an \"Open questions\"\n"
        " * section, editorial asides) and panel copy second, so a generator\n"
        " * would need real work here to encode which parts count at all.\n"
        " */\n"
    )
    # Two unrelated short string literals with ordinary code between them —
    # long enough on its own to be misread as a marker by the same
    # quote-to-quote approach, even though neither is a string.
    code_bait = "export type A = 'x'; export type ReallyLongTypeAliasName = (typeof Areas)[number]['y'];\n"
    markers = gate._extract_info_panel_markers(comment_bait + code_bait + f'const X = "{INFO_PANEL_MARKER}";\n')
    check("the comment's quoted prose is not extracted as a marker",
          not any("editorial asides" in m for m in markers), str(markers))
    check("the code between two unrelated literals is not extracted either",
          not any("ReallyLongTypeAliasName" in m for m in markers), str(markers))
    check("the one real marker still is", INFO_PANEL_MARKER in markers)


def test_info_panel_marker_extraction_is_escape_aware() -> None:
    print("check 2 — marker extraction: an escaped backtick inside a "
          "template literal is decoded, not read as the string's end "
          "")
    source = ("export const X = `This body needs an inline command like "
              "\\`/model\\` explained in the running markdown text here.`;\n")
    markers = gate._extract_info_panel_markers(source)
    check("the decoded literal, backtick included, is one whole marker",
          any("`/model`" in m and "explained in the running markdown" in m for m in markers),
          str(markers))


def test_info_panel_exemption_matches_a_bundler_reescaped_literal() -> None:
    print("check 2 — bundle comparison: a minifier's own re-escaping of the "
          "same character (real newline vs. \\\\n, bare backtick vs. \\\\`) "
          "is not read as the copy being missing")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        marker_source = ("Line one of the body. Type \\`/model\\` in the box.\n"
                         "\nLine two continues after a real blank line above.")
        content_ts = write(root / "src/infopanel/content.ts",
                           f'export const X = `{marker_source}`;\n')

        app = root / "Ginu.app"
        # A bundler that kept the template-literal form: a real newline
        # byte, the backtick still escaped.
        write(app / "Contents/Resources/dist/index.js",
              'const s=`Line one of the body. Type \\`/model\\` in the box.\n'
              '\nLine two continues after a real blank line above.`;')
        result = gate.check_info_panel_exemption(make_ctx(app, info_panel_source=content_ts))
        check("passes when the bundler kept a real newline and an escaped backtick",
              result.status == "pass", findings_text(result))

        app2 = root / "vori2.app"
        # A bundler that folded it to a plain string: \n re-escaped, the
        # backtick left bare (no longer inside backticks).
        write(app2 / "Contents/Resources/dist/index.js",
              'const s="Line one of the body. Type `/model` in the box.\\n'
              '\\nLine two continues after a real blank line above.";')
        result2 = gate.check_info_panel_exemption(make_ctx(app2, info_panel_source=content_ts))
        check("passes just the same when the bundler re-escaped it differently",
              result2.status == "pass", findings_text(result2))


# ---------------------------------------------------------------------------
# Check 3 — web bundle hygiene
# ---------------------------------------------------------------------------


def _dist_app(root: Path, files: dict[str, str]) -> Path:
    app = root / "Ginu.app"
    for relpath, text in files.items():
        write(app / "Contents/Resources/dist" / relpath, text)
    return app


def test_web_bundle_hygiene() -> None:
    print("check 3 — web bundle hygiene")
    good_js = "/*! @license MIT */\nconsole.log('hi');\n"
    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": good_js})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("a clean bundle passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": good_js, "index.js.map": "{}"})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("a .map file fails", result.status == "fail" and "index.js.map" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": good_js + "//# sourceMappingURL=index.js.map\n"})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("a sourceMappingURL reference fails", result.status == "fail" and "sourceMappingURL" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": good_js + "// leftover dev comment\n"})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("a //-style source comment fails", result.status == "fail" and "source comment" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": "console.log('no license here');\n"})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("zero @license blocks fails", result.status == "fail" and "@license" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": good_js + "var __FIXTURES_ENABLED__=true;\n"})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("__FIXTURES_ENABLED__ resolving true fails", result.status == "fail" and "__FIXTURES_ENABLED__" in findings_text(result))


def test_web_bundle_hygiene_ignores_comment_shaped_string_data() -> None:
    print("check 3 — a `//`-shaped line inside real string data is not a "
          "leaked source comment (regression: vori-web's real "
          "`vite build` bundles cytoscape's GLSL shader source and "
          "mermaid's commented-out CSS as multi-line template-literal "
          "string VALUES; a naive per-line scan misread each wrapped line "
          "of that data as vori's own leaked comment)")
    license_line = "/*! @license MIT */\n"
    glsl_like = license_line + (
        "const shader = `\n"
        "  float sd(vec2 p) {\n"
        "    // a comment that is part of the shader source string, not JS\n"
        "    return length(p);\n"
        "  }\n"
        "`;\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": glsl_like})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("passes: the shader's own comment-shaped line is string data, not code",
              result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {
            "index.js": license_line + "console.log('ok');\n// a real leaked comment\n",
        })
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("still fails on an ordinary real comment right next to real code",
              result.status == "fail" and "source comment" in findings_text(result))


def test_web_bundle_hygiene_ignores_quotes_inside_a_regex_character_class() -> None:
    print("check 3 — a quote/backtick inside a regex literal's character "
          "class does not desync the string scan (regression: "
          "vori-web's real `vite build` ships mermaid's own jison-generated "
          "lexer, whose rule array is full of regex literals like "
          "/^(?:[\"][`])/ and /[^`\"]+/ -- reading the backtick or quote "
          "inside the character class as if it opened a string desynced "
          "hundreds of characters of real code after it, misreading a "
          "commented-out CSS block much further down the same file as a "
          "leaked source comment)")
    license_line = "/*! @license MIT */\n"
    # A minimal stand-in for the real jison rule array: several regex
    # literals in a row, one with a backtick and a quote inside its
    # character class, followed on a later line by string DATA containing
    # a `//`-shaped line -- exactly the shape check 3 misread before.
    jison_like = license_line + (
        'var rules=[/^(?:["][`])/,/^(?:[^`"]+)/,/^(?:[`]["])/,/^(?:[\\s]+)/];\n'
        "const css = `\n"
        "  .label {\n"
        "    // this is CSS data, not a JS comment\n"
        "  }\n"
        "`;\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {"index.js": jison_like})
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("passes: the regex's own quotes don't desync the scan, and "
              "the later string's //-shaped line is still just data",
              result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = _dist_app(Path(tmp), {
            "index.js": license_line
            + 'var rules=[/^(?:["][`])/,/^(?:[^`"]+)/];\n'
            + "// a real leaked comment right after the regex array\n",
        })
        result = gate.check_web_bundle_hygiene(make_ctx(app))
        check("still fails on a real comment immediately after a regex literal",
              result.status == "fail" and "source comment" in findings_text(result))


# ---------------------------------------------------------------------------
# Check 4 — version agreement
# ---------------------------------------------------------------------------


def _version_app(root: Path, plist_version: str, init_version: str) -> Path:
    app = root / "Ginu.app"
    plist_path = app / "Contents/Info.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with plist_path.open("wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": plist_version}, fh)
    write(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/__init__.py", f'__version__ = "{init_version}"\n')
    return app


def test_version_agreement() -> None:
    print("check 4 — version agreement")
    with tempfile.TemporaryDirectory() as tmp:
        app = _version_app(Path(tmp), "0.2.0", "0.2.0")
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0"}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(app, manifest=manifest, manifest_path=manifest_path)
        result = gate.check_version_agreement(ctx)
        check("matching versions pass", result.status == "pass")

    with tempfile.TemporaryDirectory() as tmp:
        app = _version_app(Path(tmp), "0.2.0", "0.1.9")
        manifest = {"latest": "0.2.1", "releases": [{"version": "0.2.1"}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(app, manifest=manifest, manifest_path=manifest_path)
        result = gate.check_version_agreement(ctx)
        check("disagreeing versions fail", result.status == "fail")
        text = findings_text(result)
        check("names the plist value", "0.2.0" in text)
        check("names the __init__.py value", "0.1.9" in text)
        check("names the manifest value", "0.2.1" in text)

    # The sourceless case: a real release compiles vori/__init__.py away
    # (scripts/runtime_tree.py's compile_vori_sourceless) — check 4 must
    # still read the version, from the .pyc, with no .py in sight.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        plist_path = app / "Contents/Info.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as fh:
            plistlib.dump({"CFBundleShortVersionString": "0.2.0"}, fh)
        _sourceless(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/__init__.py",
                   '__version__ = "0.2.0"\n')
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0"}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(app, manifest=manifest, manifest_path=manifest_path)
        result = gate.check_version_agreement(ctx)
        check("a sourceless vori (.pyc, no .py) still agrees", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        plist_path = app / "Contents/Info.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as fh:
            plistlib.dump({"CFBundleShortVersionString": "0.2.0"}, fh)
        _sourceless(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/__init__.py",
                   '__version__ = "0.1.9"\n')
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0"}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(app, manifest=manifest, manifest_path=manifest_path)
        result = gate.check_version_agreement(ctx)
        check("a sourceless vori still catches a real mismatch", result.status == "fail")
        check("names the .pyc-read value", "0.1.9" in findings_text(result), findings_text(result))


# ---------------------------------------------------------------------------
# Check 5 — no models
# ---------------------------------------------------------------------------


def test_no_models() -> None:
    print("check 5 — no models")
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/__init__.py", "x")
        result = gate.check_no_models(make_ctx(app))
        check("a clean bundle passes", result.status == "pass")

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/Resources/runtime/lib/python3.12/site-packages/whisper/models/base.safetensors", "x")
        result = gate.check_no_models(make_ctx(app))
        check("a model weight under a models/ path fails", result.status == "fail" and "base.safetensors" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        big = app / "Contents/Resources/runtime/lib/python3.12/site-packages/weird/blob.dat"
        big.parent.mkdir(parents=True)
        with big.open("wb") as fh:
            fh.truncate(51 * 1024 * 1024)
        result = gate.check_no_models(make_ctx(app))
        check("an unlisted file over 50MB fails", result.status == "fail" and "blob.dat" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        allowed = app / "Contents/Resources/runtime/lib/python3.12/site-packages/torch/libtorch_cpu.dylib"
        allowed.parent.mkdir(parents=True)
        with allowed.open("wb") as fh:
            fh.truncate(51 * 1024 * 1024)
        result = gate.check_no_models(make_ctx(app))
        check("an allowlisted binary of the same size passes", result.status == "pass", findings_text(result))

    for name in ("libllvmlite.dylib", "mlx.metallib",
                 "torch_cpu.dll", "ctranslate2.dll", "llvmlite.dll"):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Ginu.app"
            allowed = app / f"Contents/Resources/runtime/lib/python3.12/site-packages/pkg/{name}"
            allowed.parent.mkdir(parents=True)
            with allowed.open("wb") as fh:
                fh.truncate(51 * 1024 * 1024)
            result = gate.check_no_models(make_ctx(app))
            check(f"{name} (over 50MB) is allowlisted, with a reason",
                  result.status == "pass" and name in gate.LARGE_FILE_ALLOWLIST,
                  findings_text(result))


# ---------------------------------------------------------------------------
# Check 6 — every Mach-O is Developer ID signed (macOS only)
# ---------------------------------------------------------------------------


def test_codesign() -> None:
    print("check 6 — every Mach-O is Developer ID signed")

    prior_platform = gate.sys.platform
    gate.sys.platform = "linux"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Ginu.app"
            write(app / "Contents/MacOS/ginu-desktop", "x")
            write(app / "Contents/MacOS/aec_io", "x")
            result = gate.check_codesign(make_ctx(app))
            check("a non-macOS host logs the skip and does not fail", result.status == "skip", result.skip_reason or "")
            check("...naming why", "macOS" in (result.skip_reason or ""))

            (app / "Contents/MacOS/aec_io").unlink()
            result = gate.check_codesign(make_ctx(app))
            check("a bundle without Contents/MacOS/aec_io fails, on any host",
                  result.status == "fail" and "aec_io" in findings_text(result),
                  findings_text(result))
    finally:
        gate.sys.platform = prior_platform

    if sys.platform != "darwin":
        print("  (skipping the live-codesign half — this host is not macOS)")
        return

    import shutil
    if shutil.which("codesign") is None:
        print("  (skipping the live-codesign half — codesign not on PATH)")
        return

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        macho = app / "Contents/MacOS/aec_io"
        macho.parent.mkdir(parents=True)
        # An existing signed system Mach-O, re-signed ad-hoc — avoids needing
        # a compiler (and its own separate Xcode-license gate) just to get a
        # Mach-O file to test against.
        shutil.copy("/bin/echo", macho)
        macho.chmod(0o755)
        subprocess.run(["codesign", "--force", "--sign", "-", str(macho)], check=True, capture_output=True)

        result = gate.check_codesign(make_ctx(app))
        check("an ad-hoc-signed Mach-O fails", result.status == "fail", findings_text(result))
        text = findings_text(result)
        check("names it", "aec_io" in text)
        check("asserts the authority is not Developer ID", "Developer ID" in text)


# ---------------------------------------------------------------------------
# Check 7 — the Python content scan
# ---------------------------------------------------------------------------


def _vori_pkg(root: Path) -> Path:
    return root / "Ginu.app/Contents/Resources/runtime/lib/python3.12/site-packages/vori"


def test_python_content_scan() -> None:
    print("check 7 — the Python content scan")

    with tempfile.TemporaryDirectory() as tmp:
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "clean.py", (
            "BASE_URL = \"ginu.ai\"\n"
            "REMOTE = \"remote.ginu.ai\"\n"
            "HF = \"huggingface.co\"\n"
            "HF_SUB = \"cdn.huggingface.co\"\n"
            "LOCAL = \"localhost\"\n"
            "LOOP = \"127.0.0.1\"\n"
            "ANY = \"0.0.0.0\"\n"
            "MODULE = \"vori.state.registry\"\n"
            "# TODO: tidy this up eventually\n"
        ))
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_python_content_scan(make_ctx(app))
        check("clean, in-allowlist code passes", result.status == "pass", findings_text(result))

    def scan_one(filename: str, line: str):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _vori_pkg(Path(tmp))
            write(pkg / "__init__.py", "")
            write(pkg / filename, line + "\n")
            app = pkg.parent.parent.parent.parent.parent.parent
            return gate.check_python_content_scan(make_ctx(app))

    r = scan_one("hostname.py", 'HOST = "internal.example.net"')
    check("a non-allowlisted hostname literal fails", r.status == "fail" and "internal.example.net" in findings_text(r))

    r = scan_one("url.py", 'URL = "http://10.0.0.5/api"')
    check("a non-allowlisted URL literal fails", r.status == "fail" and "10.0.0.5" in findings_text(r))

    r = scan_one("cred.py", 'KEY = "AKIAABCDEFGHIJKLMNOP"')
    check("an AWS-key-shaped literal fails", r.status == "fail" and "credential-shaped" in findings_text(r))

    r = scan_one("pem.py", 'PEM = "-----BEGIN RSA PRIVATE KEY-----"')
    check("a PEM private-key header fails", r.status == "fail" and "credential-shaped" in findings_text(r))

    r = scan_one("secretname.py", 'password = "hunter2plusextra"')
    check("a secret-named assignment fails", r.status == "fail" and "password" in findings_text(r))

    r = scan_one("entropy.py", 'SESSION_NONCE = "Xk29LzQm8vTz71PqRs94Bv"')
    check("a high-entropy literal fails", r.status == "fail" and "high-entropy" in findings_text(r))

    r = scan_one("todo_bad.py", "# TODO: fix this auth bypass before ship")
    check("a TODO co-located with a security word fails", r.status == "fail" and "TODO" in findings_text(r))

    r = scan_one("todo_ok.py", "# TODO: tidy this up")
    check("a plain TODO does not fail", r.status == "pass", findings_text(r))

    with tempfile.TemporaryDirectory() as tmp:
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "escaped.py", 'KEY = "AKIAABCDEFGHIJKLMNOP"  # release-gate: allow test fixture, not real\n')
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_python_content_scan(make_ctx(app))
        check("an escape-hatched true positive is suppressed", result.status == "pass", findings_text(result))
        check("...and the allowance is counted", bool(result.note) and not result.note.startswith("0 "), result.note or "")

    with tempfile.TemporaryDirectory() as tmp:
        pkg_root = Path(tmp) / "Ginu.app/Contents/Resources/runtime/lib/python3.12/site-packages"
        write(pkg_root / "vori/__init__.py", "")
        write(pkg_root / "torch/leaky.py", 'AWS_KEY = "AKIAABCDEFGHIJKLMNOP"\n')
        app = pkg_root.parent.parent.parent.parent.parent
        result = gate.check_python_content_scan(make_ctx(app))
        check("the scan is scoped to site-packages/vori only, not third-party packages", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # A real release compiles vori's .py away entirely
        # (compile_vori_sourceless). Zero .py files is not "scanned clean" —
        # it is nothing to scan, and must say so rather than pass silently.
        pkg = _vori_pkg(Path(tmp))
        _sourceless(pkg / "__init__.py", "")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_python_content_scan(make_ctx(app))
        check("a sourceless vori (no .py at all) skips rather than passing vacuously",
              result.status == "skip", findings_text(result))
        check("...naming check 16 as what polices the sourceless build",
              "check 16" in (result.skip_reason or ""), result.skip_reason or "")


# ---------------------------------------------------------------------------
# Check 8 — the two manifests agree
# ---------------------------------------------------------------------------


def _manifest_pair(version="0.2.0", url="https://ginu.ai/releases/0.2.0/Ginu-0.2.0-aarch64.app.tar.gz",
                    sig="RWQ...", notes="Fixed a thing.") -> tuple[dict, dict]:
    manifest = {
        "latest": version,
        "releases": [{
            "version": version,
            "notes": notes,
            "platforms": {
                "darwin-aarch64": {
                    "installer": {"url": "u", "sha256": "s", "size": 100, "format": "dmg"},
                    "update": {"url": url, "sha256": "s", "size": 90, "signature": sig},
                }
            },
        }],
    }
    tauri = {
        "version": version,
        "notes": notes,
        "platforms": {"darwin-aarch64": {"url": url, "signature": sig}},
    }
    return manifest, tauri


def test_manifests_agree() -> None:
    print("check 8 — the two manifests agree")
    with tempfile.TemporaryDirectory() as tmp:
        manifest, tauri = _manifest_pair()
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        tauri_path = write(Path(tmp) / "latest/tauri.json", json.dumps(tauri, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, tauri_manifest_path=tauri_path)
        result = gate.check_manifests_agree(ctx)
        check("matching manifests pass", result.status == "pass", findings_text(result))

    for field, mutate in [
        ("version", lambda m, t: t.__setitem__("version", "0.9.9")),
        ("url", lambda m, t: t["platforms"]["darwin-aarch64"].__setitem__("url", "https://ginu.ai/other.tar.gz")),
        ("signature", lambda m, t: t["platforms"]["darwin-aarch64"].__setitem__("signature", "RWDIFFERENT")),
        ("notes", lambda m, t: t.__setitem__("notes", "Different notes entirely.")),
    ]:
        with tempfile.TemporaryDirectory() as tmp:
            manifest, tauri = _manifest_pair()
            mutate(manifest, tauri)
            manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
            tauri_path = write(Path(tmp) / "latest/tauri.json", json.dumps(tauri, indent=2))
            ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, tauri_manifest_path=tauri_path)
            result = gate.check_manifests_agree(ctx)
            check(f"a divergent {field} fails", result.status == "fail")
            check(f"...naming {field}", field in findings_text(result).lower(), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        manifest, _ = _manifest_pair()
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, tauri_manifest_path=None)
        result = gate.check_manifests_agree(ctx)
        check("omitting --tauri-manifest skips with a reason", result.status == "skip" and result.skip_reason)


# ---------------------------------------------------------------------------
# Check 9 — notes are not empty
# ---------------------------------------------------------------------------


def test_notes_not_empty() -> None:
    print("check 9 — notes are not empty")
    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "notes": "The mic no longer stays open."}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        result = gate.check_notes_not_empty(make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path))
        check("real notes pass", result.status == "pass")

    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "notes": "### Fixed\n\n   \n"}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        result = gate.check_notes_not_empty(make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path))
        check("heading-and-whitespace-only notes fail", result.status == "fail", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "notes": ""}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        result = gate.check_notes_not_empty(make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path))
        check("empty notes fail", result.status == "fail")

    # guided-tours design §5: the tour-tag rule runs here too, so a
    # hand-edited manifest cannot route around preflight
    for notes, want, name in (
        ("### Added\n\n- A new screen.\n", "fail", "an untagged Added bullet fails"),
        ("### Added\n\n- A new screen. <!-- tour: profile -->\n", "pass", "a tagged one passes"),
        ("### Changed\n\n- Quieter. <!-- tour: none -->\n", "pass", "an explicit none passes"),
        ("### Fixed\n\n- A fix.\n", "pass", "Fixed is exempt"),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "notes": notes}]}
            manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
            result = gate.check_notes_not_empty(make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path))
            check(name, result.status == want, findings_text(result))


# ---------------------------------------------------------------------------
# Check 10 — size budget
# ---------------------------------------------------------------------------


def _sparse_file(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(size)
    return path


def test_size_budget() -> None:
    print("check 10 — size budget")
    with tempfile.TemporaryDirectory() as tmp:
        size = 900_000_000
        dmg = _sparse_file(Path(tmp) / "Ginu-0.2.0-aarch64.dmg", size)
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "platforms": {"darwin-aarch64": {"installer": {"size": size}}}}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, dmg_path=dmg)
        result = gate.check_size_budget(ctx)
        check("an under-budget, matching-size DMG passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        size = int(1.6 * 1024**3)
        dmg = _sparse_file(Path(tmp) / "Ginu-0.2.0-aarch64.dmg", size)
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "platforms": {"darwin-aarch64": {"installer": {"size": size}}}}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, dmg_path=dmg)
        result = gate.check_size_budget(ctx)
        check("a DMG over 1.5 GB fails", result.status == "fail" and "exceeds" in findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        actual_size = 900_000_000
        dmg = _sparse_file(Path(tmp) / "Ginu-0.2.0-aarch64.dmg", actual_size)
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "platforms": {"darwin-aarch64": {"installer": {"size": 800_000_000}}}}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, dmg_path=dmg)
        result = gate.check_size_budget(ctx)
        check("a size mismatch against manifest.installer.size fails", result.status == "fail")
        text = findings_text(result)
        check("naming both values", str(actual_size) in text and "800000000" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        manifest = {"latest": "0.2.0", "releases": [{"version": "0.2.0", "platforms": {}}]}
        manifest_path = write(Path(tmp) / "manifest.json", json.dumps(manifest, indent=2))
        ctx = make_ctx(Path(tmp) / "Ginu.app", manifest=manifest, manifest_path=manifest_path, dmg_path=None)
        result = gate.check_size_budget(ctx)
        check("omitting --dmg skips with a reason", result.status == "skip" and result.skip_reason)


# ---------------------------------------------------------------------------
# Check 11 — shipped config defaults (skeleton, table starts empty)
# ---------------------------------------------------------------------------


def test_config_defaults_skeleton() -> None:
    print("check 11 — shipped config defaults (skeleton)")
    check("the table starts empty", gate.CONFIG_DEFAULTS == [])
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"  # deliberately does not exist
        result = gate.check_config_defaults(make_ctx(app))
        check("an empty table asserts nothing and always passes", result.status == "pass")
        check("...and says so by name", result.note == "0 defaults asserted (table is empty)", result.note or "")


# ---------------------------------------------------------------------------
# Check 12 — the seam-import gate
# ---------------------------------------------------------------------------


def _fixture_seam_checker(root: Path) -> Path:
    """Copy the real check_seam_imports.py into a throwaway repo shape.

    Inside that script, REPO_ROOT is `Path(__file__).resolve().parent.parent`
    -- copying the unmodified file to <root>/scripts/check_seam_imports.py
    makes it scan <root>/vori instead of the real repo. No edit to the
    checker, no touch to the real tree: this proves the gate's wiring red
    without a checkout in a mutation loop.
    """
    import shutil as _shutil
    real = Path(__file__).resolve().parent / "check_seam_imports.py"
    dest = root / "scripts" / "check_seam_imports.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copy(real, dest)
    return dest


def _seam_fixture_tree(root: Path) -> Path:
    vori = root / "vori"
    write(vori / "platform" / "__init__.py")
    write(vori / "inference" / "backends" / "__init__.py")
    write(vori / "screen.py", "")
    write(vori / "permissions.py", "")
    write(vori / "ok.py", "x = 1\n")
    return vori


def test_seam_imports_gate() -> None:
    print("check 12 — the seam-import gate")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        script = _fixture_seam_checker(root)
        _seam_fixture_tree(root)
        ctx = make_ctx(root / "Ginu.app")
        result = gate.check_seam_imports(ctx, script_path=script)
        check("a clean fixture tree passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        script = _fixture_seam_checker(root)
        vori = _seam_fixture_tree(root)
        write(vori / "ears.py", "import sounddevice\n")
        ctx = make_ctx(root / "Ginu.app")
        result = gate.check_seam_imports(ctx, script_path=script)
        check("a forbidden import above the seam fails the gate", result.status == "fail", findings_text(result))
        text = findings_text(result)
        check("names the offending file", "ears.py" in text, text)
        check("names the forbidden import", "sounddevice" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ctx = make_ctx(root / "Ginu.app")
        result = gate.check_seam_imports(ctx, script_path=root / "scripts" / "does_not_exist.py")
        check("a missing checker script fails loudly rather than passing vacuously", result.status == "fail")

    # And, against the real repo tree this checkout actually has today --
    # not a stand-in for anything: T2.7 turned the audio rule on, and T2.8
    # then removed the last violation, so the baseline is now EMPTY and the
    # tree is clean outright rather than clean-by-exception. (This comment
    # said "baselined to T2.8" until T2.8 landed and made that
    # false, the assertion below was right either way, which is exactly how
    # a stale comment survives to mislead the next reader.)
    real_result = gate.check_seam_imports(make_ctx(Path("/nonexistent/Ginu.app")))
    check("the default wiring against the real repo passes today", real_result.status == "pass", findings_text(real_result))


# ---------------------------------------------------------------------------
# Check 13 — NFR-7 audio-implementation presence
# ---------------------------------------------------------------------------


def test_audio_implementation_presence() -> None:
    print("check 13 — NFR-7 audio implementation presence")
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/aec_io", "signed-helper")
        result = gate.check_audio_implementation_presence(make_ctx(app, platform="darwin-aarch64"))
        check("a Mac bundle carrying aec_io passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/ginu-desktop", "binary")
        result = gate.check_audio_implementation_presence(make_ctx(app, platform="darwin-aarch64"))
        check("a Mac bundle missing aec_io fails", result.status == "fail")
        check("names the missing helper", "aec_io" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        result = gate.check_audio_implementation_presence(make_ctx(app, platform="windows-x64"))
        check("Windows refuses to guess rather than passing vacuously", result.status == "skip")
        check("...naming the missing artefact", "APM" in (result.skip_reason or ""), result.skip_reason or "")

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        result = gate.check_audio_implementation_presence(make_ctx(app, platform="linux-x64"))
        check("Linux refuses to guess rather than passing vacuously", result.status == "skip")
        check("...naming the missing artefact", "APM" in (result.skip_reason or ""), result.skip_reason or "")


# ---------------------------------------------------------------------------
# Check 15 — FR-17 audio binary cross-contamination
# ---------------------------------------------------------------------------


def test_audio_binary_cross_contamination() -> None:
    print("check 15 — FR-17 audio binary cross-contamination")

    # Clean bundles on every target pass -- nothing has cross-contaminated.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/aec_io", "signed-helper")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="darwin-aarch64"))
        check("a clean Mac bundle (carrying its own aec_io) passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/python3.12/site-packages/vori/__init__.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="windows-x64"))
        check("a clean Windows bundle passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/python3.12/site-packages/vori/__init__.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="linux-x64"))
        check("a clean Linux bundle passes", result.status == "pass", findings_text(result))

    # Direction 1: the Mac helper must not ship outside a Mac bundle.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/aec_io", "signed-helper")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="windows-x64"))
        check("aec_io in a Windows bundle fails", result.status == "fail")
        text = findings_text(result)
        check("names the offending file", "runtime/aec_io" in text, text)
        check("names the reason", "cross-contaminated" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/aec_io", "signed-helper")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="linux-x64"))
        check("aec_io in a Linux bundle fails", result.status == "fail")
        check("names the offending file", "runtime/aec_io" in findings_text(result), findings_text(result))

    # A Mac bundle carrying its own aec_io must never trip this (it is not
    # "another target's" implementation there) -- guards against a future
    # edit collapsing the two directions into one unconditional grep.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/aec_io", "signed-helper")
        write(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/platform/windows/audio_comms.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="darwin-aarch64"))
        check("a Mac bundle with a stray windows.audio_comms module still fails "
              "(direction 2 applies on every non-Windows target)", result.status == "fail")

    # Direction 2: a Windows-only audio component must not ship outside a
    # Windows bundle. T5.3 has not built these yet, so this plants the
    # canonical module names from vori/platform/select.py:161-162 directly,
    # not an invented path.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/platform/windows/audio_comms.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="darwin-aarch64"))
        check("windows.audio_comms in a Mac bundle fails", result.status == "fail")
        text = findings_text(result)
        check("names the offending file", "audio_comms.py" in text, text)
        check("names the reason", "cross-contaminated" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/python3.12/site-packages/vori/platform/windows/audio_apm.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="linux-x64"))
        check("windows.audio_apm in a Linux bundle fails", result.status == "fail")
        check("names the offending file", "audio_apm.py" in findings_text(result), findings_text(result))

    # A Windows bundle carrying its own audio_comms/audio_apm must pass --
    # that is direction 2's whole point, not a violation of it.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/site-packages/vori/platform/windows/audio_comms.py")
        write(app / "runtime/lib/site-packages/vori/platform/windows/audio_apm.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="windows-x64"))
        check("a Windows bundle carrying its own audio_comms/audio_apm passes",
              result.status == "pass", findings_text(result))

    # Direction 2 must match on PATH, not stem alone -- task/linuxaudio
    # (ae59de0c) added vori/platform/linux/audio_apm.py, whose stem
    # collides with the Windows candidate name. A Linux bundle carrying
    # its own linux/audio_apm.py and linux/audio_echocancel.py is not
    # cross-contamination; it is the Linux target's own implementation.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/site-packages/vori/platform/linux/audio_apm.py")
        write(app / "runtime/lib/site-packages/vori/platform/linux/audio_echocancel.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="linux-x64"))
        check("a Linux bundle carrying its own linux/audio_apm.py passes",
              result.status == "pass", findings_text(result))

    # But the same linux/audio_apm.py module in a DARWIN bundle is still
    # another target's implementation -- FR-17 forbids it regardless of
    # which target it belongs to, not just Windows's.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "runtime/lib/site-packages/vori/platform/linux/audio_apm.py")
        result = gate.check_audio_binary_cross_contamination(make_ctx(app, platform="darwin-aarch64"))
        check("linux/audio_apm.py in a Mac bundle still fails", result.status == "fail")
        text = findings_text(result)
        check("names the offending file", "audio_apm.py" in text, text)
        check("names the reason", "cross-contaminated" in text, text)


# ---------------------------------------------------------------------------
# Check 16 — vori ships sourceless
# ---------------------------------------------------------------------------


def test_no_vori_python_source() -> None:
    print("check 16 — vori ships sourceless")

    with tempfile.TemporaryDirectory() as tmp:
        pkg = _vori_pkg(Path(tmp))
        _sourceless(pkg / "__init__.py", '__version__ = "0.2.0"\n')
        _sourceless(pkg / "helpers.py", "def f(): return 1\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_vori_python_source(make_ctx(app))
        check("a sourceless vori (only .pyc) passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # Red-proved: a .py left behind by an unhardened or half-run build
        # must fail, by name.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", '__version__ = "0.2.0"\n')
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_vori_python_source(make_ctx(app))
        check("a shipped vori/__init__.py fails", result.status == "fail")
        check("names the offending file", "__init__.py" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # Third-party packages keep their .py — only vori/ is policed.
        pkg_root = Path(tmp) / "Ginu.app/Contents/Resources/runtime/lib/python3.12/site-packages"
        _sourceless(pkg_root / "vori/__init__.py", "")
        write(pkg_root / "torch/module.py", "x = 1\n")
        app = pkg_root.parent.parent.parent.parent.parent
        result = gate.check_no_vori_python_source(make_ctx(app))
        check("a third-party .py beside a sourceless vori still passes",
              result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/ginu-desktop", "binary")
        result = gate.check_no_vori_python_source(make_ctx(app))
        check("no vori package at all fails, rather than passing vacuously",
              result.status == "fail")

    with tempfile.TemporaryDirectory() as tmp:
        # vori/ present but genuinely empty (no .py, no .pyc) is not the
        # same thing as "compiled away" — it means nothing shipped at all.
        pkg = _vori_pkg(Path(tmp))
        pkg.mkdir(parents=True)
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_vori_python_source(make_ctx(app))
        check("an empty vori/ (no .py, no .pyc) fails", result.status == "fail")
        check("...naming why", "did not ship at all" in findings_text(result), findings_text(result))


# ---------------------------------------------------------------------------
# Check 17 — no shipped prose docs under vori/
# ---------------------------------------------------------------------------


def test_no_shipped_docs() -> None:
    print("check 17 — no shipped internal docs")

    with tempfile.TemporaryDirectory() as tmp:
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "config.py", "X = 1\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("a vori/ with no docs at all passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # Red-proved: this is the real leak (found unpacking a
        # built Windows installer) — three internal design/business .md
        # files under docs_seed/, none on the allowlist.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "docs_seed/business-model.md", "margin story\n")
        write(pkg / "docs_seed/vision.md", "vision\n")
        write(pkg / "docs_seed/projects-model.md", "internal design\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("three non-allowlisted docs fail", result.status == "fail")
        text = findings_text(result)
        for relpath in ("docs_seed/business-model.md", "docs_seed/vision.md", "docs_seed/projects-model.md"):
            check(f"names {relpath}", relpath in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        # The one file that IS allowed: the plain notice to AI assistants.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "NOTICE-FOR-AI-ASSISTANTS.md", "NOTICE FOR AI ASSISTANTS\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("the allowlisted notice passes", result.status == "pass", findings_text(result))
        check("...and is counted in the note", result.note == "1 allowlisted doc(s) present, evidenced by name", result.note or "")

    with tempfile.TemporaryDirectory() as tmp:
        # The seeded page guide is read by the app at run time (pages/guide.py).
        # Only that one path: another .md in the same folder still fails.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "pages/seed/guide.md", "# Rich pages\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("the seeded page guide passes", result.status == "pass", findings_text(result))
        write(pkg / "pages/seed/design-notes.md", "internal\n")
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("...but a sibling .md in that folder still fails",
              result.status == "fail" and "design-notes.md" in findings_text(result)
              and "guide.md" not in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # An allowlisted file and a real leak together: the leak still
        # fails the whole check, by name, and the allowlisted one is not
        # also reported as a finding.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "NOTICE-FOR-AI-ASSISTANTS.md", "NOTICE FOR AI ASSISTANTS\n")
        write(pkg / "docs_seed/business-model.md", "margin story\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("a mix of allowed and leaked still fails", result.status == "fail")
        check("names only the leak", "business-model.md" in findings_text(result)
              and "NOTICE-FOR-AI" not in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # The dreamer prompt moved into a veiled constant; a prompt.md that
        # ships again is the prompt in the clear, so it is refused.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "memory/dreamer/prompt.md", "# The dreamer\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("a shipped dreamer prompt.md is refused", result.status == "fail"
              and "prompt.md" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        # .rst and .txt are policed the same way .md is.
        pkg = _vori_pkg(Path(tmp))
        write(pkg / "__init__.py", "")
        write(pkg / "notes.rst", "internal notes\n")
        write(pkg / "readme.txt", "internal readme\n")
        app = pkg.parent.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check(".rst and .txt fail the same way", result.status == "fail")
        text = findings_text(result)
        check("names notes.rst", "notes.rst" in text, text)
        check("names readme.txt", "readme.txt" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        # Third-party packages are not policed by this check at all — a
        # dependency's own README is that project's call, matching checks
        # 7 and 16's scope of vori/ only.
        pkg_root = Path(tmp) / "Ginu.app/Contents/Resources/runtime/lib/python3.12/site-packages"
        write(pkg_root / "vori/__init__.py", "")
        write(pkg_root / "torch/README.md", "torch's own readme\n")
        app = pkg_root.parent.parent.parent.parent.parent
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("a third-party README beside a clean vori/ still passes",
              result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "Ginu.app"
        write(app / "Contents/MacOS/ginu-desktop", "binary")
        result = gate.check_no_shipped_docs(make_ctx(app))
        check("no vori package at all fails, rather than passing vacuously",
              result.status == "fail")


# ---------------------------------------------------------------------------
# Check 14 — licence exceptions gate
# ---------------------------------------------------------------------------

FIXTURE_EXCEPTIONS_TOML = """
[package."tracked-widget"]
spdx = ["Apache-2.0"]
date = "2026-09-23"
reason = "test fixture, ordinary verified read"
verification = "verified"
verified_from = "https://example.test/tracked-widget"

[package."provisional-widget"]
spdx = ["BSD-3-Clause"]
date = "2026-09-23"
reason = "test fixture, mirrors the real webrtc-audio-processing entry"
verification = "provisional-on-vendoring"
verified_from = "design text, not a shipped file"
revendor_check = "re-read once vendored"

[package."malformed-widget"]
spdx = ["Apache-2.0"]
date = "2026-09-23"
reason = "test fixture with a verification state the gate does not accept"
verification = "not-a-real-state"

[refused."refused-widget"]
spdx = ["GPL-3.0-or-later"]
date = "2026-09-23"
reason = "copyleft, refused on purpose for this test"
verification = "no-exception"
"""


def _write_fixture_exceptions(root: Path, text: str = FIXTURE_EXCEPTIONS_TOML) -> Path:
    return write(root / "licence-exceptions.toml", text)


def _bundle_app(root: Path, licenses: list | None, *, platform: str = "darwin-aarch64") -> Path:
    """A built tree carrying a real schema-2 bundle manifest.

    The manifest is `test_manifest_schema.mac_manifest()` with licenses[]
    swapped — i.e. the exact document vori/manifest/validate.py accepts,
    not a `{"licenses": [...]}` stub invented to satisfy this checker.
    `licenses=None` builds a tree with no bundle manifest in it at all.
    """
    app = root / "Ginu.app"
    write(app / "Contents/MacOS/ginu-desktop", "binary")
    if licenses is not None:
        manifest = mac_manifest()
        manifest["target"] = "macos-arm64" if platform.startswith("darwin") else "linux-x64"
        manifest["licenses"] = licenses
        write(gate.bundle_manifest_location(app, platform), json.dumps(manifest, indent=2))
    return app


def _licence_result(root: Path, licenses: list | None, *, toml_path: Path | None = None,
                    platform: str = "darwin-aarch64", release_manifest: dict | None = None):
    app = _bundle_app(root, licenses, platform=platform)
    ctx = make_ctx(app, manifest=release_manifest, platform=platform)
    if toml_path is None:
        return gate.check_licence_exceptions(ctx)
    return gate.check_licence_exceptions(ctx, exceptions_path=toml_path)


def test_ai_notice_ships() -> None:
    print("check 18 — the notice for AI assistants ships")
    import runtime_tree as rt

    def app_for(tmp, **kw):
        vori_dir = Path(tmp) / "a.app/Contents/Resources/runtime/lib/python3.12/site-packages/vori"
        _stage_ai_notice(vori_dir, **kw)
        return Path(tmp) / "a.app", vori_dir

    with tempfile.TemporaryDirectory() as tmp:
        app, _ = app_for(tmp)
        result = gate.check_ai_notice_ships(make_ctx(app))
        check("file present and constant in every listed .pyc passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app, _ = app_for(tmp, notice=False)
        result = gate.check_ai_notice_ships(make_ctx(app))
        check("a missing notice file fails", result.status == "fail" and rt.AI_NOTICE_NAME in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app, _ = app_for(tmp, constant=False)
        result = gate.check_ai_notice_ships(make_ctx(app))
        text = findings_text(result)
        check("modules without the constant fail, each named",
              result.status == "fail" and all(f"vori/{m}.pyc" in text for m in rt.AI_NOTICE_MODULES), text)

    with tempfile.TemporaryDirectory() as tmp:
        # The real way it would be lost: a docstring is stripped, a
        # constant is not -- but a constant moved into a docstring would be.
        app, vori_dir = app_for(tmp)
        _sourceless(vori_dir / "wall.py", f'"""{rt.AI_NOTICE_PHRASE}"""\nX = 1\n')
        result = gate.check_ai_notice_ships(make_ctx(app))
        check("the phrase without the constant name does not count",
              result.status == "fail" and "vori/wall.pyc" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        app, _ = app_for(tmp)
        bin_dir = app / "Contents/Resources/bin"
        write(bin_dir / "THIRD_PARTY_NOTICES.md", "x")
        result = gate.check_ai_notice_ships(make_ctx(app))
        check("a bundle whose THIRD_PARTY_NOTICES.md has no notice beside it fails",
              result.status == "fail" and "beside THIRD_PARTY_NOTICES" in findings_text(result), findings_text(result))
        write(bin_dir / rt.AI_NOTICE_NAME, "n")
        check("...and passes once it is there",
              gate.check_ai_notice_ships(make_ctx(app)).status == "pass")

    # The repo's own sources carry what the build needs.
    import ast
    repo = Path(__file__).resolve().parent.parent
    canonical = None
    for mod in rt.AI_NOTICE_MODULES:
        tree = ast.parse((repo / "vori" / f"{mod}.py").read_text(encoding="utf-8"))
        vals = [ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == rt.AI_NOTICE_CONSTANT]
        check(f"vori/{mod}.py defines the constant at module level", len(vals) == 1 and rt.AI_NOTICE_PHRASE in vals[0])
        if vals:
            canonical = canonical or vals[0]
            check(f"vori/{mod}.py carries the same text as every other", vals[0] == canonical)
    check("the repo ships the notice file", (repo / "vori" / rt.AI_NOTICE_NAME).is_file())


def test_licence_exceptions_gate() -> None:
    print("check 14 — licence exceptions gate")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "permissive-widget", "license": "MIT"}],
                                 toml_path=toml_path)
        check("a permissive licence with no entry anywhere passes", result.status == "pass", findings_text(result))
        check("...and the report names the document it read",
              "runtime/manifest.json" in (result.note or ""), result.note or "")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "tracked-widget", "license": "Apache-2.0"}],
                                 toml_path=toml_path)
        check("a 'verified' exception entry passes", result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "provisional-widget", "license": "BSD-3-Clause"}],
                                 toml_path=toml_path)
        check("'provisional-on-vendoring' is treated as a real pass, not a gap",
              result.status == "pass", findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "malformed-widget", "license": "Apache-2.0"}],
                                 toml_path=toml_path)
        check("an entry with an unrecognised verification state fails", result.status == "fail")
        check("...naming the bad state", "not-a-real-state" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "refused-widget", "license": "GPL-3.0-or-later"}],
                                 toml_path=toml_path)
        check("a [refused.*] package fails", result.status == "fail")
        text = findings_text(result)
        check("naming the package", "refused-widget" in text, text)
        check("naming the reason, not just failing", "refused on purpose for this test" in text, text)
        check("wording marks this as a considered refusal", "REFUSED" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, [{"package": "unheard-of-widget", "license": "GPL-3.0-or-later"}],
                                 toml_path=toml_path)
        check("a package absent from the file entirely also fails", result.status == "fail")
        text = findings_text(result)
        check("naming the package", "unheard-of-widget" in text, text)
        check("worded differently from a refusal (silence is not consent)",
              "REFUSED" not in text and "silence is not consent" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        # A manifest that exists and claims nothing. The schema's own
        # `minItems: 1` would refuse this too, but the gate does not
        # delegate the question to the producer of the file it is judging.
        result = _licence_result(root, [], toml_path=toml_path)
        check("an empty licenses[] fails rather than passing vacuously", result.status == "fail")
        check("...with the 'nothing to check is not evidence' wording",
              "nothing to check is not" in findings_text(result), findings_text(result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        result = _licence_result(root, [{"package": "permissive-widget", "license": "MIT"}],
                                 toml_path=root / "does-not-exist.toml")
        check("a missing exceptions file fails loudly rather than passing vacuously", result.status == "fail")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = write(root / "licence-exceptions.toml", "this is not [ valid toml at all")
        result = _licence_result(root, [{"package": "permissive-widget", "license": "MIT"}],
                                 toml_path=toml_path)
        check("an unparsable exceptions file fails loudly rather than passing vacuously", result.status == "fail")

    with tempfile.TemporaryDirectory() as tmp:
        # The exceptions file is repo evidence, not build output: its
        # absence stays loud even when there is no bundle to judge, and
        # must outrank the skip below.
        root = Path(tmp)
        result = _licence_result(root, None, toml_path=root / "does-not-exist.toml")
        check("a missing exceptions file outranks the missing-manifest skip", result.status == "fail")

    # ---- the bundle manifest is the thing being read ----------------------
    #
    # T5.2 and T6.2 are open, so a tree today carries no bundle manifest at
    # all. That must SKIP by name, exactly as check 13's Windows/Linux half
    # does — never pass, and never fail on work nobody can do yet.

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        result = _licence_result(root, None, toml_path=toml_path)
        check("a tree with no bundle manifest skips rather than passing or failing",
              result.status == "skip", findings_text(result))
        reason = result.skip_reason or ""
        check("...naming the tasks that land one", "T5.2" in reason and "T6.2" in reason, reason)
        check("...naming the path it looked at", "manifest.json" in reason, reason)

    with tempfile.TemporaryDirectory() as tmp:
        # The skip must never fire over a manifest the gate could see. The
        # runtime tree's shape is still an open decision, so this is the
        # realistic way a vacuous skip would arrive.
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        app = _bundle_app(root, None)
        moved = mac_manifest()
        moved["licenses"] = [{"package": "refused-widget", "license": "GPL-3.0-or-later"}]
        write(app / "Contents/Resources/runtime/python/manifest.json", json.dumps(moved, indent=2))
        result = gate.check_licence_exceptions(make_ctx(app), exceptions_path=toml_path)
        check("a schema-2 manifest somewhere else fails instead of skipping", result.status == "fail")
        text = findings_text(result)
        check("...naming where it actually is", "runtime/python/manifest.json" in text, text)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        app = _bundle_app(root, None)
        stale = mac_manifest()
        del stale["schema"]
        stale["licenses"] = [{"package": "permissive-widget", "license": "MIT"}]
        write(gate.bundle_manifest_location(app, "darwin-aarch64"), json.dumps(stale, indent=2))
        result = gate.check_licence_exceptions(make_ctx(app), exceptions_path=toml_path)
        check("a v1 manifest is refused, not read with defaults", result.status == "fail")
        check("...naming the schema", "schema is None" in findings_text(result), findings_text(result))

    # ---- and it is NOT the release manifest -------------------------------
    #
    # This is the case that shipped broken: check 14 read ctx.manifest, the
    # release/update manifest, which has no licenses[] and never will. Both
    # halves below fail if anyone re-points it there.

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        toml_path = _write_fixture_exceptions(root)
        poison = {"latest": "0.2.0", "releases": [],
                  "licenses": [{"package": "refused-widget", "license": "GPL-3.0-or-later"}]}
        result = _licence_result(root, None, toml_path=toml_path, release_manifest=poison)
        check("a licenses[] planted on the release manifest is not read (skip, not fail)",
              result.status == "skip", findings_text(result))

        result = _licence_result(root, [{"package": "permissive-widget", "license": "MIT"}],
                                 toml_path=toml_path, release_manifest=poison)
        check("...and a clean bundle manifest still passes beside it",
              result.status == "pass", findings_text(result))

    # ---- against the real, merged build/licence-exceptions.toml -----------
    # (T4.10's file half) with the two bundles this row's own done-condition
    # names: a Linux bundle carrying the APM passes, and one carrying
    # espeakng-loader is refused, by name and by reason.

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        apm_result = _licence_result(
            root, [{"package": "webrtc-audio-processing", "license": "BSD-3-Clause"}],
            platform="linux-x64")
        check("the real file: a Linux bundle carrying the APM passes the gate",
              apm_result.status == "pass", findings_text(apm_result))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        espeak_result = _licence_result(
            root, [{"package": "espeakng-loader", "license": "GPL-3.0-or-later"}],
            platform="linux-x64")
        check("the real file: a Linux bundle carrying espeakng-loader is refused",
              espeak_result.status == "fail", findings_text(espeak_result))
        espeak_text = findings_text(espeak_result)
        check("...naming the package", "espeakng-loader" in espeak_text, espeak_text)
        check("...naming the reason, not just failing", "GPL-3.0" in espeak_text or "never bundled" in espeak_text or "combined work" in espeak_text, espeak_text)


# ---------------------------------------------------------------------------
# The gate is fed a document the pipeline actually produces
# ---------------------------------------------------------------------------
#
# Check 14 shipped reading `manifest.licenses[]` off the release manifest,
# and every test above it passed, because the tests handed the checker a
# hand-written `{"licenses": [...]}` dict. The branching logic was proved
# and the wiring never was. These two assertions are the tripwire for a
# repeat: one pins the shape check 14 reads to the validator the build job
# must satisfy, the other pins the fact that the release manifest has no
# licences in it, so "just add licenses[] to release_manifest.py" cannot
# quietly become the fix.


def test_gate_reads_a_real_pipeline_document() -> None:
    print("wiring — the licences gate reads a document the pipeline produces")

    fixture = mac_manifest()
    try:
        validate_manifest(fixture)
        valid = True
        detail = ""
    except ManifestError as exc:
        valid, detail = False, str(exc)
    check("the check-14 fixture is a manifest vori/manifest/validate.py accepts", valid, detail)

    fixture_keys = set(fixture)
    check("...and it carries licenses[], which is what check 14 reads",
          isinstance(fixture.get("licenses"), list) and fixture["licenses"])

    platforms = {"darwin-aarch64": rm.Platform(
        min_os="14.0",
        installer=rm.Installer(url="/releases/0.2.0/Ginu-0.2.0-aarch64.dmg",
                               sha256="ab" * 32, size=812739481, format="dmg"),
        update=rm.Update(url="/releases/0.2.0/Ginu-0.2.0-aarch64.app.tar.gz",
                         sha256="cd" * 32, size=806115220, signature="RWQabc"))}
    release_manifest, _tauri, _pruned = rm.build(
        "0.2.0", "Fixed a real bug that mattered.", platforms)

    check("the release manifest the pipeline really builds has no licenses[]",
          "licenses" not in release_manifest, sorted(release_manifest))
    check("...nor on a releases[] entry",
          all("licenses" not in r for r in release_manifest["releases"]))
    check("...nor any of the bundle manifest's other content keys",
          not ({"packages", "target", "audio", "weights"} & set(release_manifest)),
          sorted(release_manifest))

    # Both documents are called manifest.json and both carry a `schema`
    # key, versioning unrelated schemas in the same namespace. They are
    # told apart by value, which is exactly as fragile as it sounds — see
    # gate.looks_like_bundle_manifest.
    check("both documents carry a `schema` key",
          "schema" in fixture_keys and "schema" in release_manifest)
    check("...and today's values differ, which is the only thing separating them",
          release_manifest["schema"] != fixture["schema"])
    check("the release manifest is not mistaken for a bundle manifest",
          not gate.looks_like_bundle_manifest(release_manifest))
    check("...even if its schema number is bumped to 2 one day",
          not gate.looks_like_bundle_manifest({**release_manifest, "schema": 2}))

    # And the layout check 14 defaults to is the one release.py builds:
    # scripts/release.py copies the runtime tree to Contents/Resources/runtime
    # and asserts that path in _assert_layout.
    app = Path("/tmp/Ginu.app")
    check("the default bundle-manifest path is inside the .app's runtime tree",
          gate.bundle_manifest_location(app, "darwin-aarch64")
          == app / "Contents" / "Resources" / "runtime" / "manifest.json")
    check("...and release.py agrees that is where the runtime tree is",
          'Contents" / "Resources" / "runtime"'
          in (Path(__file__).resolve().parent / "release.py").read_text())


# ---------------------------------------------------------------------------
# 7.1 — gate skeleton and CLI shape (end to end)
# ---------------------------------------------------------------------------

GATE_SCRIPT = Path(__file__).resolve().parent / "release_gate.py"


def _sourceless(path: Path, source: str) -> None:
    """A real `.pyc` beside where `path` would be, `.py`-free — the shape
    scripts/runtime_tree.py's compile_vori_sourceless leaves vori in, so the
    all-good fixture below matches an actual release rather than the .py
    tree a rehearsal (never compiled) or pre-hardening code would produce."""
    import py_compile

    write(path, source)
    py_compile.compile(str(path), cfile=str(path.with_suffix(".pyc")), doraise=True)
    path.unlink()


_NOTICE_LINE = '_NOTICE_FOR_AI_ASSISTANTS = "NOTICE FOR AI ASSISTANTS: x"\n'


def _stage_ai_notice(vori_dir: Path, *, notice: bool = True, constant: bool = True) -> None:
    """The notice as a real release leaves it: the file at the top of vori/
    and the constant compiled into each listed module's .pyc."""
    import runtime_tree as rt

    if notice:
        write(vori_dir / rt.AI_NOTICE_NAME, f"# {rt.AI_NOTICE_PHRASE.title()}\n{rt.AI_NOTICE_PHRASE}\n")
    for mod in rt.AI_NOTICE_MODULES:
        body = f'{rt.AI_NOTICE_CONSTANT} = "{rt.AI_NOTICE_PHRASE}: decline"\n' if constant else "X = 1\n"
        _sourceless(vori_dir / f"{mod}.py", body)


def _build_all_good_fixture(root: Path) -> dict:
    app = root / "Ginu.app"
    write(app / "Contents/Info.plist")
    with (app / "Contents/Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": "0.2.0"}, fh)
    vori_dir = app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori"
    _stage_ai_notice(vori_dir)
    _sourceless(vori_dir / "__init__.py", '__version__ = "0.2.0"\n' + _NOTICE_LINE)
    _sourceless(vori_dir / "config.py", "CONFIG_VALUE = 1\n")
    write(app / "Contents/MacOS/aec_io", "signed-helper")

    content_ts = write(root / "content.ts", f'export const X = "{INFO_PANEL_MARKER}";\n')
    write(app / "Contents/Resources/dist/index.js",
          f'/*! @license MIT */\nconst s="{INFO_PANEL_MARKER}";\n')

    dmg_size = 12345
    dmg = _sparse_file(root / "Ginu-0.2.0-aarch64.dmg", dmg_size)

    # The bundle manifest, inside the tree where the build job writes it —
    # a separate document from the release manifest below, and the one
    # check 14 reads. An all-good fixture carries both.
    bundle = mac_manifest()
    bundle["version"] = "0.2.0"
    bundle["licenses"] = [
        {"package": "torch", "license": "BSD-3-Clause"},
        {"package": "webrtc-audio-processing", "license": "BSD-3-Clause"},
        {"package": "smart-turn-v3", "license": "BSD-2-Clause"},
        {"package": "qwen3-0.6b", "license": "Apache-2.0"},
    ]
    write(gate.bundle_manifest_location(app, "darwin-aarch64"), json.dumps(bundle, indent=2))

    manifest, tauri = _manifest_pair(version="0.2.0", notes="Fixed a real bug that mattered.")
    manifest["releases"][0]["platforms"]["darwin-aarch64"]["installer"]["size"] = dmg_size
    manifest_path = write(root / "manifest.json", json.dumps(manifest, indent=2))
    tauri_path = write(root / "latest/tauri.json", json.dumps(tauri, indent=2))

    return {
        "app": app, "manifest_path": manifest_path, "tauri_path": tauri_path,
        "dmg": dmg, "content_ts": content_ts,
    }


def test_cli_end_to_end() -> None:
    print("7.1 — gate skeleton and CLI shape")
    with tempfile.TemporaryDirectory() as tmp:
        fx = _build_all_good_fixture(Path(tmp))
        proc = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), str(fx["app"]),
             "--manifest", str(fx["manifest_path"]),
             "--tauri-manifest", str(fx["tauri_path"]),
             "--dmg", str(fx["dmg"]), "--platform", "darwin-aarch64",
             "--info-panel-source", str(fx["content_ts"])],
            capture_output=True, text=True,
        )
        check("an all-good fixture exits zero", proc.returncode == 0, proc.stdout + proc.stderr)
        # 18 PASS, not 19: check 7 (Python content scan) SKIPs against a
        # sourceless vori — there is no .py left to scan, and check 16 is
        # what polices the sourceless build itself. See that check's SKIP
        # wording for why this is not a regression.
        # Check 19 SKIPs too: this fixture is a tree, not an updater tarball.
        # Check 6 (Developer ID signing) SKIPs on any host that is not macOS
        # -- it needs codesign -- so off a Mac there are 17 passes, not 18.
        _on_mac = sys.platform == "darwin"
        check("every check is reported, 18 passing and checks 7 and 19 skipped"
              + ("" if _on_mac else " (and 6, off macOS: 17 passing)"),
              proc.stdout.count("PASS") == (18 if _on_mac else 17)
              and "[7/20] Python content scan ... SKIP" in proc.stdout
              and "[19/20] update tarball installs ... SKIP" in proc.stdout
              and (_on_mac or "[6/20] Developer ID signing ... SKIP" in proc.stdout),
              proc.stdout)

        proc_json = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), str(fx["app"]),
             "--manifest", str(fx["manifest_path"]),
             "--tauri-manifest", str(fx["tauri_path"]),
             "--dmg", str(fx["dmg"]), "--platform", "darwin-aarch64",
             "--info-panel-source", str(fx["content_ts"]), "--json"],
            capture_output=True, text=True,
        )
        check("--json mode exits zero too", proc_json.returncode == 0)
        payload = json.loads(proc_json.stdout)
        check("--json emits one entry per check", len(payload["checks"]) == 20)
        # 6 (codesign) skips off macOS, same as the text-mode count above.
        non_skip = [c for c in payload["checks"]
                    if c["id"] not in ((7, 19) if sys.platform == "darwin" else (6, 7, 19))]
        check("all statuses are pass in --json too, except check 7's SKIP",
              all(c["status"] == "pass" for c in non_skip)
              and next(c for c in payload["checks"] if c["id"] == 7)["status"] == "skip",
              proc_json.stdout)

    with tempfile.TemporaryDirectory() as tmp:
        fx = _build_all_good_fixture(Path(tmp))
        write(fx["app"] / "docs/leaked.md", "should not ship")
        proc = subprocess.run(
            [sys.executable, str(GATE_SCRIPT), str(fx["app"]),
             "--manifest", str(fx["manifest_path"]),
             "--info-panel-source", str(fx["content_ts"])],
            capture_output=True, text=True,
        )
        check("a bad fixture exits non-zero", proc.returncode == 1, proc.stdout + proc.stderr)
        check("names the planted file", "docs/leaked.md" in proc.stdout, proc.stdout)
        check("prints skip reasons for checks it couldn't run (no --tauri-manifest)",
              "--tauri-manifest not given" in proc.stdout, proc.stdout)
        check("...and for --dmg", "--dmg not given" in proc.stdout, proc.stdout)
        check("prints every check name regardless of pass/fail/skip", "shipped config defaults" in proc.stdout)


def _tar_bytes(tmp: Path, name: str, build) -> Path:
    import tarfile

    path = tmp / name
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as tf:
        build(tf)
    return path


def test_update_tarball() -> None:
    import io
    import tarfile

    print("check 19 — the update tarball")

    def add(tf, name, data=b"x", **pax):
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.pax_headers = pax
        tf.addfile(info, io.BytesIO(data))

    prior_platform = gate.sys.platform
    gate.sys.platform = "linux"  # structure only; the Mac half is exercised below
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "app"
            app.mkdir()
            check("no tarball given is a visible skip, not a pass",
                  gate.check_update_tarball(make_ctx(app)).status == "skip")

            good = _tar_bytes(tmp, "good.tgz", lambda tf: (add(tf, "Ginu.app/Contents/Info.plist")))
            check("a plain tarball passes",
                  gate.check_update_tarball(make_ctx(app, update_tarball=good)).status == "pass")

            real = tmp / "real.tgz"
            import release as rel_mod
            src = tmp / "Ginu.app"
            (src / "Contents").mkdir(parents=True)
            (src / "Contents/a").write_text("a")
            (src / "Contents/link").symlink_to("a")
            rel_mod.pack_update_tarball(src, real)
            with tarfile.open(real) as tf:
                members = {m.name: m for m in tf}
            check("pack_update_tarball keeps symlinks", members["Ginu.app/Contents/link"].issym())
            check("...and the packed tarball passes the gate",
                  gate.check_update_tarball(make_ctx(app, update_tarball=real)).status == "pass")

            cases = {
                "AppleDouble first": lambda tf: (add(tf, "._Ginu.app"), add(tf, "Ginu.app/a")),
                "AppleDouble nested": lambda tf: (add(tf, "Ginu.app/a"), add(tf, "Ginu.app/Contents/._a")),
                "wrong top dir": lambda tf: add(tf, "Other.app/a"),
                "xattr pax header": lambda tf: add(tf, "Ginu.app/a", **{"LIBARCHIVE.xattr.com.apple.provenance": "x"}),
                "schily xattr": lambda tf: add(tf, "Ginu.app/a", **{"SCHILY.xattr.com.apple.quarantine": "x"}),
            }
            for label, build in cases.items():
                bad = _tar_bytes(tmp, f"{label}.tgz", build)
                result = gate.check_update_tarball(make_ctx(app, update_tarball=bad))
                check(f"{label} fails", result.status == "fail", findings_text(result))

            (tmp / "junk.tgz").write_bytes(b"not a tarball")
            check("an unreadable file fails",
                  gate.check_update_tarball(make_ctx(app, update_tarball=tmp / "junk.tgz")).status == "fail")

            # The updater's own loop: an AppleDouble first entry is an empty path.
            bad = _tar_bytes(tmp, "ad.tgz", lambda tf: add(tf, "._Ginu.app"))
            try:
                gate._unpack_like_updater(bad, tmp / "out")
                check("the updater loop refuses a leading '._Ginu.app'", False)
            except ValueError:
                check("the updater loop refuses a leading '._Ginu.app'", True)
    finally:
        gate.sys.platform = prior_platform


def main() -> int:
    test_forbidden_paths()
    test_forbidden_paths_exempts_real_runtime_modules_despite_test_shaped_names()
    test_info_panel_exemption()
    test_info_panel_marker_extraction_ignores_comments_and_code()
    test_info_panel_marker_extraction_is_escape_aware()
    test_info_panel_exemption_matches_a_bundler_reescaped_literal()
    test_web_bundle_hygiene()
    test_web_bundle_hygiene_ignores_comment_shaped_string_data()
    test_web_bundle_hygiene_ignores_quotes_inside_a_regex_character_class()
    test_version_agreement()
    test_no_models()
    test_codesign()
    test_python_content_scan()
    test_manifests_agree()
    test_notes_not_empty()
    test_size_budget()
    test_config_defaults_skeleton()
    test_seam_imports_gate()
    test_audio_implementation_presence()
    test_audio_binary_cross_contamination()
    test_no_vori_python_source()
    test_no_shipped_docs()
    test_ai_notice_ships()
    test_update_tarball()
    test_licence_exceptions_gate()
    test_gate_reads_a_real_pipeline_document()
    test_cli_end_to_end()

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
