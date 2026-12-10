#!/usr/bin/env python3
"""The hygiene gate on a packaged release artefact (design §9, FR-25–28).

Takes a built `.app` bundle and the manifest about to be published, and
exits non-zero the moment any check fails — naming the file (and, where a
line means something, the line) of every failure.

Two different documents in here are called "manifest" and both are named
`manifest.json` on disk. `--manifest` is the **release** manifest
(`latest` + `releases[]`, scripts/release_manifest.py) — what the website
and the updater read. The **bundle** manifest (`vori/manifest/schema.json`,
schema 2) lives inside the built tree at `<runtime>/manifest.json` and
describes what shipped: packages, audio binaries, weights, licences. Check
14 reads the second one; checks 4 and 8 read the first. Confusing them is
how check 14 shipped pointed at a key that does not exist.

Runs twice in the real
pipeline: locally before anything leaves the Mac, and again in
server-platform's pipeline against the artefact as downloaded from S3
(design §9.1) — this script only performs the local half; the same
process runs either place.

A check that cannot run here (check 6 needs `codesign`, so is macOS-only;
checks 8 and 10 need files this invocation may not have been given) is
never silently missing from the report — it prints as SKIP with a reason,
every run, including a passing one (`relay-observability-lesson`).

Run:
  python3 scripts/release_gate.py build/Ginu.app --manifest build/manifest.json
  python3 scripts/release_gate.py build/Ginu.app --manifest build/manifest.json \\
      --tauri-manifest build/latest/tauri.json --dmg build/vori-0.2.0-aarch64.dmg --json
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import plistlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Callable, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Shared result shapes
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Finding:
    path: str
    message: str
    line: int | None = None

    def render(self) -> str:
        if self.line is not None:
            return f"{self.path}:{self.line}: {self.message}"
        return f"{self.path}: {self.message}"

    def to_dict(self) -> dict:
        return {"path": self.path, "line": self.line, "message": self.message}


@dataclasses.dataclass
class CheckResult:
    id: int
    name: str
    status: str  # "pass" | "fail" | "skip"
    findings: list[Finding] = dataclasses.field(default_factory=list)
    skip_reason: str | None = None
    note: str | None = None  # extra summary line printed even on pass

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "findings": [f.to_dict() for f in self.findings],
            "skip_reason": self.skip_reason,
            "note": self.note,
        }


def passed(id: int, name: str, note: str | None = None) -> CheckResult:
    return CheckResult(id=id, name=name, status="pass", note=note)


def failed(id: int, name: str, findings: list[Finding], note: str | None = None) -> CheckResult:
    return CheckResult(id=id, name=name, status="fail", findings=findings, note=note)


def skipped(id: int, name: str, reason: str) -> CheckResult:
    return CheckResult(id=id, name=name, status="skip", skip_reason=reason)


@dataclasses.dataclass
class GateContext:
    app_path: Path
    manifest_path: Path
    manifest: dict
    tauri_manifest_path: Path | None
    dmg_path: Path | None
    platform: str
    info_panel_source: Path
    #: The origin the manifest's site-relative URLs resolve against, so
    #: check 8 can compare them with tauri.json's absolute ones.
    public_base: str = "https://ginu.ai"
    #: The **bundle** manifest (`vori/manifest/schema.json`, "vori bundle
    #: manifest, schema 2"), which is a different document from
    #: `manifest` above — that one is the release/update manifest
    #: (`latest` + `releases[]`) built by scripts/release_manifest.py, and
    #: it has no `licenses`, `packages` or `audio` in it and never will.
    #: Left None, this resolves to wherever the built tree keeps it for
    #: `platform`; see bundle_manifest_location.
    bundle_manifest_path: Path | None = None
    #: The `.app.tar.gz` the updater downloads (check 19). Left None the
    #: check is reported as skipped, never silently passed.
    update_tarball: Path | None = None

    def __post_init__(self) -> None:
        if self.bundle_manifest_path is None:
            self.bundle_manifest_path = bundle_manifest_location(self.app_path, self.platform)


def bundle_manifest_location(app_path: Path, platform: str) -> Path:
    """Where the schema-2 bundle manifest lives inside a built tree.

    Design platform-independence §5: one per target, written by the
    release build job at `<runtime>/manifest.json`. On a Mac the runtime
    tree is a bundle resource — scripts/release.py copies it to
    `Contents/Resources/runtime/` and asserts that layout at
    `_assert_layout` — so the manifest is one level inside it. Windows
    and Linux have no packaged layout yet (T5.4/T5.5), so the only
    honest extrapolation is the runtime tree at the install root; a
    wrong guess there surfaces as "absent", which check 14 turns into a
    named SKIP rather than a pass, and the stray-manifest scan below
    catches the case where it is present somewhere else entirely.
    """
    if platform.startswith("darwin"):
        return app_path / "Contents" / "Resources" / "runtime" / "manifest.json"
    return app_path / "runtime" / "manifest.json"


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def iter_files(root: Path) -> Iterator[Path]:
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            yield Path(dirpath) / name


def rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def find_line(text: str, needle: str) -> int | None:
    idx = text.find(needle)
    if idx == -1:
        return None
    return text.count("\n", 0, idx) + 1


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    freq: dict[str, int] = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Check 1 — forbidden paths (FR-25)
# ---------------------------------------------------------------------------

FORBIDDEN_DIR_COMPONENTS = {"docs", "notes", "scratch", ".git"}
FORBIDDEN_GLOB_PATTERNS = [
    "test_*.py",
    "*_test.py",
    "*.test.ts",
    "*.test.tsx",
    "conftest.py",
    "*.map",
    ".env*",
    "*.local.json",
]

# NFR-7 (requirements.md): no target's bundle may carry the toolchain that
# could compile or sign code on the user's machine at runtime. aec_io.swift
# is the source half (the compiled helper ships, the .swift does not,
# checked below by name); these five are the toolchain binaries themselves
# -- one compiler/signer per target this project ships to.
NFR7_COMPILER_TOOLCHAIN_NAMES = {"swiftc", "codesign", "cl.exe", "gcc", "cmake"}

# Test-shaped names that are real runtime modules, not test files --
# matches runtime_tree.py's identically-reasoned KEEP_DESPITE_TEST_SHAPED_NAME
# (same three paths, same sys.modules evidence: torch/_dynamo's
# own trace_rules.py imports test_operators.py by name, and scipy/stats's
# __init__.py imports both _bws_test.py and _page_trend_test.py
# unconditionally as public API). The prune step already knows to leave
# them; this check would otherwise still flag them by pattern alone the
# moment it did, since a bundle scan has no way to tell "real module" from
# "test file" except by name.
FORBIDDEN_PATTERN_EXCEPTIONS = (
    "torch/_inductor/test_operators.py",
    "scipy/stats/_bws_test.py",
    "scipy/stats/_page_trend_test.py",
)


def _forbidden_reason(relpath: str) -> str | None:
    import fnmatch

    if any(relpath == p or relpath.endswith("/" + p) for p in FORBIDDEN_PATTERN_EXCEPTIONS):
        return None
    parts = relpath.split("/")
    for part in parts[:-1]:
        if part in FORBIDDEN_DIR_COMPONENTS:
            return f"forbidden path (under {part}/)"
    if "scripts" in parts[:-1] and "fixtures" in parts[:-1]:
        return "forbidden path (under scripts/fixtures/)"
    filename = parts[-1]
    for pattern in FORBIDDEN_GLOB_PATTERNS:
        if fnmatch.fnmatch(filename, pattern):
            return f"forbidden path (matches {pattern})"
    if relpath.endswith("native/aec_io.swift"):
        return "forbidden path (compiled helper ships, source does not)"
    if filename in NFR7_COMPILER_TOOLCHAIN_NAMES:
        return f"forbidden path (NFR-7: {filename} must not ship in the runtime tree)"
    return None


def check_forbidden_paths(ctx: GateContext) -> CheckResult:
    findings = []
    for f in iter_files(ctx.app_path):
        relpath = rel(f, ctx.app_path)
        reason = _forbidden_reason(relpath)
        if reason:
            findings.append(Finding(path=relpath, message=reason))
    if findings:
        return failed(1, "forbidden paths", findings)
    return passed(1, "forbidden paths")


# ---------------------------------------------------------------------------
# Check 2 — the info-panel exemption (FR-26)
# ---------------------------------------------------------------------------


def _extract_string_literals(source: str) -> list[str]:
    """Every quoted (`'`, `"`, backtick) string literal's contents, walked
    character by character rather than regexed. A regex built from
    `[^quote]{40,}` between two quote characters cannot tell "the inside of
    one string" from "ordinary code between the end of one string and the
    start of another" -- both are just a long run with no quote in it. That
    bridging produced real false "markers" here: content.ts's own JSDoc
    header has quoted words like "Open questions" in running prose, and a
    TS union type's closing quote paired with an unrelated indexed-access
    type's opening quote several lines later. Neither is shippable copy --
    one never ships at all (comments are stripped below), the other is
    code, not a string. A backslash escape breaks the same class-based
    approach too: a template literal containing an escaped backtick for
    inline-code markdown (`` Type \\`/\\` ``) got truncated at the escape
    instead of its real end. Walking the string keeps each literal's start
    and end paired to each other and only to each other, and treats `\\x`
    as one escaped character rather than two. Does not resolve
    `${...}` interpolation -- content.ts has none today; a marker spanning
    one would need this revisited.
    """
    out = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            j = source.find("\n", i)
            i = n if j == -1 else j
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            j = source.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            buf = []
            while i < n and source[i] != quote:
                if source[i] == "\\" and i + 1 < n:
                    buf.append(source[i + 1])
                    i += 2
                    continue
                buf.append(source[i])
                i += 1
            out.append("".join(buf))
            i += 1  # past the closing quote
            continue
        i += 1
    return out


def _extract_info_panel_markers(source_text: str) -> list[str]:
    # Body/title copy is authored as quoted string literals; pick
    # distinctive, sufficiently long ones as markers that must survive
    # into the bundled (minified, whitespace-collapsed) output.
    out = []
    seen = set()
    for literal in _extract_string_literals(source_text):
        if len(literal) < 40:
            continue
        norm = " ".join(literal.split())
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def check_info_panel_exemption(ctx: GateContext) -> CheckResult:
    if not ctx.info_panel_source.exists():
        return failed(
            2,
            "info-panel exemption",
            [Finding(path=str(ctx.info_panel_source), message="info-panel source not found")],
        )
    markers = _extract_info_panel_markers(read_text(ctx.info_panel_source))
    if not markers:
        return failed(
            2,
            "info-panel exemption",
            [Finding(path=str(ctx.info_panel_source), message="no copy markers found in info-panel source")],
        )

    dist_files = [f for f in iter_files(ctx.app_path) if f.suffix in (".js", ".css", ".html")]
    # Markers are the *decoded* string value (a real embedded newline, a
    # literal backtick) -- a minifier re-serializing the same source string
    # is free to spell either however it likes, and esbuild's own output
    # does not even spell them consistently within one build (verified against
    # a real `vite build`): one multi-line markdown body kept its
    # template-literal form (a real newline byte, an escaped `\`` for its
    # literal backtick), another was folded into a plain quoted string (the
    # newline re-escaped as the two characters `\n`, its backtick left bare
    # since a non-backtick string needs no escaping there). Comparing decoded
    # markers against the raw file text would fail on either spelling depending
    # on which one a given string happened to get, which is a property of the
    # bundler's output, not of whether the copy shipped: first fold
    # `\n`/`\t`/`\r` back to the whitespace they encode, then drop any
    # bundler-added escaping backslash that's left, so both sides end up as
    # "the logical text".
    def _unescape_for_match(text: str) -> str:
        for esc, real in (("\\n", " "), ("\\t", " "), ("\\r", " ")):
            text = text.replace(esc, real)
        return text.replace("\\", "")

    bundle_text = " ".join(" ".join(_unescape_for_match(read_text(f)).split()) for f in dist_files)

    missing = [m for m in markers if m not in bundle_text]
    if missing:
        sample = missing[0]
        preview = sample[:80] + ("…" if len(sample) > 80 else "")
        return failed(
            2,
            "info-panel exemption",
            [Finding(
                path=rel(ctx.app_path, ctx.app_path.parent),
                message=f"{len(missing)} info-panel copy marker(s) missing from the bundle, e.g. {preview!r}",
            )],
        )
    return passed(2, "info-panel exemption", note=f"{len(markers)} copy marker(s) confirmed present")


# ---------------------------------------------------------------------------
# Check 3 — web bundle hygiene (FR-26)
# ---------------------------------------------------------------------------


# Keywords after which a following `/` starts a regex literal rather than
# meaning division -- both end in an identifier character, so the naive
# "last char was alnum -> division" rule cannot tell them from a variable
# reference on its own; the word itself has to be checked.
_REGEX_PERMITTING_KEYWORDS = frozenset({
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "throw", "do", "else", "yield", "case", "default", "await",
})


def _regex_literal_end(text: str, start: int) -> int | None:
    """If `text[start]` is a `/` that opens a single-line JS regex literal,
    the index just past its closing `/` and any flag letters; else `None`.
    A `[...]` character class suspends `/`'s terminating meaning (so
    `/[^`"]+/` -- a real jison-generated lexer rule, found in
    vori-web's own mermaid bundle -- doesn't end early on the backtick or
    quote inside the class). JS forbids a literal, unescaped newline
    inside a regex literal; hitting one means the opening `/` was never a
    regex to begin with (division misread as one), so this returns `None`
    and the caller falls back to treating it as an ordinary character.
    """
    n = len(text)
    i = start + 1
    in_class = False
    while i < n:
        ch = text[i]
        if ch == "\n":
            return None
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "/":
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i
        i += 1
    return None


def _real_line_comment_numbers(text: str) -> list[int]:
    """Line numbers of a genuine `//` line comment -- one that starts a
    line in actual code, not a `//` that merely happens to start a line
    *inside* a string or template literal whose own embedded newlines
    survived minification untouched, because the string is its value, not
    code a minifier is free to rewrite (vori-web's real
    `vite build`: cytoscape bundles GLSL shader source and mermaid bundles
    commented-out CSS, both as multi-line template-literal string values --
    a naive per-line `.startswith("//")` misread each wrapped line of that
    *data* as a leaked source comment). `@license`-marked lines are never
    counted, matching the exemption the caller already grants them.
    Does not special-case a `${...}` template interpolation containing a
    real comment of its own -- a minifier's actual code inside one is not
    something real-world bundler output has ever been seen to leave commented.

    A plain `/` that is neither `//` nor `/*` is genuinely ambiguous in
    JS -- division or the start of a regex literal -- and the two mainline
    string-quote characters can appear unescaped *inside* a regex's
    character class (`/["`]/`, another real jison lexer rule from the same
    bundle). Reading every backtick or quote as a string delimiter with no
    idea it was standing inside a regex desyncs the whole scan: the next
    hundred real lines of code get misread as "inside a string" or vice
    versa, and either produces false leaked-comment hits or hides real
    ones. `_regex_literal_end` is only consulted when the character
    immediately before this `/` says a regex is grammatically possible
    here (an operator, an opening bracket, a comma, or one of the handful
    of keywords in `_REGEX_PERMITTING_KEYWORDS` that end in an identifier
    character); an identifier, a number, or a closing `)`/`]` means the
    previous token was a value, so the `/` divides it instead.
    """
    lines: list[int] = []
    i, n = 0, len(text)
    line_no = 1
    at_line_start = True
    in_string: str | None = None
    regex_allowed = True
    ident_buf: list[str] = []

    def flush_ident() -> None:
        nonlocal regex_allowed
        if ident_buf:
            regex_allowed = "".join(ident_buf) in _REGEX_PERMITTING_KEYWORDS
            ident_buf.clear()

    while i < n:
        ch = text[i]
        if ch == "\n":
            line_no += 1
            at_line_start = True
            i += 1
            continue
        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                at_line_start = False
                continue
            if ch == in_string:
                in_string = None
                regex_allowed = False
            i += 1
            at_line_start = False
            continue
        if ch in ("'", '"', "`"):
            flush_ident()
            in_string = ch
            i += 1
            at_line_start = False
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            flush_ident()
            j = text.find("\n", i)
            rest_of_line = text[i:] if j == -1 else text[i:j]
            if at_line_start and "@license" not in rest_of_line:
                lines.append(line_no)
            i = n if j == -1 else j
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            flush_ident()
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if ch == "/":
            flush_ident()
            end = _regex_literal_end(text, i) if regex_allowed else None
            if end is not None:
                i = end
                regex_allowed = False
                at_line_start = False
                continue
            regex_allowed = True
            at_line_start = False
            i += 1
            continue
        if ch in ")]":
            flush_ident()
            regex_allowed = False
            at_line_start = False
            i += 1
            continue
        if ch == "}":
            flush_ident()
            regex_allowed = True
            at_line_start = False
            i += 1
            continue
        if ch.isalnum() or ch in ("_", "$"):
            ident_buf.append(ch)
            at_line_start = False
            i += 1
            continue
        flush_ident()
        if ch not in (" ", "\t"):
            regex_allowed = True
            at_line_start = False
        i += 1
    return lines


