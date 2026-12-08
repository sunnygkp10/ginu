"""Enforce the platform/inference seam (design.md §1) by AST, not by trust.

Three questions decide where a line of code lives (design.md §1):

  1. Does it import an inference runtime?  -> vori/inference/backends/
  2. Does it call an OS-specific API?      -> vori/platform/<os>/
  3. Does it name an audio API or device?  -> vori/platform/<os>/audio.py

Everything else under vori/ (not vori/web/, which has no Python anyway) may
not import any of these names, including from inside a function body --
that is exactly where today's deferred imports sit, and a check that only
looked at module-level `import` statements would miss every one of them.

The rule is checked by name, not by today's file layout: nothing here
hardcodes "ears.py" or "mouth.py". As T1.x moves each backend under
vori/inference/backends/ and T2.x moves each service under
vori/platform/<os>/, this check gets quieter on its own; it does not need
editing to keep up.

    python scripts/check_seam_imports.py

Question 3's audio names are registered but gated off (CHECK_AUDIO_NAMES
below) until Phase 2 gives the nine sounddevice call sites somewhere to
move to -- see the comment on that flag.

The real tree had 21 pre-existing violations when this baseline was
frozen; T2.2 moved the six Mac services below the seam and cleared seven
of them, and what is left is T1.3's -- the inference backends.
scripts/seam_import_baseline.txt freezes those as (file,
module) rows so this checker can rejoin the offline gate now: a violation
in the baseline is reported KNOWN and does not fail the run; a violation
NOT in the baseline fails and names the file and the import; and a
baseline row with no matching violation left ALSO fails, loudly, telling
whoever landed the fix to delete that row -- the baseline shrinks as T1.3
lands, it does not silently rot into a permanent allow-list.
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VORI_ROOT = REPO_ROOT / "vori"

# --- §1 question 1: inference runtimes -------------------------------------
INFERENCE_RUNTIME_NAMES = frozenset({
    "mlx", "mlx_whisper", "mlx_lm", "torch", "onnxruntime", "ctranslate2",
    "faster_whisper", "kokoro", "misaki", "silero_vad", "resemblyzer",
    "sentence_transformers", "huggingface_hub",
})

# --- §1 question 2: OS-specific APIs ----------------------------------------
# design.md §1 also names four binaries (caffeinate, launchctl,
# systemd-inhibit, tmux) -- those are invoked via subprocess, never
# imported, so an import-AST check has nothing to see there by
# construction. Only the importable names are listed here.
# `keyring` is not in design.md §1's list of examples, but
# vori/platform/services.py's own docstring names it in the same breath as
# `fcntl` and `winreg` -- "never by importing fcntl, winreg, keyring,
# caffeinate or CoreAudio above the seam" -- and the Secrets row of §1.2
# says keyring moves into the three per-OS files. It is a portable-looking
# library over three different operating-system credential stores, which
# is exactly the shape of thing a name-based check cannot infer and a
# human has to add. Added by T2.2, the commit that moved the last
# above-seam `import keyring` (vori/storage/secrets.py) below it; the
# checker is the thing that keeps it there.
PLATFORM_API_NAMES = frozenset({
    "ctypes", "fcntl", "termios", "pty", "msvcrt", "winreg", "plistlib",
    "keyring",
})

# --- §1 question 3: audio APIs and devices ----------------------------------
# design.md §1 also names WASAPI, winmm, ALSA, PipeWire, PulseAudio, "any
# WebRTC APM binding" and CoreAudio-over-ctypes. None of those has a fixed
# top-level Python import name in this codebase yet -- CoreAudio is reached
# through `ctypes` (already forbidden unconditionally, see above), and the
# rest arrive with whichever binding Phase 2 picks for
# vori/platform/<os>/audio.py. This set covers today's real entry points and
# is the one to extend when those bindings land.
AUDIO_API_NAMES = frozenset({
    "sounddevice", "pyaudio", "portaudio",
})

# T2.7 flips this to True: seven of the nine sounddevice call sites (config.py
# x3, ears.py x2, mouth.py, session.py) no longer import sounddevice above the
# seam -- see vori/platform/legacy_audio_index.py. The remaining two
# (coupling.py x2) are T2.8's -- device_key()/measure() rework the coupling
# cache key onto DeviceChanges ids (FR-35) rather than relocate the import --
# and carry a named baseline row below until that lands.
CHECK_AUDIO_NAMES = True

# The allow-list is exactly this, per T1.10: the two backend/platform
# directories, plus two named exemptions with the reason design.md §1
# gives for each -- written down so the exemption is visible, not a silent
# gap in the walk.
ALLOWED_FILES: dict[pathlib.Path, str] = {
    pathlib.Path("screen.py"): (
        "termios is imported only inside try/except (capture_terminal_baseline "
        "and sanitize_terminal) to read/restore the tty's own baseline "
        "settings -- already guarded, not a platform service (design.md §1)."
    ),
    pathlib.Path("permissions.py"): (
        "the /private/... entries are a literal path list, harmless on "
        "non-Mac, not an import of anything -- named in the allow-list "
        "anyway so the exemption is written down rather than silently "
        "permitted (design.md §1)."
    ),
}

# vori/web/ is JS, not Python -- excluded per T1.10's wording anyway, but
# spelled out so a stray .py dropped there is still deliberately skipped
# rather than accidentally.
EXCLUDED_DIRS = frozenset({"web"})


@dataclasses.dataclass(frozen=True)
class Violation:
    file: pathlib.Path
    lineno: int
    name: str
    category: str
    allowed_under: str


def _forbidden_names(*, check_audio: bool) -> dict[str, tuple[str, str]]:
    names: dict[str, tuple[str, str]] = {}
    for n in INFERENCE_RUNTIME_NAMES:
        names[n] = ("inference runtime, §1 q1", "vori/inference/backends/")
    for n in PLATFORM_API_NAMES:
        names[n] = ("OS-specific API, §1 q2", "vori/platform/<os>/")
    if check_audio:
        for n in AUDIO_API_NAMES:
            names[n] = ("audio API, §1 q3", "vori/platform/<os>/audio.py")
    return names


def _is_allowed(rel: pathlib.PurePath) -> bool:
    parts = rel.parts
    if parts[:2] == ("inference", "backends"):
        return True
    if parts[:1] == ("platform",):
        return True
    return pathlib.Path(*parts) in ALLOWED_FILES


def _iter_py_files(root: pathlib.Path):
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] in EXCLUDED_DIRS:
            continue
        yield path, rel


def scan(root: pathlib.Path, *, check_audio: bool = CHECK_AUDIO_NAMES) -> list[Violation]:
    """Return every forbidden import found under `root`, allow-list applied.

    `root` stands in for `vori/`: callers pass a real or synthetic tree with
    the same shape (an `inference/backends/` and a `platform/` subtree, a
    `screen.py` and a `permissions.py`, optionally a `web/` to prove it is
    skipped).
    """
    forbidden = _forbidden_names(check_audio=check_audio)
    violations: list[Violation] = []
    for path, rel in _iter_py_files(root):
        if _is_allowed(rel):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            raise SyntaxError(f"check_seam_imports: cannot parse {path}: {exc}") from exc
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in forbidden:
                        category, allowed_under = forbidden[top]
                        violations.append(Violation(path, node.lineno, top, category, allowed_under))
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    if top in forbidden:
                        category, allowed_under = forbidden[top]
                        violations.append(Violation(path, node.lineno, top, category, allowed_under))
    return violations


DEFAULT_BASELINE_PATH = REPO_ROOT / "scripts" / "seam_import_baseline.txt"


def load_baseline(path: pathlib.Path) -> frozenset[tuple[str, str]]:
    """Parse a baseline file into (path-relative-to-root, module) pairs.

    Blank lines and '#' comments are ignored. A missing file is treated as
    an empty baseline, which is deliberate: it makes "no baseline" and "an
    empty baseline" the same case, so the un-baselined checker is just the
    empty-baseline checker rather than a separate code path to keep in sync.
    """
    if not path.exists():
        return frozenset()
    rows: set[tuple[str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        rel, _, name = line.rpartition(":")
        rows.add((rel, name))
    return frozenset(rows)


@dataclasses.dataclass(frozen=True)
class BaselineComparison:
    known: list[Violation]
    new: list[Violation]
    stale: list[tuple[str, str]]


def compare_with_baseline(
    violations: list[Violation],
    root: pathlib.Path,
    baseline: frozenset[tuple[str, str]],
) -> BaselineComparison:
    """Split `violations` into baselined (known) vs. not (new), and find
    baseline rows with no matching violation left (stale).

    Matching is by (file relative to `root`, imported module name), never
    by line number -- see the module docstring and seam_import_baseline.txt
    for why. Two violations in the same file for the same module (e.g. the
    same forbidden import repeated at different lines) share one baseline
    row; that is intentional, the row means "this file imports this module
    somewhere", not "this file has exactly one such import".
    """
    matched: set[tuple[str, str]] = set()
    known: list[Violation] = []
    new: list[Violation] = []
    for v in violations:
        key = (str(v.file.relative_to(root)), v.name)
        if key in baseline:
            known.append(v)
            matched.add(key)
        else:
            new.append(v)
    stale = sorted(baseline - matched)
    return BaselineComparison(known=known, new=new, stale=stale)


def main() -> int:
    violations = scan(VORI_ROOT, check_audio=CHECK_AUDIO_NAMES)
    checked = sum(1 for _ in _iter_py_files(VORI_ROOT))
    baseline = load_baseline(DEFAULT_BASELINE_PATH)
    cmp = compare_with_baseline(violations, VORI_ROOT, baseline)
    audio_state = "on" if CHECK_AUDIO_NAMES else "off (Phase 2 turns it on)"

    if not cmp.known and not cmp.stale:
        # No baseline in play (missing/empty file, or nothing matched) --
        # this is exactly the pre-baseline behaviour.
        if not cmp.new:
            print(f"check_seam_imports: {checked} files clean under vori/ "
                  f"(audio rule {audio_state})")
            return 0
        for v in sorted(cmp.new, key=lambda v: (str(v.file), v.lineno)):
            print(f"{v.file}:{v.lineno}: forbidden import '{v.name}' ({v.category}) "
                  f"-- belongs under {v.allowed_under}", file=sys.stderr)
        print(f"\ncheck_seam_imports: {len(cmp.new)} seam violation(s) across "
              f"{checked} files scanned -- see design.md §1", file=sys.stderr)
        return 1

    for v in sorted(cmp.known, key=lambda v: (str(v.file), v.lineno)):
        print(f"KNOWN {v.file}:{v.lineno}: forbidden import '{v.name}' ({v.category}) "
              f"-- baselined, see scripts/seam_import_baseline.txt")

    for v in sorted(cmp.new, key=lambda v: (str(v.file), v.lineno)):
        print(f"{v.file}:{v.lineno}: forbidden import '{v.name}' ({v.category}) "
              f"-- belongs under {v.allowed_under}, not in scripts/seam_import_baseline.txt",
              file=sys.stderr)

    for rel, name in cmp.stale:
        print(f"scripts/seam_import_baseline.txt: stale row '{rel}:{name}' -- no matching "
              f"violation found in the tree anymore, delete this row from the baseline",
              file=sys.stderr)

    if not cmp.new and not cmp.stale:
        print(f"\ncheck_seam_imports: {checked} files scanned, {len(cmp.known)} known "
              f"baselined violation(s), 0 new -- audio rule {audio_state}")
        return 0

    print(f"\ncheck_seam_imports: {len(cmp.new)} new seam violation(s), {len(cmp.stale)} "
          f"stale baseline row(s), {len(cmp.known)} known -- see design.md §1", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
