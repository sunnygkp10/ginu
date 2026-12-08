"""Prove scripts/check_seam_imports.py actually rejects a seam violation.

A checker that has never gone red is not evidence (see notes/ on this). This
test builds a synthetic tree shaped like `vori/` in a tempdir -- never the
real repo -- and asserts the checker is green on it, then red the moment a
violation is added, including the exact scenario T1.10 names: `import
mlx_whisper` inside a function body, in a file that is not under the
allow-list.

Using a synthetic tree rather than the real `vori/` is deliberate: the real
tree is mid-migration (T1.1-T1.9 haven't landed yet), so it is currently
*genuinely* red for reasons that have nothing to do with this test, and will
keep changing shape as those tasks land. A test asserting exit codes against
that moving target would be flaky by construction. What must never change is
the rule; this test pins the rule down with fixtures that don't depend on
today's file layout.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_seam_imports as seam  # noqa: E402

FAILURES: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}  {detail}")
        FAILURES.append(label)


def _write(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def build_clean_tree(root: pathlib.Path) -> None:
    """A tree with one file in every allow-listed spot, each carrying a
    forbidden import, plus one genuinely clean above-seam file. Every
    forbidden import here must be exempted -- if the checker still finds a
    violation, the allow-list itself is broken."""
    _write(root / "clean_module.py", (
        "def helper(x):\n"
        "    return x + 1\n"
    ))
    _write(root / "inference" / "backends" / "stt_mlx_whisper.py", (
        "import torch\n"
        "\n"
        "def load():\n"
        "    import mlx_whisper\n"
        "    return mlx_whisper\n"
    ))
    _write(root / "inference" / "backends" / "nested" / "extra.py", (
        "from huggingface_hub import hf_hub_download\n"
    ))
    _write(root / "platform" / "darwin" / "devices.py", (
        "import ctypes\n"
        "import ctypes.util\n"
    ))
    _write(root / "screen.py", (
        "def capture_terminal_baseline():\n"
        "    try:\n"
        "        import termios\n"
        "    except Exception:\n"
        "        pass\n"
    ))
    _write(root / "permissions.py", (
        "def tmp_roots():\n"
        "    return ('/tmp', '/private/tmp')\n"
    ))
    _write(root / "web" / "should_be_skipped.py", (
        "import torch  # would fail the check if vori/web/ were walked\n"
    ))


def build_baseline_tree(root: pathlib.Path) -> None:
    """Two files, each with one forbidden import outside the allow-list --
    the tree the baseline-comparison tests below exercise. Deliberately
    smaller than build_clean_tree's; these tests care about which (file,
    module) pairs match, not about re-covering the allow-list."""
    _write(root / "legacy_a.py", (
        "def load():\n"
        "    import torch\n"
        "    return torch\n"
    ))
    _write(root / "legacy_b.py", (
        "def hold():\n"
        "    import fcntl\n"
        "    return fcntl\n"
    ))


def run_baseline_tests() -> None:
    with tempfile.TemporaryDirectory(prefix="check-seam-imports-baseline-test-") as tmp:
        root = pathlib.Path(tmp)
        build_baseline_tree(root)
        legacy_a = root / "legacy_a.py"
        legacy_b = root / "legacy_b.py"

        full_baseline = frozenset({("legacy_a.py", "torch"), ("legacy_b.py", "fcntl")})

        # A baselined violation passes: every violation in the tree has a
        # matching row, so nothing is new and nothing is stale.
        violations = seam.scan(root, check_audio=False)
        cmp = seam.compare_with_baseline(violations, root, full_baseline)
        check(
            "a baselined violation is reported known, not new",
            cmp.new == [] and cmp.stale == [] and len(cmp.known) == 2,
            f"got known={cmp.known} new={cmp.new} stale={cmp.stale}",
        )

        # A brand-new violation in a file with NO baseline row at all fails.
        legacy_c = root / "legacy_c.py"
        _write(legacy_c, (
            "def probe():\n"
            "    import ctypes\n"
            "    return ctypes\n"
        ))
        violations = seam.scan(root, check_audio=False)
        cmp = seam.compare_with_baseline(violations, root, full_baseline)
        check(
            "a new violation in a file with no baseline row fails",
            len(cmp.new) == 1 and cmp.new[0].file == legacy_c and cmp.new[0].name == "ctypes",
            f"got new={cmp.new}",
        )
        legacy_c.unlink()

        # A brand-new violation in a file that DOES have a baseline row --
        # but for a different import -- still fails. The easy case to get
        # wrong: matching by filename alone instead of (file, module) would
        # let this one slide through as "already known".
        original_a = legacy_a.read_text()
        _write(legacy_a, original_a.replace(
            "    import torch\n",
            "    import torch\n    import fcntl\n",
        ))
        violations = seam.scan(root, check_audio=False)
        cmp = seam.compare_with_baseline(violations, root, full_baseline)
        new_names = {v.name for v in cmp.new if v.file == legacy_a}
        check(
            "a new violation in an already-baselined file, different import, still fails",
            new_names == {"fcntl"} and any(v.name == "torch" for v in cmp.known),
            f"got new={cmp.new} known={cmp.known}",
        )
        _write(legacy_a, original_a)

        # A baseline row whose violation has been fixed fails loudly and
        # names the row to delete -- this is the half that matters: without
        # it the baseline can only ever grow, never shrink.
        _write(legacy_a, (
            "def load():\n"
            "    return None\n"
        ))
        violations = seam.scan(root, check_audio=False)
        cmp = seam.compare_with_baseline(violations, root, full_baseline)
        check(
            "a stale baseline row (violation fixed) is reported and fails",
            cmp.stale == [("legacy_a.py", "torch")] and cmp.new == [],
            f"got stale={cmp.stale} new={cmp.new}",
        )
        _write(legacy_a, original_a)
        assert legacy_b.exists()  # untouched throughout; sanity only

        # An empty baseline behaves exactly like no baseline at all: every
        # real violation is new, nothing is known, nothing is stale.
        violations = seam.scan(root, check_audio=False)
        cmp = seam.compare_with_baseline(violations, root, frozenset())
        check(
            "an empty baseline treats every violation as new (unbaselined behaviour)",
            cmp.known == [] and cmp.stale == []
            and {(str(v.file.relative_to(root)), v.name) for v in cmp.new}
            == {(str(v.file.relative_to(root)), v.name) for v in violations},
            f"got known={cmp.known} new={cmp.new} stale={cmp.stale}",
        )

    # load_baseline() parses the on-disk row format: comments, blank lines,
    # and the "path:module" split.
    with tempfile.TemporaryDirectory(prefix="check-seam-imports-baseline-parse-test-") as tmp:
        baseline_file = pathlib.Path(tmp) / "baseline.txt"
        baseline_file.write_text(
            "# a comment, and a blank line follow\n"
            "\n"
            "legacy_a.py:torch\n"
            "shell/manager.py:fcntl\n"
        )
        parsed = seam.load_baseline(baseline_file)
        check(
            "load_baseline parses rows, skipping comments and blank lines",
            parsed == frozenset({("legacy_a.py", "torch"), ("shell/manager.py", "fcntl")}),
            f"got {parsed}",
        )
        check(
            "load_baseline treats a missing file as an empty baseline",
            seam.load_baseline(pathlib.Path(tmp) / "does-not-exist.txt") == frozenset(),
        )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="check-seam-imports-test-") as tmp:
        root = pathlib.Path(tmp)
        build_clean_tree(root)

        violations = seam.scan(root, check_audio=False)
        check(
            "allow-listed dirs/files with forbidden imports scan clean",
            violations == [],
            f"unexpected violations: {violations}",
        )

        # The exact scenario T1.10 names: re-adding `import mlx_whisper`
        # inside a function body, in a file that is NOT allow-listed.
        ears = root / "ears.py"
        _write(ears, (
            "def load():\n"
            "    # deliberately deferred, deliberately not moved\n"
            "    import mlx_whisper\n"
            "    return mlx_whisper\n"
        ))
        violations = seam.scan(root, check_audio=False)
        check(
            "import inside a function body in a non-allow-listed file is caught",
            len(violations) == 1
            and violations[0].file == ears
            and violations[0].name == "mlx_whisper"
            and violations[0].lineno == 3,
            f"got: {violations}",
        )
        check(
            "the violation is categorised as an inference runtime",
            violations and violations[0].category.startswith("inference runtime"),
        )
        ears.unlink()

        # Same proof, §1 question 2 (OS-specific API), in a file with no
        # exemption.
        wakelock = root / "wakelock.py"
        _write(wakelock, (
            "def hold():\n"
            "    import fcntl\n"
            "    return fcntl\n"
        ))
        violations = seam.scan(root, check_audio=False)
        check(
            "an OS-specific import outside the allow-list is caught",
            len(violations) == 1 and violations[0].name == "fcntl"
            and violations[0].category.startswith("OS-specific API"),
            f"got: {violations}",
        )
        wakelock.unlink()

        # §1 question 3 (audio): off by default -- must NOT fire even
        # against a real, unmigrated call site shape.
        mouth = root / "mouth.py"
        _write(mouth, (
            "def play():\n"
            "    import sounddevice as sd\n"
            "    return sd\n"
        ))
        violations_gated_off = seam.scan(root, check_audio=False)
        check(
            "audio rule OFF (today's default) does not flag sounddevice",
            violations_gated_off == [],
            f"got: {violations_gated_off}",
        )
        violations_gated_on = seam.scan(root, check_audio=True)
        check(
            "audio rule ON (what Phase 2 flips) catches the same import",
            len(violations_gated_on) == 1
            and violations_gated_on[0].name == "sounddevice"
            and violations_gated_on[0].category.startswith("audio API"),
            f"got: {violations_gated_on}",
        )
        mouth.unlink()

        # Sanity check the exemption is scoped to whole files (their stated
        # reason), not to the specific name mentioned in the reason --
        # screen.py already carries a real termios import above and scans
        # clean for it; confirm the file isn't merely "no forbidden names
        # were tried yet" by giving it a second, unrelated forbidden import.
        screen = root / "screen.py"
        original = screen.read_text()
        _write(screen, original + "\nimport ctypes\n")
        violations = seam.scan(root, check_audio=False)
        check(
            "screen.py's exemption covers the whole file, not just termios",
            violations == [],
            f"got: {violations}",
        )
        _write(screen, original)

    # Smoke-test against the real tree: today it is mid-migration
    # (T1.1-T1.9 haven't landed) and genuinely red -- see the handover notes
    # for exactly where. This only asserts the checker can parse and walk
    # every real file without crashing; it does not assert a violation
    # count, because that count is expected to change as those tasks land.
    #
    # `check_audio=seam.CHECK_AUDIO_NAMES`, not a literal False: T2.7 flips
    # that module flag to True once vori/platform/legacy_audio_index.py
    # gives seven of the nine sounddevice sites somewhere to move to, and
    # this smoke test must scan the real tree the same way `main()` does or
    # it is testing a checker configuration nothing runs.
    real_violations = seam.scan(seam.VORI_ROOT, check_audio=seam.CHECK_AUDIO_NAMES)
    check(
        "checker runs end-to-end over the real vori/ tree without crashing",
        isinstance(real_violations, list),
    )
    print(f"  ..    real tree today: {len(real_violations)} violation(s) "
          f"pre-T1.3/T2.x (expected non-zero until those land)")

    # The frozen baseline (scripts/seam_import_baseline.txt) must match the
    # real tree exactly right now: this is the "done when" bar from the
    # handover, folded into the suite so a later edit that quietly drifts
    # the baseline out of sync with the tree fails here instead of only
    # being caught by someone remembering to run the checker by hand.
    real_baseline = seam.load_baseline(seam.DEFAULT_BASELINE_PATH)
    real_cmp = seam.compare_with_baseline(real_violations, seam.VORI_ROOT, real_baseline)
    check(
        "the frozen baseline has zero new violations against the real tree today",
        real_cmp.new == [],
        f"unbaselined violations: {real_cmp.new}",
    )
    check(
        "the frozen baseline has zero stale rows against the real tree today",
        real_cmp.stale == [],
        f"stale rows: {real_cmp.stale}",
    )

    run_baseline_tests()

    if FAILURES:
        print(f"\n{len(FAILURES)} failed: {FAILURES}")
        return 1
    print("\nall seam-import fixture checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