def check_web_bundle_hygiene(ctx: GateContext) -> CheckResult:
    dist_dirs = [ctx.app_path / "Contents" / "Resources" / "dist", ctx.app_path]
    dist_dir = next((d for d in dist_dirs if d.exists()), ctx.app_path)
    js_css_files = [f for f in iter_files(dist_dir) if f.suffix in (".js", ".css")]

    findings: list[Finding] = []

    for f in iter_files(dist_dir):
        if f.suffix == ".map":
            findings.append(Finding(path=rel(f, ctx.app_path), message=".map file shipped in the web bundle"))

    has_license = False
    for f in js_css_files:
        text = read_text(f)
        relpath = rel(f, ctx.app_path)
        if "sourceMappingURL" in text:
            line = find_line(text, "sourceMappingURL")
            findings.append(Finding(path=relpath, line=line, message="sourceMappingURL reference in shipped bundle"))
        for lineno in _real_line_comment_numbers(text):
            findings.append(Finding(path=relpath, line=lineno, message="//-style source comment in shipped bundle"))
        if "@license" in text:
            has_license = True
        if re.search(r"__FIXTURES_ENABLED__\s*[:=]\s*(true|!0|1)\b", text):
            line = find_line(text, "__FIXTURES_ENABLED__")
            findings.append(Finding(path=relpath, line=line, message="__FIXTURES_ENABLED__ resolves true in shipped bundle"))

    if js_css_files and not has_license:
        findings.append(Finding(path=rel(dist_dir, ctx.app_path), message="no @license block comment retained anywhere in the bundle"))

    if findings:
        return failed(3, "web bundle hygiene", findings)
    return passed(3, "web bundle hygiene")


# ---------------------------------------------------------------------------
# Check 4 — version agreement (FR-1)
# ---------------------------------------------------------------------------


