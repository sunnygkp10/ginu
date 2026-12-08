#!/usr/bin/env python3
"""The windows-arm64 lock must keep its shape (B5).

Two layers: the committed requirements-windows-arm64.txt (what the build
installs), and a fresh export from uv.lock (so the exporter itself is what
fails when a marker or exclusion regresses, not just a stale file).

Run:  python3 scripts/test_export_target_lockfiles.py
"""
from __future__ import annotations

import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import export_target_lockfiles as etl  # noqa: E402

COMMITTED = etl.ROOT / "requirements-windows-arm64.txt"
FORBIDDEN = ("ctranslate2", "faster-whisper", "librosa", "numba", "llvmlite", "soxr")
HOSTED = ("blis", "cryptography")


def names(lines: list[str]) -> set[str]:
    return {re.split(r"[ =@]", ln, 1)[0].lower().replace("_", "-") for ln in lines}


def requirement_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.startswith(("#", "--"))]


def fresh() -> list[str]:
    lines, _ = etl.build_target_file(
        etl.export_pylock(), "windows-arm64", etl.TARGETS["windows-arm64"], etl.bundle_refused()
    )
    return lines


def check(lines: list[str]) -> list[str]:
    """Every way an arm64 lock is wrong. Empty means it is right."""
    bad = [f"{n} must not be in the arm64 lock" for n in sorted(names(lines) & set(FORBIDDEN))]
    torch = [ln for ln in lines if ln.startswith("torch ")]
    if len(torch) != 1 or "win_arm64.whl" not in torch[0]:
        bad.append(f"torch must be the win_arm64 wheel, got {torch}")
    for ln in lines:
        if "--hash=sha256:" not in ln:
            bad.append(f"no hash (would install unverified): {ln[:60]}")
    for n in HOSTED:
        mine = [ln for ln in lines if ln.lower().startswith(n + "==")]
        if len(mine) != 1:
            bad.append(f"hosted package {n} must be one pinned `{n}==` line (found {mine}): "
                       "an sdist URL would compile at install")
    return bad


def test_committed_lock_is_right():
    assert COMMITTED.exists()
    bad = check(requirement_lines(COMMITTED.read_text()))
    assert not bad, bad


def test_fresh_export_is_right_and_matches_committed():
    fresh_lines = fresh()
    bad = check(fresh_lines)
    assert not bad, bad
    assert requirement_lines(COMMITTED.read_text()) == fresh_lines, (
        "requirements-windows-arm64.txt is stale: python3 scripts/export_target_lockfiles.py")


def test_committed_file_carries_find_links():
    assert "--find-links build/wheels/win_arm64" in COMMITTED.read_text().splitlines()


def test_other_targets_unchanged_by_the_substitutions():
    for t in ("windows", "linux"):
        text = (etl.ROOT / f"requirements-{t}.txt").read_text()
        assert "ctranslate2" in text and "faster-whisper" in text


def test_macos_takes_universal2_wheels():
    # sounddevice's only macOS wheel is universal2, and it is the one that
    # carries PortAudio. Losing it shipped a Mac app with no PortAudio
    # (every device change killed voice for the session).
    req = etl.TARGETS["macos"]["wheel_required"]
    assert etl._matches(
        "sounddevice-0.5.5-py3-none-macosx_10_6_x86_64.macosx_10_6_universal2.whl", req)
    assert etl._matches("regex-2026.7.19-cp312-cp312-macosx_11_0_arm64.whl", req)
    assert not etl._matches("regex-2026.7.19-cp312-cp312-macosx_10_13_x86_64.whl", req)
    assert not etl._matches("x-1.0-cp312-cp312-manylinux_2_17_aarch64.whl", req)
    line = next(ln for ln in requirement_lines(
        (etl.ROOT / "requirements-macos.txt").read_text()) if ln.startswith("sounddevice=="))
    assert "05eb9fd6c54c38d67741441c19164c0dae8ce80453af2d8c4ad2e7823d15b722" in line, line


def test_hosted_line_uses_manifest_hash_or_refuses():
    wheel = "blis-1.3.3-cp312-cp312-win_arm64.whl"
    good = "ab" * 32
    line, note = etl.hosted_requirement("blis", "1.3.3", {wheel: {"sha256": good}})
    assert line == f"blis==1.3.3 --hash=sha256:{good}" and note is None
    # unadopted, or adopted at a different version: unmatchable hash, never a bare pin
    for manifest in ({}, {"blis-1.3.2-cp312-cp312-win_arm64.whl": {"sha256": good}}):
        line, note = etl.hosted_requirement("blis", "1.3.3", manifest)
        assert etl.UNADOPTED_HASH in line and good not in line and note


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                failed += 1
                print(f"FAIL  {name}: {exc}")
    sys.exit(1 if failed else 0)