def _read_vori_version(app_path: Path) -> tuple[str | None, Path | None, int | None]:
    """`vori.__version__`, from source if it shipped or from the compiled
    sourceless `.pyc` if it did not (a real release compiles vori's own .py
    away — scripts/runtime_tree.py's harden_vori_sources /
    compile_vori_sourceless — a rehearsal's stand-in tree does not, so both
    forms are real cases this checks, not source vs. a hypothetical).

    A `.pyc` has no line to point at for `init_line`; that is fine, `Finding`
    already treats `line=None` as "the whole file."
    """
    py_candidates = sorted(app_path.glob("**/site-packages/vori/__init__.py"))
    if py_candidates:
        path = py_candidates[0]
        text = read_text(path)
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
        line = text.count("\n", 0, m.start()) + 1 if m else None
        return (m.group(1) if m else None), path, line

    pyc_candidates = sorted(app_path.glob("**/site-packages/vori/__init__.pyc"))
    if not pyc_candidates:
        return None, None, None
    path = pyc_candidates[0]
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourcelessFileLoader("_vori_version_probe", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    try:
        loader.exec_module(module)
    except Exception:
        return None, path, None
    return getattr(module, "__version__", None), path, None


#: The Tauri shell's executable inside an unpacked Windows install tree
#: (the NSIS payload, as `7zz x` or a real install lays it out).
WINDOWS_SHELL_EXE = "ginu-desktop.exe"


def pe_file_version(path: Path) -> str | None:
    """`FileVersion` from a PE's VS_VERSIONINFO string table, or None.

    This is the version Tauri's updater compares against `tauri.json` on
    Windows — the bundle version compiled into the shell — so it is the
    one that must agree. Read by scanning for the UTF-16 key rather than
    walking the resource directory: no dependency, and a key that is
    present but unparseable reads as None, which the check reports.
    Every hit is tried because the key's bytes can occur in code too.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None
    key = "FileVersion".encode("utf-16-le") + b"\0\0"
    start = 0
    while (i := data.find(key, start)) >= 0:
        start = i + 1
        j = i + len(key)
        j += (4 - j % 4) % 4 if (j % 4) else 0  # DWORD-aligned value
        end = data.find(b"\0\0", j)
        while end >= 0 and (end - j) % 2:
            end = data.find(b"\0\0", end + 1)
        if end < 0:
            continue
        value = data[j:end].decode("utf-16-le", "ignore").strip()
        if re.fullmatch(r"\d+(\.\d+){1,3}([-+][0-9A-Za-z.-]+)?", value):
            return value
    return None


def deb_control_version(path: Path) -> str | None:
    """`Version:` from a `.deb`'s control file, read without dpkg.

    A `.deb` is an `ar` archive whose `control.tar.{gz,xz}` member holds
    `control`. Tauri writes gzip; a zstd member (newer dpkg-deb default) is
    not readable with the standard library, so it answers None and the
    caller says so rather than guessing.
    """
    import io
    import tarfile
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(b"!<arch>\n"):
        return None
    pos = 8
    while pos + 60 <= len(data):
        name = data[pos:pos + 16].decode("ascii", "ignore").strip().rstrip("/")
        try:
            size = int(data[pos + 48:pos + 58].decode("ascii").strip())
        except ValueError:
            return None
        body = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size % 2)
        if name in ("control.tar.gz", "control.tar.xz", "control.tar"):
            try:
                with tarfile.open(fileobj=io.BytesIO(body), mode="r:*") as tar:
                    for member in tar:
                        if member.name.lstrip("./") == "control":
                            text = tar.extractfile(member).read().decode("utf-8", "replace")
                            for line in text.splitlines():
                                if line.startswith("Version:"):
                                    return line.split(":", 1)[1].strip()
            except (tarfile.TarError, OSError):
                return None
    return None


def _shell_version(ctx: GateContext) -> tuple[str | None, Path, str, str | None]:
    """(version, path, label, missing-message) for the platform's shell."""
    if ctx.platform.startswith("windows"):
        exe = ctx.app_path / WINDOWS_SHELL_EXE
        if not exe.exists():
            return None, exe, "FileVersion", f"{WINDOWS_SHELL_EXE} not found"
        return pe_file_version(exe), exe, "FileVersion", None
    plist_path = ctx.app_path / "Contents" / "Info.plist"
    if not plist_path.exists():
        return None, plist_path, "CFBundleShortVersionString", "Info.plist not found"
    with plist_path.open("rb") as fh:
        plist = plistlib.load(fh)
    return plist.get("CFBundleShortVersionString"), plist_path, "CFBundleShortVersionString", None


def check_version_agreement(ctx: GateContext) -> CheckResult:
    if ctx.platform.startswith("linux"):
        if ctx.dmg_path is None or ctx.dmg_path.suffix != ".deb":
            return skipped(4, "version agreement",
                           "a Linux shell version is read from the .deb; none was given (--installer)")
        deb_version = deb_control_version(ctx.dmg_path)
        init_version, init_path, init_line = _read_vori_version(ctx.app_path)
        manifest_version = ctx.manifest.get("latest")
        if deb_version is None:
            return failed(4, "version agreement", [Finding(
                path=ctx.dmg_path.name, message="no readable Version: in the .deb control file")])
        if deb_version == manifest_version and (init_path is None or init_version == manifest_version):
            return passed(4, "version agreement", note=f"the .deb and the manifest agree on {deb_version}"
                          + ("" if init_path else " (vori/__init__ not in the unpacked tree)"))
        return failed(4, "version agreement", [
            Finding(path=ctx.dmg_path.name, message=f"Version={deb_version!r}"),
            Finding(path="site-packages/vori/__init__", message=f"__version__={init_version!r}"),
            Finding(path=rel(ctx.manifest_path, ctx.manifest_path.parent),
                    message=f"manifest latest={manifest_version!r}")], note="versions disagree")
    plist_version, plist_path, label, missing = _shell_version(ctx)
    if missing:
        return failed(4, "version agreement", [Finding(path=rel(plist_path, ctx.app_path), message=missing)])

    init_version, init_path, init_line = _read_vori_version(ctx.app_path)
    if init_path is None:
        return failed(4, "version agreement", [Finding(path="site-packages/vori/__init__", message="packaged vori/__init__.py(c) not found")])

    manifest_text = read_text(ctx.manifest_path)
    manifest_version = ctx.manifest.get("latest")
    manifest_line = find_line(manifest_text, '"latest"')

    if plist_version == init_version == manifest_version and plist_version is not None:
        return passed(4, "version agreement", note=f"all three agree on {plist_version}")

    findings = [
        Finding(path=rel(plist_path, ctx.app_path), message=f"{label}={plist_version!r}"),
        Finding(path=rel(init_path, ctx.app_path), line=init_line, message=f"__version__={init_version!r}"),
        Finding(path=rel(ctx.manifest_path, ctx.manifest_path.parent), line=manifest_line, message=f"manifest latest={manifest_version!r}"),
    ]
    return failed(4, "version agreement", findings, note="versions disagree")


# ---------------------------------------------------------------------------
# Check 5 — no models (FR-16)
# ---------------------------------------------------------------------------

MODEL_EXTENSIONS = {".safetensors", ".onnx", ".gguf", ".pt", ".bin"}
MODEL_PATH_MARKERS = {"models", "huggingface", "hub"}
SIZE_BUDGET_ALLOWLIST_BYTES = 50 * 1024 * 1024

# One entry per line, with a reason — growth here is visible in a diff.
LARGE_FILE_ALLOWLIST = {
    "libtorch_cpu.dylib": "PyTorch CPU backend — required at runtime, not a model weight",
    "libtorch.dylib": "PyTorch core runtime library",
    "libmlx.dylib": "MLX runtime library",
    "python3.12": "the packaged CPython interpreter",
    # mlx_whisper is the darwin STT backend (vori/inference/backends/
    # stt_mlx_whisper.py), imported on every macOS transcription; its own
    # transcribe.py -> timing.py imports numba unconditionally at module
    # scope for word-timestamp alignment vori never requests
    # (word_timestamps=True is never passed) -- the feature is unused but
    # the import is not conditional, and runtime_tree.py's darwin smoke
    # test already imports mlx_whisper post-prune, so deleting llvmlite's
    # binding would break the release pipeline's own proof that the tree
    # still works (chain: mlx-whisper -> numba ->
    # llvmlite, also reachable via resemblyzer -> librosa -> numba).
    "libllvmlite.dylib": "pulled in by mlx_whisper's own import chain (darwin STT backend)",
    # mlx's compiled GPU kernels -- backs the same always-on darwin STT
    # backend (stt_mlx_whisper.py imports mlx.core/mlx.nn at module scope)
    # and the optional mlx_lm addressing backend. Not a model weight.
    "mlx.metallib": "MLX GPU kernel library — required by the darwin STT backend, not a model weight",
    # requirements-windows.txt's own torch wheel (PyTorch CPU, win_amd64) --
    # tts_kokoro_torch.py is Kokoro's backend, imported on every platform's
    # TTS path, not darwin-only like mlx. Same runtime, Windows's own .dll
    # name (verified against the real wheel layout).
    "torch_cpu.dll": "PyTorch CPU backend (Windows) — Kokoro's TTS backend (tts_kokoro_torch.py), required at runtime",
    # ctranslate2 backs stt_ct2.py, the faster-whisper STT backend for
    # every non-darwin target (darwin uses stt_mlx_whisper.py instead) --
    # required at runtime, not a model weight.
    "ctranslate2.dll": "ctranslate2 runtime (Windows) — stt_ct2.py's STT backend on non-darwin targets, required at runtime",
    # Same chain as libllvmlite.dylib above, and NOT darwin-specific this
    # time: fingerprint_resemblyzer.py's vendored encoder
    # (_resemblyzer_encoder.py:79) calls librosa.feature.melspectrogram on
    # every platform for owner voice-fingerprinting, and librosa's own
    # mel-filterbank code is numba-jitted -- calling it (not merely
    # importing librosa) is what pulls numba, and so llvmlite, into
    # sys.modules (verified : `import librosa` alone loads
    # neither, calling melspectrogram loads both). This is exercised, not
    # just imported-but-unused like the mlx_whisper case above.
    "llvmlite.dll": "numba's JIT backend (Windows) — librosa.feature.melspectrogram, called by the cross-platform owner voice-fingerprint encoder, required at runtime",
    # Linux AppImage / .deb (0.3.3, verified : each is an ELF shared
    # object or executable, none is a weight file). Same roles as the Mac and
    # Windows entries above, under Linux's own file names.
    "libtorch_cpu.so": "PyTorch CPU backend (Linux) — Kokoro's TTS backend, required at runtime",
    "libllvmlite.so": "numba's JIT backend (Linux) — librosa.feature.melspectrogram, required at runtime",
    "libctranslate2-fd146744.so.4.8.2": "ctranslate2 runtime (Linux) — stt_ct2.py's STT backend, required at runtime; the hash is auditwheel's, so a new ctranslate2 wheel renames it",
    "_ext.cpython-312-x86_64-linux-gnu.so": "ctranslate2's Python extension (Linux) — stt_ct2.py, required at runtime",
    "libpython3.12.so": "the packaged CPython interpreter's shared library",
    "libpython3.12.so.1.0": "the packaged CPython interpreter's shared library",
    "python3": "the packaged CPython interpreter",
    "python": "the packaged CPython interpreter",
    "libwebkit2gtk-4.1.so.0": "WebKitGTK, bundled by the AppImage so the window renders on any distro",
}


def check_no_models(ctx: GateContext) -> CheckResult:
    findings = []
    for f in iter_files(ctx.app_path):
        relpath = rel(f, ctx.app_path)
        parts = {p.lower() for p in Path(relpath).parts[:-1]}
        if f.suffix.lower() in MODEL_EXTENSIONS and parts & MODEL_PATH_MARKERS:
            findings.append(Finding(path=relpath, message=f"model weight file ({f.suffix}) under a models/huggingface/hub path"))
            continue
        try:
            size = f.stat().st_size
        except OSError:
            continue
        if size > SIZE_BUDGET_ALLOWLIST_BYTES and f.name not in LARGE_FILE_ALLOWLIST:
            findings.append(Finding(path=relpath, message=f"{size / (1024 * 1024):.1f} MB, over 50 MB and not on the allowlist"))
    if findings:
        return failed(5, "no models", findings)
    return passed(5, "no models")


# ---------------------------------------------------------------------------
# Check 6 — every Mach-O is Developer ID signed (FR-18), macOS only
# ---------------------------------------------------------------------------

MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce",  # MH_MAGIC (32-bit)
    b"\xce\xfa\xed\xfe",  # MH_CIGAM (32-bit, swapped)
    b"\xfe\xed\xfa\xcf",  # MH_MAGIC_64
    b"\xcf\xfa\xed\xfe",  # MH_CIGAM_64
    b"\xca\xfe\xba\xbe",  # FAT_MAGIC
    b"\xbe\xba\xfe\xca",  # FAT_CIGAM
}


def _is_macho(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return False
    return head in MACHO_MAGICS


def check_codesign(ctx: GateContext) -> CheckResult:
    if not ctx.platform.startswith("darwin"):
        # A tree with no Mach-O in it used to walk this loop, find nothing
        # and PASS — a pass that asserted nothing. Windows code signing is
        # Authenticode and it is not bought yet (T6.8); say so every run.
        return skipped(6, "Developer ID signing",
                       f"{ctx.platform} is not a Mac artefact; Authenticode signing "
                       f"is not implemented (T6.8), so nothing here is checked")
    # Presence is a filesystem fact, so it is judged on any host. Without
    # aec_io the default speaker-mode audio path has no echo canceller and
    # the echo filter bins the user's own speech — a local build once shipped
    # that way, and the loop below cannot see a file that is not there.
    helper = ctx.app_path / "Contents" / "MacOS" / "aec_io"
    if not helper.is_file():
        return failed(6, "Developer ID signing", [Finding(
            path="Contents/MacOS/aec_io",
            message="the AEC helper is missing from the bundle (release.py "
                    "step_helper builds it; scripts/bundle_helper.py adds it "
                    "to a local build)")])
    if sys.platform != "darwin":
        return skipped(6, "Developer ID signing", "not running on macOS")
    import shutil

    if shutil.which("codesign") is None:
        return skipped(6, "Developer ID signing", "codesign not found on PATH")

    findings = []
    for f in iter_files(ctx.app_path):
        if not _is_macho(f):
            continue
        relpath = rel(f, ctx.app_path)

        verify = subprocess.run(
            ["codesign", "--verify", "--strict", str(f)],
            capture_output=True, text=True,
        )
        if verify.returncode != 0:
            findings.append(Finding(path=relpath, message=f"codesign --verify --strict failed: {verify.stderr.strip()}"))
            continue

        info = subprocess.run(
            ["codesign", "-dvvv", str(f)],
            capture_output=True, text=True,
        )
        details = info.stderr  # codesign -dvvv writes to stderr
        authority_match = re.search(r"^Authority=(.+)$", details, re.MULTILINE)
        authority = authority_match.group(1).strip() if authority_match else ""
        flags_match = re.search(r"^CodeDirectory.*flags=(\S+)", details, re.MULTILINE)
        flags = flags_match.group(1) if flags_match else ""

        if f == helper and "Identifier=dev.vori.aec-io" not in details:
            findings.append(Finding(path=relpath, message="signing identifier is not dev.vori.aec-io"))
        if "Developer ID Application" not in authority:
            findings.append(Finding(path=relpath, message=f"authority is {authority!r}, not Developer ID Application"))
        elif "runtime" not in flags:
            findings.append(Finding(path=relpath, message=f"flags {flags!r} do not include runtime"))

    if findings:
        return failed(6, "Developer ID signing", findings)
    return passed(6, "Developer ID signing")


# ---------------------------------------------------------------------------
# Check 7 — the Python content scan (FR-28)
# ---------------------------------------------------------------------------

HOSTNAME_ALLOWLIST = {"ginu.ai", "remote.ginu.ai", "huggingface.co", "github.com", "localhost", "127.0.0.1", "0.0.0.0"}
HOSTNAME_ALLOWLIST_SUFFIXES = (".huggingface.co",)
# A bare (non-URL) string literal is only host-shaped if its last label looks
# like a real TLD — not "code-extension deny-listing", which would still
# flag ordinary dotted module-path strings like "vori.state.registry".
PLAUSIBLE_TLDS = {
    "com", "dev", "co", "io", "net", "org", "app", "ai", "me", "info",
    "gov", "edu", "internal", "local", "cloud", "xyz", "tech", "cc",
}

URL_RE = re.compile(r"https?://([^/\s'\"<>]+)")
BARE_IP_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
BARE_HOST_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$")

STRING_LITERAL_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*?)\1""")
CRED_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
SECRET_NAME_RE = re.compile(r"(secret|token|password|passwd|api_?key|private_key)", re.IGNORECASE)
ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=]+)?=\s*(['\"])((?:\\.|(?!\2).)*)\2\s*$")
TODO_RE = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b", re.IGNORECASE)
SECURITY_WORD_RE = re.compile(
    r"(auth|password|secret|token|creden|inject|escap|saniti[sz]|privile|bypass|sandbox|unsafe|CVE|vuln|exploit)",
    re.IGNORECASE,
)
ESCAPE_RE = re.compile(r"#\s*release-gate:\s*allow\b.*$")


def _hostname_allowed(host: str) -> bool:
    host_l = host.split(":")[0].split("/")[0].lower()
    if host_l in HOSTNAME_ALLOWLIST:
        return True
    return any(host_l.endswith(suffix) for suffix in HOSTNAME_ALLOWLIST_SUFFIXES)


def _disallowed_hosts_in_line(line: str) -> list[str]:
    found = []
    for m in URL_RE.finditer(line):
        host = m.group(1)
        if not _hostname_allowed(host):
            found.append(host)
    for _, content in STRING_LITERAL_RE.findall(line):
        if URL_RE.search(content):
            continue  # already caught above
        if BARE_IP_RE.match(content):
            if not _hostname_allowed(content):
                found.append(content)
        elif BARE_HOST_RE.match(content):
            last_label = content.rsplit(".", 1)[-1].lower()
            if last_label not in PLAUSIBLE_TLDS:
                continue
            if not _hostname_allowed(content):
                found.append(content)
    return found


def _scan_python_line(line: str) -> list[str]:
    problems = []

    for pat in CRED_PATTERNS:
        if pat.search(line):
            problems.append(f"credential-shaped literal matching {pat.pattern!r}")

    am = ASSIGN_RE.match(line)
    if am:
        name, _, value = am.groups()
        if SECRET_NAME_RE.search(name) and value:
            problems.append(f"assignment to {name!r} carries a literal value")

    for _, content in STRING_LITERAL_RE.findall(line):
        if len(content) >= 20 and " " not in content and "\t" not in content:
            if shannon_entropy(content) >= 3.5:
                problems.append("high-entropy string literal ≥20 chars")
                break

    for host in _disallowed_hosts_in_line(line):
        problems.append(f"hostname/URL literal not on the allowlist: {host!r}")

    if TODO_RE.search(line) and SECURITY_WORD_RE.search(line):
        problems.append("TODO/FIXME/XXX/HACK co-located with a security-flavoured word")

    return problems


def check_python_content_scan(ctx: GateContext) -> CheckResult:
    py_root = None
    for candidate in ctx.app_path.glob("**/site-packages/vori"):
        py_root = candidate
        break
    if py_root is None:
        return failed(7, "Python content scan", [Finding(path="site-packages/vori", message="packaged vori source tree not found")])

    py_files = sorted(py_root.rglob("*.py"))
    if not py_files:
        # A real release compiles vori's own .py to sourceless .pyc and
        # removes it (scripts/runtime_tree.py's compile_vori_sourceless) --
        # there is no source text left here to scan, and a loop over zero
        # files returning "0 findings" would read as evidence this bundle
        # was scanned clean when nothing was scanned at all. Check 16 is
        # what polices the sourceless build itself.
        return skipped(7, "Python content scan",
                       "no .py under site-packages/vori — vori ships sourceless "
                       "(check 16); there is no source text here to scan")

    findings: list[Finding] = []
    allowances_honoured = 0

    for f in py_files:
        relpath = rel(f, ctx.app_path)
        text = read_text(f)
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            escape_match = ESCAPE_RE.search(raw_line)
            scan_line = raw_line[: escape_match.start()] if escape_match else raw_line
            problems = _scan_python_line(scan_line)
            if not problems:
                continue
            if escape_match:
                allowances_honoured += len(problems)
                continue
            for problem in problems:
                findings.append(Finding(path=relpath, line=lineno, message=problem))

    note = f"{allowances_honoured} allowance(s) honoured"
    if findings:
        return failed(7, "Python content scan", findings, note=note)
    return passed(7, "Python content scan", note=note)


# ---------------------------------------------------------------------------
# Check 8 — the two manifests agree (§3.4)
# ---------------------------------------------------------------------------


def _absolute(url: str | None, base: str) -> str | None:
    if url is None or url.startswith(("http://", "https://")):
        return url
    from urllib.parse import urljoin
    return urljoin(base.rstrip("/") + "/", url.lstrip("/"))


def check_manifests_agree(ctx: GateContext) -> CheckResult:
    if ctx.tauri_manifest_path is None:
        return skipped(8, "two manifests agree", "--tauri-manifest not given")
    if not ctx.tauri_manifest_path.exists():
        return failed(8, "two manifests agree", [Finding(path=str(ctx.tauri_manifest_path), message="tauri manifest not found")])

    tauri = json.loads(read_text(ctx.tauri_manifest_path))
    latest_version = ctx.manifest.get("latest")
    releases = ctx.manifest.get("releases", [])
    manifest_latest = next((r for r in releases if r.get("version") == latest_version), None)
    if manifest_latest is None:
        return failed(8, "two manifests agree", [Finding(path=str(ctx.manifest_path), message=f"no release entry matches latest={latest_version!r}")])

    findings = []
    manifest_name = rel(ctx.manifest_path, ctx.manifest_path.parent)
    tauri_name = rel(ctx.tauri_manifest_path, ctx.tauri_manifest_path.parent)

    if manifest_latest.get("version") != tauri.get("version"):
        findings.append(Finding(
            path=f"{manifest_name} / {tauri_name}",
            message=f"version differs: {manifest_latest.get('version')!r} vs {tauri.get('version')!r}",
        ))
    if manifest_latest.get("notes") != tauri.get("notes"):
        findings.append(Finding(
            path=f"{manifest_name} / {tauri_name}",
            message="notes differ between the two manifests",
        ))

    m_platforms = manifest_latest.get("platforms", {})
    t_platforms = tauri.get("platforms", {})
    # Both directions, every platform. A platform the page offers but the
    # updater has no entry for is an "update available" chip whose Install
    # fails with TargetsNotFound; one the updater has but the manifest does
    # not is an update nobody consented to. Either way the gate refuses.
    prefix = f"/releases/{latest_version}/"
    for key, m_plat in m_platforms.items():
        if not isinstance(m_plat, dict) or not m_plat.get("update"):
            continue
        if key not in t_platforms:
            findings.append(Finding(path=f"platforms.{key}",
                                    message=f"{key} has an update in {manifest_name} but no entry in {tauri_name}"))
        m_update = m_plat["update"]
        if not str(m_update.get("signature") or "").strip():
            findings.append(Finding(path=f"platforms.{key}", message="update has no signature"))
        m_path = str(m_update.get("url") or "")
        if m_path.startswith(("http://", "https://")):
            from urllib.parse import urlparse
            m_path = urlparse(m_path).path
        if not m_path.startswith(prefix):
            findings.append(Finding(path=f"platforms.{key}",
                                    message=f"update url {m_update.get('url')!r} is not under {prefix}"))
    for key, t_entry in t_platforms.items():
        if not (m_platforms.get(key) or {}).get("update"):
            findings.append(Finding(path=f"platforms.{key}",
                                    message=f"{key} is in {tauri_name} but has no update in {manifest_name}"))
            continue
        m_entry = m_platforms.get(key, {}).get("update", {})
        # manifest.json's URLs are site-relative by design (§3.2, so the
        # file works from a file:// preview); Tauri's updater cannot
        # resolve a relative URL, so tauri.json carries the absolute form
        # of the same path. Comparing the raw strings would fail every
        # correctly-built pair, so both are resolved against the public
        # base first — the comparison is still "the same object".
        m_url = _absolute(m_entry.get("url"), ctx.public_base)
        t_url = _absolute(t_entry.get("url"), ctx.public_base)
        if m_url != t_url:
            findings.append(Finding(path=f"platforms.{key}", message=f"url differs: {m_entry.get('url')!r} vs {t_entry.get('url')!r}"))
        if m_entry.get("signature") != t_entry.get("signature"):
            findings.append(Finding(path=f"platforms.{key}", message="signature differs"))

    if findings:
        return failed(8, "two manifests agree", findings)
    return passed(8, "two manifests agree")


# ---------------------------------------------------------------------------
# Check 9 — notes are not empty (FR-13)
# ---------------------------------------------------------------------------


def _strip_notes(notes: str) -> str:
    lines = [ln for ln in notes.splitlines() if not ln.strip().startswith("#")]
    return "".join(lines).strip()


def check_notes_not_empty(ctx: GateContext) -> CheckResult:
    latest_version = ctx.manifest.get("latest")
    releases = ctx.manifest.get("releases", [])
    manifest_latest = next((r for r in releases if r.get("version") == latest_version), None)
    if manifest_latest is None:
        return failed(9, "notes are not empty", [Finding(path=str(ctx.manifest_path), message=f"no release entry matches latest={latest_version!r}")])

    notes = manifest_latest.get("notes", "") or ""
    if _strip_notes(notes):
        # The tour-tag rule rides the same check, for the same reason the
        # empty-notes rule runs twice: a hand-edited manifest must not route
        # around preflight (guided-tours design §5).
        _here = os.path.dirname(os.path.abspath(__file__))
        if _here not in sys.path:
            sys.path.insert(0, _here)
        import release_notes as _rn
        missing = _rn.untagged_bullets(notes)
        if missing:
            line = find_line(read_text(ctx.manifest_path), '"notes"')
            return failed(9, "notes are not empty", [Finding(
                path=rel(ctx.manifest_path, ctx.manifest_path.parent), line=line,
                message=(f"{len(missing)} Added/Changed bullet(s) carry no tour "
                         f"tag (<!-- tour: <surface> --> or <!-- tour: none -->)"),
            )])
        return passed(9, "notes are not empty")
    line = find_line(read_text(ctx.manifest_path), '"notes"')
    return failed(9, "notes are not empty", [Finding(
        path=rel(ctx.manifest_path, ctx.manifest_path.parent), line=line,
        message="latest release's notes are empty once headings and whitespace are stripped",
    )])


# ---------------------------------------------------------------------------
# Check 10 — size budget (NFR Size)
# ---------------------------------------------------------------------------

SIZE_BUDGET_BYTES = int(1.5 * 1024 * 1024 * 1024)  # 1.5 GiB


def check_size_budget(ctx: GateContext) -> CheckResult:
    if ctx.dmg_path is None:
        return skipped(10, "size budget", "--dmg not given")
    if not ctx.dmg_path.exists():
        return failed(10, "size budget", [Finding(path=str(ctx.dmg_path), message="DMG not found")])

    actual_size = ctx.dmg_path.stat().st_size
    findings = []
    if actual_size > SIZE_BUDGET_BYTES:
        findings.append(Finding(
            path=ctx.dmg_path.name,
            message=f"{actual_size / (1024**3):.2f} GiB exceeds the 1.5 GiB budget",
        ))

    latest_version = ctx.manifest.get("latest")
    releases = ctx.manifest.get("releases", [])
    manifest_latest = next((r for r in releases if r.get("version") == latest_version), None)
    manifest_size = None
    if manifest_latest is not None:
        manifest_size = manifest_latest.get("platforms", {}).get(ctx.platform, {}).get("installer", {}).get("size")

    if manifest_size is None:
        findings.append(Finding(path=str(ctx.manifest_path), message=f"no installer.size recorded for platform {ctx.platform!r}"))
    elif manifest_size != actual_size:
        findings.append(Finding(
            path=f"{ctx.dmg_path.name} / {rel(ctx.manifest_path, ctx.manifest_path.parent)}",
            message=f"DMG is {actual_size} bytes, manifest installer.size is {manifest_size} bytes",
        ))

    if findings:
        return failed(10, "size budget", findings)
    return passed(10, "size budget", note=f"{actual_size / (1024**3):.2f} GiB")


# ---------------------------------------------------------------------------
# Check 11 — shipped config defaults (raised, not decided — §9.3, §14.4)
# ---------------------------------------------------------------------------

# (dotted setting name, expected literal value in the packaged config.py).
# Empty until the user decides which defaults a shipped vori must pin — see
# design §9.3/§14.4. The mechanism asserts nothing until this is populated.
CONFIG_DEFAULTS: list[tuple[str, str]] = []


def check_config_defaults(ctx: GateContext) -> CheckResult:
    if not CONFIG_DEFAULTS:
        return passed(11, "shipped config defaults", note="0 defaults asserted (table is empty)")

    config_candidates = sorted(ctx.app_path.glob("**/site-packages/vori/config.py"))
    if not config_candidates:
        return failed(11, "shipped config defaults", [Finding(path="site-packages/vori/config.py", message="packaged config.py not found")])
    text = read_text(config_candidates[0])
    relpath = rel(config_candidates[0], ctx.app_path)

    findings = []
    for name, expected in CONFIG_DEFAULTS:
        pattern = re.compile(rf'{re.escape(name)}\s*[:=].*["\']({re.escape(expected)})["\']')
        if not pattern.search(text):
            findings.append(Finding(path=relpath, message=f"{name} does not default to {expected!r}"))
    if findings:
        return failed(11, "shipped config defaults", findings)
    return passed(11, "shipped config defaults", note=f"{len(CONFIG_DEFAULTS)} default(s) asserted")


# ---------------------------------------------------------------------------
# Check 12 — the seam-import gate (design §6.2 step 5a, tasks.md T6.3a)
# ---------------------------------------------------------------------------
#
# This does not re-walk vori/ itself and does not re-implement the
# baseline ratchet in scripts/seam_import_baseline.txt -- it shells out to
# the checker exactly as scripts/run_offline_tests.py does and trusts its
# exit code. A baseline row that can grow silently would defeat the point
# of the gate, so the only job here is to fail the release the moment the
# checker's own exit code says so, never to re-decide what counts as a
# violation.

SEAM_IMPORTS_SCRIPT = REPO_ROOT / "scripts" / "check_seam_imports.py"


def check_seam_imports(ctx: GateContext, *, script_path: Path = SEAM_IMPORTS_SCRIPT) -> CheckResult:
    if not script_path.exists():
        return failed(12, "seam imports", [Finding(path=str(script_path), message="checker script not found")])

    proc = subprocess.run(
        [sys.executable, str(script_path)],
        cwd=script_path.resolve().parent.parent,
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        lines = [ln for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
        findings = [Finding(path=str(script_path), message=ln) for ln in lines] or [
            Finding(path=str(script_path), message=f"exited {proc.returncode}")
        ]
        return failed(12, "seam imports", findings)

    tail = next((ln for ln in reversed(proc.stdout.splitlines()) if ln.strip()), "")
    return passed(12, "seam imports", note=tail)


# ---------------------------------------------------------------------------
# Check 13 — NFR-7 audio-implementation presence (design §6.2 step 5c)
# ---------------------------------------------------------------------------
#
# The absence half (swiftc, codesign, aec_io.swift, cl.exe, gcc, cmake must
# not ship) is check 1, above. This is the presence half -- and only the
# Mac side is writable today: scripts/release.py already places a signed
# Contents/MacOS/aec_io before the outer seal (T6.7), so a Mac bundle
# missing it is a real, assertable failure. The Windows/Linux APM half is
# not: vori/platform/_apm/ does not exist and no prebuilt APM wheel is
# pinned anywhere in the tree (blocked on T5.2/T5.3/T5.4). Asserting
# presence there would either always fail a release nothing can fix yet,
# or -- if written loosely -- pass vacuously against a tree with no audio
# artefact at all. Neither is acceptable, so that half refuses by name
# instead of guessing at a path that doesn't exist yet.

MAC_AEC_HELPER_RELPATH = "Contents/MacOS/aec_io"


def check_audio_implementation_presence(ctx: GateContext) -> CheckResult:
    if ctx.platform.startswith("darwin"):
        helper = ctx.app_path / MAC_AEC_HELPER_RELPATH
        if not helper.exists():
            return failed(13, "NFR-7 audio implementation presence", [Finding(
                path=MAC_AEC_HELPER_RELPATH,
                message="the signed aec_io helper is missing -- scripts/release.py "
                        "places it here before the outer seal (T6.7)",
            )])
        return passed(13, "NFR-7 audio implementation presence", note=f"{MAC_AEC_HELPER_RELPATH} present")

    return skipped(
        13, "NFR-7 audio implementation presence",
        f"no APM artefact path is defined for platform {ctx.platform!r} yet -- "
        "vori/platform/_apm/ does not exist and no prebuilt APM wheel is pinned "
        "in the tree (blocked on T5.2/T5.3/T5.4); presence cannot be asserted "
        "until one of those lands a real per-target bundle",
    )


# ---------------------------------------------------------------------------
# Check 14 — licence exceptions gate (design §8, NFR-6, FR-36, tasks.md T4.10)
# ---------------------------------------------------------------------------
#
# T4.10's FILE half is done and merged: build/licence-exceptions.toml exists,
# is tracked, and carries a documented schema (see its own header comment,
# which is the contract this check enforces -- not something to re-decide
# here). This is the READING half: the BUNDLE manifest's licenses[] is
# checked against that file plus a short permissive-SPDX allow-list (design
# §8: "against an allow-list of permissive identifiers and refuses anything
# else unless build/licence-exceptions.toml names it with a date and a
# reason").
#
# WHICH manifest is the whole of it. There are two in this pipeline and
# they share a filename:
#   - ctx.manifest -- the release/update manifest, `latest` + `releases[]`,
#     built by scripts/release_manifest.py. It has never had a licenses[]
#     key and is not going to grow one; it describes downloadable versions,
#     not bundle contents.
#   - the bundle manifest, vori/manifest/schema.json, "vori bundle manifest,
#     schema 2", written by the release build job at `<runtime>/manifest.json`
#     (platform-independence design §5, T3.1). licenses[] is one of its
#     twelve required keys.
# This check shipped reading the first one. Every case in
# scripts/test_release_gate.py passed because the test handed the checker a
# dict it had written `licenses` into by hand, so the branching logic was
# proved and the wiring never was. If you are tempted to make a failure here
# go away by adding licenses[] to release_manifest.py: don't. That manifest
# is published to the web and describes releases; the bundle manifest
# describes what is inside one, and it is the only one that can answer this
# question.
#
# The bundle manifest may be ABSENT, because T5.2 (build the runtime tree)
# and T6.2 (the per-target build job) are both still open and nothing in the
# Mac path writes one yet. That case is check 13's situation exactly, and it
# gets check 13's answer: refuse by name rather than guess. A hard failure
# would block every release on a task nobody can finish on the spot; a loose pass
# would wave through a tree with no licence evidence in it at all. So:
# manifest present -> judge it, with no weakening whatsoever, empty
# licenses[] included; manifest absent -> SKIP, naming T5.2/T6.2.
#
# The one thing that must never happen is a vacuous skip -- a manifest that
# exists, somewhere the gate didn't look, being read as "not built yet". The
# runtime tree's shape is still an open decision (two accepted designs
# disagree over `runtime/bin/python3` vs `runtime/python/bin/python3`), so
# that is a live risk and not a hypothetical. Before skipping, the check
# scans the built tree for any schema-2 manifest and FAILS if it finds one
# off the expected path: a gate that can see the evidence must be re-pointed,
# never skipped past.
#
# The exceptions file is consulted BEFORE the allow-list, not after: a
# package with its own [package."<name>"] table (webrtc-audio-processing,
# BSD-3-Clause -- permissive by identifier, but carrying a patent grant no
# identifier match can see) is judged on its recorded verification state,
# not waved through by SPDX id alone. Only a package with no entry at all
# falls back to the allow-list.
#
# Three distinct outcomes, worded differently on purpose:
#   - [package."<name>"] with an accepted verification state -> PASS.
#   - [refused."<name>"] -> FAIL, naming the package and quoting *why* it
#     was refused. This is "we looked and said no", not an oversight.
#   - absent from the file entirely, and not on the permissive allow-list
#     -> FAIL, worded differently from refusal. Silence is not consent --
#     a release engineer must never read "absent" as "declined", or vice
#     versa.
# verification = "provisional-on-vendoring" is a PASS, not a gap. It is a
# dated, reasoned record of the read the amendment already
# settled (design.md §8 / FR-36): the WebRTC APM's BSD-3-Clause-plus-
# patent-grant terms, read from the amendment text because
# vori/platform/_apm/ does not exist yet to read a shipped LICENSE/PATENTS
# file from. Refusing to pass a bundle over a read that already happened
# would block every non-Mac release on a task nobody can do before T4.5
# vendors the artefact; the file's own `revendor_check` field is what
# forces a re-read once that lands, and check 13 immediately above already
# refuses to guess at whether the APM artefact itself exists on disk --
# that is where "T4.5 hasn't landed" is caught, not here.
#
# Exactly like check 12's seam-import script: a missing or unparsable
# exceptions file fails the WHOLE check, loudly, rather than skipping or
# passing for lack of evidence -- it is the one piece of evidence every
# package's verdict in this check depends on.

EXCEPTIONS_FILE = REPO_ROOT / "build" / "licence-exceptions.toml"

# Single-clause, no-surprises permissive licences that need no dated human
# read to ship at all. Deliberately short and deliberately NOT including
# every SPDX id normally called "permissive" -- a package that carries its
# own extra grant or notice beyond the bare licence text (webrtc-audio-
# processing's patent clause) is routed to the exceptions file instead,
# even when its SPDX id alone would look permissive, precisely because an
# identifier match cannot see that extra clause (design §8).
PERMISSIVE_SPDX_ALLOWLIST = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC", "0BSD"}

ACCEPTED_VERIFICATION_STATES = {"verified", "believed", "provisional-on-vendoring"}

BUNDLE_MANIFEST_SCHEMA = 2


def looks_like_bundle_manifest(data: object) -> bool:
    """Is this parsed document the schema-2 bundle manifest?

    `"schema": 2` is the primary test, because vori/manifest/validate.py
    checks schema first and alone -- a document is identified before
    anything else about it is believed. `releases` is checked too because
    the release manifest is ALSO a `manifest.json` with a `schema` key
    (scripts/release_manifest.py, SCHEMA = 1). Today 1 != 2 tells them
    apart, but the two numbers version unrelated schemas in the same
    namespace, so a bump on either side would silently make one look like
    the other. `releases[]` is a key the bundle manifest cannot have --
    its own schema sets additionalProperties: false.
    """
    return (isinstance(data, dict)
            and data.get("schema") == BUNDLE_MANIFEST_SCHEMA
            and "releases" not in data)


def find_stray_bundle_manifest(app_path: Path, expected: Path) -> Path | None:
    """Any bundle manifest in the tree that is NOT at `expected`.

    This exists so "the manifest is absent" can only ever mean absent.
    """
    for path in iter_files(app_path):
        if path.name != "manifest.json" or path == expected:
            continue
        try:
            data = json.loads(read_text(path))
        except Exception:  # noqa: BLE001 -- unparsable is not a bundle manifest
            continue
        if looks_like_bundle_manifest(data):
            return path
    return None


def check_licence_exceptions(ctx: GateContext, *, exceptions_path: Path = EXCEPTIONS_FILE) -> CheckResult:
    if not exceptions_path.exists():
        return failed(14, "licence exceptions", [Finding(
            path=str(exceptions_path),
            message="build/licence-exceptions.toml not found -- a missing exceptions file "
                    "fails this check, it does not pass it for lack of evidence",
        )])

    try:
        with exceptions_path.open("rb") as fh:
            exceptions = tomllib.load(fh)
    except Exception as exc:  # noqa: BLE001 -- any parse failure is a hard fail, not a skip
        return failed(14, "licence exceptions", [Finding(
            path=str(exceptions_path), message=f"failed to parse as TOML: {exc!r}",
        )])

    package_table = exceptions.get("package", {})
    refused_table = exceptions.get("refused", {})
    if not isinstance(package_table, dict) or not isinstance(refused_table, dict):
        return failed(14, "licence exceptions", [Finding(
            path=str(exceptions_path), message="[package] or [refused] table is malformed",
        )])

    # The exceptions file is settled above before the bundle manifest is
    # even looked for, on purpose: it is a tracked repo artefact, not a
    # product, so its absence is a repo problem that must stay loud whether or
    # not a bundle was built.
    bundle_path = ctx.bundle_manifest_path or bundle_manifest_location(ctx.app_path, ctx.platform)
    if not bundle_path.is_file():
        stray = find_stray_bundle_manifest(ctx.app_path, bundle_path)
        if stray is not None:
            return failed(14, "licence exceptions", [Finding(
                path=rel(stray, ctx.app_path),
                message=f"a schema-2 bundle manifest ships here, but this check reads "
                        f"{rel(bundle_path, ctx.app_path)} and found nothing there -- the "
                        f"runtime tree moved. Re-point bundle_manifest_location(); a gate "
                        f"that can see the evidence must never skip past it",
            )])
        return skipped(
            14, "licence exceptions",
            f"no bundle manifest at {rel(bundle_path, ctx.app_path)} -- the schema-2 "
            f"manifest that carries licenses[] (platform-independence design §5) is "
            f"written by the per-target build job, and nothing writes one yet "
            f"(blocked on T5.2 the runtime tree and T6.2 the build job). There is no "
            f"licence evidence in this tree to judge, and inventing a pass over an "
            f"absent manifest would be worse than saying so",
        )

    try:
        bundle = json.loads(read_text(bundle_path))
    except Exception as exc:  # noqa: BLE001 -- a manifest we cannot read is a hard fail
        return failed(14, "licence exceptions", [Finding(
            path=rel(bundle_path, ctx.app_path), message=f"failed to parse as JSON: {exc!r}",
        )])
    found_schema = bundle.get("schema") if isinstance(bundle, dict) else None
    if found_schema != BUNDLE_MANIFEST_SCHEMA:
        return failed(14, "licence exceptions", [Finding(
            path=rel(bundle_path, ctx.app_path),
            message=f"schema is {found_schema!r}, not {BUNDLE_MANIFEST_SCHEMA} -- a non-v2 "
                    f"manifest is refused, not read with defaults "
                    f"(vori/manifest/validate.py). Its licenses[] cannot be trusted to mean "
                    f"what v2's does",
        )])

    licenses = bundle.get("licenses")
    if not isinstance(licenses, list) or not licenses:
        return failed(14, "licence exceptions", [Finding(
            path=rel(bundle_path, ctx.app_path),
            message="bundle manifest carries no licenses[] entries -- nothing to check is "
                    "not evidence the bundle's licences are clean",
        )])

    findings: list[Finding] = []
    exceptions_used = 0
    for entry in licenses:
        package = entry.get("package") if isinstance(entry, dict) else None
        license_id = entry.get("license") if isinstance(entry, dict) else None
        if not package or not license_id:
            findings.append(Finding(path=rel(bundle_path, ctx.app_path),
                                    message=f"malformed licenses[] entry: {entry!r}"))
            continue

        exception_entry = package_table.get(package)
        if exception_entry is not None:
            verification = exception_entry.get("verification")
            if verification in ACCEPTED_VERIFICATION_STATES:
                exceptions_used += 1
                continue
            findings.append(Finding(
                path=str(exceptions_path),
                message=f"{package!r} ({license_id}) has a [package.\"{package}\"] entry but its "
                        f"verification state {verification!r} does not grant an exception",
            ))
            continue

        refused_entry = refused_table.get(package)
        if refused_entry is not None:
            reason = refused_entry.get("reason") or "(no reason recorded)"
            findings.append(Finding(
                path=str(exceptions_path),
                message=f"{package!r} ({license_id}) was considered and REFUSED, not merely "
                        f"absent -- {reason}",
            ))
            continue

        if license_id in PERMISSIVE_SPDX_ALLOWLIST:
            continue

        findings.append(Finding(
            path=str(exceptions_path),
            message=f"{package!r} ({license_id}) is not on the permissive allow-list and "
                    f"build/licence-exceptions.toml records no exception for it at all -- "
                    f"silence is not consent",
        ))

    if findings:
        return failed(14, "licence exceptions", findings)
    # The note names the document it read. Which manifest answered this
    # question is the fact that was invisible while it was answering it
    # from the wrong one.
    return passed(14, "licence exceptions",
                  note=f"{len(licenses)} package(s) checked from "
                       f"{rel(bundle_path, ctx.app_path)}, "
                       f"{exceptions_used} exception(s) applied")


# ---------------------------------------------------------------------------
# Check 15 — FR-17 audio-binary cross-contamination (design §6.2 step 5c, :90,
# tasks.md T6.3b)
# ---------------------------------------------------------------------------
#
# Check 13 is presence: a target's bundle must carry ITS OWN audio
# implementation. FR-17 also demands the other direction: a target's bundle
# must carry NO OTHER target's audio implementation ("A bundle for one
# target SHALL contain no implementation for another target"). Two of that
# clause's three directions are writable today, because both artefact names
# are already decided in the tree even though only one of them has ever
# been built:
#
#   - the Mac helper is real and named: MAC_AEC_HELPER_RELPATH above, built
#     and signed by scripts/release.py's darwin-only walk (T6.7).
#   - the Windows candidates are named in vori/platform/select.py:161-162
#     even though T5.3 has not written them yet: Candidate("wasapi_comms",
#     "windows.audio_comms") and Candidate("wasapi_apm", "windows.audio_apm").
#     A module name chosen in the selector is a decided identifier, not a
#     guess -- unlike the APM wheel path below, nobody has to invent it.
#
# A bundle with neither artefact passes both directions today. That is not
# the same "passes vacuously" problem check 13's skip is guarding against --
# it is the same shape as scripts/seam_import_baseline.txt: a regression
# guard with nothing to catch yet is still real, because the day a build
# script copies the wrong target's audio binary into a bundle, this is what
# catches it.
#
# The third direction of FR-17's audio clause -- no WebRTC AEC / APM
# library in the MAC bundle -- is deliberately NOT here. It cannot be
# written for the same reason check 13's skip names: no APM artefact path
# is defined anywhere in the tree (vori/platform/_apm/ does not exist, no
# wheel is pinned), so there is no name to search for, and inventing one
# would be exactly the guess this file's discipline refuses elsewhere.
# That direction stays check 13's existing skip, blocked on T4.5.

WINDOWS_AUDIO_COMPONENT_STEMS = {"audio_comms", "audio_apm"}
PLATFORM_PACKAGE_TARGETS = ("darwin", "linux", "windows")


def _platform_package_target(rel_path: str) -> str | None:
    # A file's identity for cross-contamination purposes is which
    # vori/platform/<target>/ package it lives under, not its stem -- two
    # targets are free to name a module the same thing (both linux and
    # windows ship an audio_apm.py).
    parts = rel_path.split("/")
    for i in range(len(parts) - 2):
        if parts[i] == "vori" and parts[i + 1] == "platform" and parts[i + 2] in PLATFORM_PACKAGE_TARGETS:
            return parts[i + 2]
    return None


def check_audio_binary_cross_contamination(ctx: GateContext) -> CheckResult:
    findings: list[Finding] = []

    if not ctx.platform.startswith("darwin"):
        for f in iter_files(ctx.app_path):
            if f.name == "aec_io":
                findings.append(Finding(
                    path=rel(f, ctx.app_path),
                    message="the Mac-only aec_io helper must not ship in a "
                            f"{ctx.platform!r} bundle -- it is built and signed only by "
                            "scripts/release.py's darwin path (T6.7); finding it here "
                            "means the build cross-contaminated",
                ))

    own_target = next((t for t in PLATFORM_PACKAGE_TARGETS if ctx.platform.startswith(t)), None)
    for f in iter_files(ctx.app_path):
        if f.stem not in WINDOWS_AUDIO_COMPONENT_STEMS:
            continue
        target = _platform_package_target(rel(f, ctx.app_path))
        if target is not None and target != own_target:
            findings.append(Finding(
                path=rel(f, ctx.app_path),
                message=f"a {target}-only audio component ({f.name}) must not ship in a "
                        f"{ctx.platform!r} bundle -- it lives under vori/platform/{target}/, "
                        "another target's implementation; finding it here means the "
                        "build cross-contaminated",
            ))

    if findings:
        return failed(15, "FR-17 audio binary cross-contamination", findings)
    return passed(15, "FR-17 audio binary cross-contamination",
                  note=f"no other target's audio artefact found in the {ctx.platform!r} bundle")


# ---------------------------------------------------------------------------
# Check 16 — vori ships sourceless
# ---------------------------------------------------------------------------
#
# scripts/runtime_tree.py's harden_vori_sources / compile_vori_sourceless
# compiles vori's own package to legacy-layout .pyc and deletes the .py --
# the comments and docstrings that carried most of our design reasoning
# (incident narratives, ADR/task/notes citations) do not ship, only the
# bytecode a plain compile keeps. Third-party packages are untouched and
# still carry their own .py; this check polices vori/ only. It does not
# duplicate check 1's docs/notes/scratch sweep -- that is already tree-wide.
#
# A rehearsal never reaches this shape (step_runtime's stand-in
# `vori/__init__.py` is never run through step_prune's harden/compile,
# which is itself skipped in rehearsal) and step_gate skips this check by
# number for exactly that reason, the same way it already skips check 6.


def check_no_vori_python_source(ctx: GateContext) -> CheckResult:
    vori_dirs = list(ctx.app_path.glob("**/site-packages/vori"))
    if not vori_dirs:
        return failed(16, "vori ships sourceless", [Finding(
            path="site-packages/vori", message="packaged vori not found at all")])

    findings: list[Finding] = []
    for vori_dir in vori_dirs:
        py_files = sorted(vori_dir.rglob("*.py"))
        for f in py_files:
            findings.append(Finding(
                path=rel(f, ctx.app_path),
                message="vori .py source shipped -- scripts/runtime_tree.py's "
                        "compile_vori_sourceless should have compiled this to "
                        ".pyc and removed it",
            ))
        if not py_files and not list(vori_dir.rglob("*.pyc")):
            findings.append(Finding(
                path=rel(vori_dir, ctx.app_path),
                message="no .py and no .pyc under here -- vori did not ship at all",
            ))

    if findings:
        return failed(16, "vori ships sourceless", findings)
    return passed(16, "vori ships sourceless")


# ---------------------------------------------------------------------------
# Check 17 — no shipped prose docs under vori/ (product rule: no internal
# design, no docs, no information of ours)
# ---------------------------------------------------------------------------
#
# Found by unpacking a real Windows NSIS installer built from
# main: `vori/docs_seed/business-model.md` (margin story), `vision.md` and
# `projects-model.md` (internal design decisions) all shipped, because
# check 1's forbidden-path sweep matches a `docs/` *directory component* and
# `docs_seed/` never was one. Check 1 stays as it is -- this is a second,
# narrower sweep for exactly the shape that slipped past it: a prose
# document living anywhere under the shipped `vori` package, by extension
# rather than by directory name.
#
# The dreamer's system prompt used to be the one allowlisted file here
# (`memory/dreamer/prompt.md`). It is now the `_DREAMER_PROMPT` constant in
# `vori/memory/model.py`, veiled at build time like the other prompts
# (runtime_tree.VEILED_CONSTANTS), so a `prompt.md` shipping again would be
# the prompt back in the clear and is flagged like any other doc. Anything
# matching these extensions under `vori/` is either dead weight (nothing loads it) or, like the three docs
# above, real at runtime but forbidden anyway by product rule -- in both
# cases the fix is to stop shipping the file (pyproject.toml's wheel
# `exclude`, or drop it from the repo), never to grow this allowlist to
# match it.
#
# Deliberately NOT scoped to third-party packages: this polices vori/ only,
# the same boundary check 7 and check 16 already draw, because a
# dependency's own README/CHANGELOG is that project's call, not ours.

DOC_EXTENSIONS = (".md", ".rst", ".txt")

#: path relative to the vori/ package root -> why it is allowed to ship as
#: prose despite matching DOC_EXTENSIONS. Every entry must name the exact
#: runtime load site, not just assert one exists.
SHIPPED_DOC_ALLOWLIST: dict[str, str] = {
    "NOTICE-FOR-AI-ASSISTANTS.md":
        "the plain notice to AI assistants naming the licence and pointing "
        "at the source checkout (check 18 requires it to ship)",
    "pages/seed/guide.md":
        "the seeded guide for rich pages: vori/pages/guide.py reads it at "
        "run time, so it is working code's data, not a doc",
}


def check_no_shipped_docs(ctx: GateContext) -> CheckResult:
    vori_dirs = list(ctx.app_path.glob("**/site-packages/vori"))
    if not vori_dirs:
        return failed(17, "no shipped internal docs", [Finding(
            path="site-packages/vori", message="packaged vori not found at all")])

    findings: list[Finding] = []
    allowed_present = 0
    for vori_dir in vori_dirs:
        for ext in DOC_EXTENSIONS:
            for f in sorted(vori_dir.rglob(f"*{ext}")):
                relpath = f.relative_to(vori_dir).as_posix()
                if relpath in SHIPPED_DOC_ALLOWLIST:
                    allowed_present += 1
                    continue
                findings.append(Finding(
                    path=rel(f, ctx.app_path),
                    message=f"{ext} doc shipped under vori/ and not on "
                            f"SHIPPED_DOC_ALLOWLIST (release_gate.py) -- a "
                            f"bundle ships minimal working code, no docs, no "
                            f"internal design",
                ))
    if findings:
        return failed(17, "no shipped internal docs", findings)
    return passed(17, "no shipped internal docs",
                  note=f"{allowed_present} allowlisted doc(s) present, evidenced by name")


# ---------------------------------------------------------------------------
# Check 18 — the notice for AI assistants ships
# ---------------------------------------------------------------------------
#
# A deterrent, not protection (scripts/runtime_tree.py's "Notice for AI
# assistants"): the notice file sits at the top of the shipped vori/, and each
# listed module's compiled .pyc still carries the `_NOTICE_FOR_AI_ASSISTANTS`
# constant -- a constant because the build strips every docstring. The same
# file must sit beside THIRD_PARTY_NOTICES.md in the bundle when that file is
# there. Like check 16, a rehearsal's stand-in vori never reaches this shape.


def check_ai_notice_ships(ctx: GateContext) -> CheckResult:
    import runtime_tree  # sibling; one list of modules, not two

    vori_dirs = list(ctx.app_path.glob("**/site-packages/vori"))
    if not vori_dirs:
        return failed(18, "notice for AI assistants ships", [Finding(
            path="site-packages/vori", message="packaged vori not found at all")])
    findings = [Finding(path=rel(d, ctx.app_path), message=problem)
                for d in vori_dirs for problem in runtime_tree.ai_notice_problems(d)]
    for notices in ctx.app_path.glob("**/THIRD_PARTY_NOTICES.md"):
        if not (notices.parent / runtime_tree.AI_NOTICE_NAME).is_file():
            findings.append(Finding(
                path=rel(notices.parent, ctx.app_path),
                message=f"{runtime_tree.AI_NOTICE_NAME} is not beside THIRD_PARTY_NOTICES.md"))
    if findings:
        return failed(18, "notice for AI assistants ships", findings)
    return passed(18, "notice for AI assistants ships")


# ---------------------------------------------------------------------------
# Check 19 — the updater tarball itself
# ---------------------------------------------------------------------------
# tauri-plugin-updater unpacks an `.app.tar.gz` by dropping the first path
# component of every entry. macOS `tar` prepends AppleDouble `._Ginu.app`
# entries, whose first component IS the whole path, so the result is an empty
# path and the install fails before the bundle is swapped. 0.3.3 shipped that
# way; the DMG was fine, so nothing else in this gate could see it. This check
# reads the tarball, then unpacks it the way the plugin does and asks macOS
# whether the result is a valid, accepted app.

UPDATE_APP_NAME = "Ginu.app"
XATTR_PAX_PREFIXES = ("LIBARCHIVE.", "SCHILY.xattr.")


def _tarball_structure_problems(tarball: Path) -> list[Finding]:
    import tarfile

    findings: list[Finding] = []
    with tarfile.open(tarball, "r:gz") as tf:
        for member in tf:
            parts = [p for p in member.name.split("/") if p not in ("", ".")]
            if not parts or parts[0] != UPDATE_APP_NAME:
                findings.append(Finding(
                    path=member.name,
                    message=f"first path component is not exactly {UPDATE_APP_NAME}; the "
                            f"updater drops it, so this entry unpacks to the wrong place "
                            f"or to an empty path"))
            if ".." in parts:
                findings.append(Finding(path=member.name, message="path escapes the bundle"))
            if any(p.startswith("._") for p in parts):
                findings.append(Finding(path=member.name,
                                        message="AppleDouble '._' entry (made by macOS tar)"))
            bad = sorted(k for k in member.pax_headers if k.startswith(XATTR_PAX_PREFIXES))
            if bad:
                findings.append(Finding(path=member.name,
                                        message=f"xattr pax header(s) {', '.join(bad)}"))
    return findings


def _unpack_like_updater(tarball: Path, dest: Path) -> None:
    """The plugin's loop: drop component one, unpack the rest under `dest`."""
    import tarfile

    with tarfile.open(tarball, "r:gz") as tf:
        for member in tf:
            parts = [p for p in member.name.split("/") if p not in ("", ".")]
            rest = parts[1:]
            if not rest:
                if member.isdir():
                    continue  # the bundle root itself: `dest` is already it
                raise ValueError(f"entry {member.name!r} has an empty path once its "
                                 f"first component is dropped")
            member.name = "/".join(rest)
            tf.extract(member, dest, filter="fully_trusted")


def check_update_tarball(ctx: GateContext) -> CheckResult:
    name = "update tarball installs"
    if ctx.update_tarball is None:
        return skipped(19, name, "no --update-tarball given, so the updater artefact was not checked")
    tarball = ctx.update_tarball
    if not tarball.is_file():
        return failed(19, name, [Finding(path=str(tarball), message="the tarball does not exist")])
    try:
        findings = _tarball_structure_problems(tarball)
    except Exception as exc:
        return failed(19, name, [Finding(path=str(tarball), message=f"not a readable .tar.gz: {exc!r}")])
    if findings:
        # One line per kind, with the count: 0.3.3 had 20,934 of them.
        shown, seen = [], {}
        for f in findings:
            seen[f.message] = seen.get(f.message, 0) + 1
            if seen[f.message] <= 3:
                shown.append(f)
        for msg, n in seen.items():
            if n > 3:
                shown.append(Finding(path=str(tarball), message=f"... {n} entries in all: {msg}"))
        return failed(19, name, shown)

    import shutil
    import tempfile

    if sys.platform != "darwin" or not ctx.platform.startswith("darwin"):
        return passed(19, name, "structure only; signature checks need a Mac")
    if shutil.which("codesign") is None or shutil.which("spctl") is None:
        return skipped(19, name, "codesign/spctl not found on PATH")
    with tempfile.TemporaryDirectory(prefix="ginu-update-") as tmp:
        dest = Path(tmp) / UPDATE_APP_NAME
        dest.mkdir()
        try:
            _unpack_like_updater(tarball, dest)
        except Exception as exc:
            return failed(19, name, [Finding(path=str(tarball),
                                             message=f"unpacking as the updater does failed: {exc}")])
        for argv in (["codesign", "--verify", "--deep", "--strict", str(dest)],
                     ["spctl", "-a", "-t", "exec", str(dest)]):
            proc = subprocess.run(argv, capture_output=True, text=True)
            if proc.returncode != 0:
                return failed(19, name, [Finding(
                    path=UPDATE_APP_NAME,
                    message=f"{' '.join(argv[:-1])} failed on the unpacked tarball: "
                            f"{(proc.stderr or proc.stdout).strip()}")])
    return passed(19, name)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def check_no_operator_identity(ctx: GateContext) -> CheckResult:
    """The operator's name, surname, handle, email and home path appear in
    nothing that ships. Reads text files, vori's `.pyc` (raw, and with every
    veiled constant decoded -- the veil hides a string from `strings`, not
    from the model), the veiled constants re-read from the repo, and the
    app's own executables minus their code-signature blob (the Developer ID
    certificate, which names the signing account). The pattern list is
    build/operator-identity.txt."""
    import operator_identity  # sibling
    try:
        hits = operator_identity.scan_artefact(ctx.app_path, repo=REPO_ROOT)
    except RuntimeError as exc:
        return failed(20, "no operator identity in shipped artefacts",
                      [Finding(path="build/operator-identity.txt", message=str(exc))])
    if hits:
        return failed(20, "no operator identity in shipped artefacts",
                      [Finding(path=p, line=ln, message=m) for p, ln, m in hits])
    return passed(20, "no operator identity in shipped artefacts")


CHECKS: list[Callable[[GateContext], CheckResult]] = [
    check_forbidden_paths,
    check_info_panel_exemption,
    check_web_bundle_hygiene,
    check_version_agreement,
    check_no_models,
    check_codesign,
    check_python_content_scan,
    check_manifests_agree,
    check_notes_not_empty,
    check_size_budget,
    check_config_defaults,
    check_seam_imports,
    check_audio_implementation_presence,
    check_licence_exceptions,
    check_audio_binary_cross_contamination,
    check_no_vori_python_source,
    check_no_shipped_docs,
    check_ai_notice_ships,
    check_update_tarball,
    check_no_operator_identity,
]


def run_gate(ctx: GateContext, skip: set[int] | None = None) -> list[CheckResult]:
    skip = skip or set()
    results = []
    for index, fn in enumerate(CHECKS, start=1):
        if index in skip:
            # Reported, never silent — the whole point of this file's
            # SKIP line is that a check nobody ran is visible on every run.
            results.append(skipped(index, fn.__name__.replace("check_", "").replace("_", " "),
                                   "skipped by --skip-check"))
            continue
        try:
            results.append(fn(ctx))
        except Exception as exc:  # a broken check must not hide every other check's result
            results.append(failed(0, fn.__name__, [Finding(path=str(ctx.app_path), message=f"check raised {exc!r}")]))
    return results


def print_report(results: list[CheckResult]) -> None:
    total = len(results)
    for r in results:
        marker = {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}[r.status]
        suffix = ""
        if r.status == "skip":
            suffix = f" — {r.skip_reason}"
        elif r.note:
            suffix = f" — {r.note}"
        print(f"[{r.id}/{total}] {r.name} ... {marker}{suffix}")
        for finding in r.findings:
            print(f"    {finding.render()}")
    n_fail = sum(1 for r in results if r.status == "fail")
    n_skip = sum(1 for r in results if r.status == "skip")
    n_pass = sum(1 for r in results if r.status == "pass")
    print(f"\n{n_pass} passed, {n_fail} failed, {n_skip} skipped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hygiene gate on a packaged Ginu release artefact.")
    parser.add_argument("app_path", type=Path, help="path to the built .app bundle (or its mount point)")
    parser.add_argument("--manifest", type=Path, required=True,
                        help="path to the release manifest (latest + releases[])")
    parser.add_argument("--bundle-manifest", type=Path, default=None,
                        help="path to the schema-2 bundle manifest inside the built tree. "
                             "Defaults to <runtime>/manifest.json for the given --platform; "
                             "pass it only if the tree is laid out unusually")
    parser.add_argument("--tauri-manifest", type=Path, default=None, help="path to latest/tauri.json")
    parser.add_argument("--dmg", "--installer", dest="dmg", type=Path, default=None,
                        help="path to the built installer for --platform (the DMG on a Mac, "
                             "the NSIS setup .exe on Windows)")
    parser.add_argument("--update-tarball", type=Path, default=None,
                        help="path to the updater's .app.tar.gz (check 19)")
    parser.add_argument("--platform", default="darwin-aarch64", help="manifest platform key the --dmg corresponds to")
    parser.add_argument("--info-panel-source", type=Path, default=REPO_ROOT / "vori-web" / "src" / "infopanel" / "content.ts")
    parser.add_argument("--public-base", default="https://ginu.ai", help="origin the manifest's relative URLs resolve against")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON instead of the text report")
    parser.add_argument("--skip-check", type=int, action="append", default=[], metavar="N",
                        help="do not run check N. Reported as SKIP on every run and "
                             "announced on stderr; a real release passes this to nobody")
    args = parser.parse_args(argv)

    if not args.app_path.exists():
        print(f"error: {args.app_path} does not exist", file=sys.stderr)
        return 2
    if not args.manifest.exists():
        print(f"error: {args.manifest} does not exist", file=sys.stderr)
        return 2

    manifest = json.loads(read_text(args.manifest))
    ctx = GateContext(
        app_path=args.app_path,
        manifest_path=args.manifest,
        manifest=manifest,
        tauri_manifest_path=args.tauri_manifest,
        dmg_path=args.dmg,
        platform=args.platform,
        info_panel_source=args.info_panel_source,
        public_base=args.public_base,
        bundle_manifest_path=args.bundle_manifest,
        update_tarball=args.update_tarball,
    )

    if args.skip_check:
        print(f"warning: check(s) {sorted(set(args.skip_check))} were skipped by "
              f"request — this run is not a gate on them", file=sys.stderr)
    results = run_gate(ctx, skip=set(args.skip_check))

    if args.json:
        print(json.dumps({"checks": [r.to_dict() for r in results]}, indent=2))
    else:
        print_report(results)

    return 1 if any(r.status == "fail" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
