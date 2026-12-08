#!/usr/bin/env python3
"""L09/L10 — the Linux packaging inputs: an arm64 target and a .deb beside the AppImage.

Hermetic: reads the committed lock, requirements and Tauri config, and runs
the runtime builder's rehearsal. No Linux, no build, no network. What only a
real build can prove (that `dpkg -i` installs and the app starts) is L13.

Run:  python3 scripts/test_linux_deb_package.py
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import export_target_lockfiles as etl  # noqa: E402
import runtime_tree as rt  # noqa: E402

ROOT = etl.ROOT
SRC_TAURI = ROOT / "vori-desktop" / "src-tauri"
X64 = rt.TARGETS["linux"]
ARM = rt.TARGETS["linux-arm64"]


def req_lines(name: str) -> list[str]:
    text = (ROOT / name).read_text()
    return [ln for ln in text.splitlines() if ln.strip() and not ln.startswith(("#", "--"))]


def test_arm64_pin_is_the_aarch64_interpreter():
    pin = rt.load_pin(ARM)
    assert pin.triple == "aarch64-unknown-linux-gnu"
    assert "aarch64-unknown-linux-gnu-install_only.tar.gz" in pin.url
    assert re.fullmatch(r"[0-9a-f]{64}", pin.sha256)
    assert pin.sha256 != rt.load_pin(X64).sha256


def test_arm64_lock_is_hash_pinned_aarch64_wheels():
    lines = req_lines("requirements-linux-arm64.txt")
    assert lines
    for ln in lines:
        assert "--hash=sha256:" in ln, f"unhashed: {ln[:60]}"
    torch = [ln for ln in lines if ln.startswith("torch ")]
    assert len(torch) == 1 and "manylinux_2_28_aarch64" in torch[0], torch
    assert not any("x86_64" in ln for ln in lines)


def test_arm64_lock_keeps_the_x64_package_set_and_the_licence_refusals():
    names = lambda f: {re.split(r"[ =@]", ln, 1)[0] for ln in req_lines(f)}  # noqa: E731
    assert names("requirements-linux-arm64.txt") == names("requirements-linux.txt")
    for refused in etl.bundle_refused():
        assert refused not in names("requirements-linux-arm64.txt")
        assert refused not in names("requirements-linux.txt")


def test_arm64_lock_is_the_committed_export():
    lines, _ = etl.build_target_file(
        etl.export_pylock(), "linux-arm64", etl.TARGETS["linux-arm64"], etl.bundle_refused())
    assert req_lines("requirements-linux-arm64.txt") == lines, (
        "stale: python3 scripts/export_target_lockfiles.py")


def test_arm64_target_ships_the_linux_package_and_prunes_the_others():
    assert ARM.package == "linux" and ARM.name == "linux-arm64"
    assert rt.other_platform_dirs(ARM) == rt.other_platform_dirs(X64)
    assert rt.other_platform_dirs(ARM) == ("vori/platform/darwin", "vori/platform/windows")
    assert ARM.host[0] == "linux" and "aarch64" in ARM.host[1]
    assert not set(ARM.host[1]) & set(X64.host[1])


def test_arm64_rehearsal_builds_without_touching_the_network():
    said: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        report = rt.build(ARM, pathlib.Path(td), rehearsal=True,
                          run=lambda *a, **k: None, say=said.append)
        overlay = json.loads((pathlib.Path(td) / "tauri.runtime.json").read_text())
    assert report["target"] == "linux-arm64"
    assert report["triple"] == "aarch64-unknown-linux-gnu"
    assert "deb" in overlay["bundle"]["linux"]


def test_elf_base_set_knows_the_aarch64_loader():
    assert "ld-linux-aarch64.so" in rt.UBUNTU_2204_BASE_LIBS
    assert rt._lib_stem("ld-linux-aarch64.so.1") in rt.UBUNTU_2204_BASE_LIBS


def test_overlay_carries_the_runtime_in_both_bundle_kinds():
    runtime_dir = pathlib.Path("/build/out/runtime")
    for target in (X64, ARM):
        overlay = rt.tauri_resources_overlay(target, runtime_dir, SRC_TAURI)
        linux = overlay["bundle"]["linux"]
        app = linux["appimage"]["files"]
        deb = linux["deb"]["files"]
        assert list(app) == [rt.LINUX_RUNTIME_APPDIR_PATH], app
        assert list(deb) == ["/" + rt.LINUX_RUNTIME_APPDIR_PATH], deb
        assert list(deb.values()) == list(app.values())
        assert "resources" not in overlay["bundle"]
    assert rt.LINUX_RUNTIME_APPDIR_PATH == "usr/share/vori/runtime"


def test_linux_config_builds_deb_and_appimage_and_declares_dependencies():
    conf = json.loads((SRC_TAURI / "tauri.linux.conf.json").read_text())
    assert conf["bundle"]["targets"] == ["deb", "appimage"]
    deb = conf["bundle"]["linux"]["deb"]
    deps = " ".join(deb["depends"])
    for lib in ("libwebkit2gtk-4.1-0", "libgtk-3-0", "libayatana-appindicator3-1", "libasound2"):
        assert lib in deps, lib
    # 24.04 renamed libasound2; one line must satisfy both.
    assert any("libasound2t64" in d and "libasound2" in d and "|" in d for d in deb["depends"])
    assert set(deb["recommends"]) == {"pulseaudio-utils", "git", "tmux"}


def test_deep_link_scheme_is_the_one_the_desktop_entry_must_register():
    conf = json.loads((SRC_TAURI / "tauri.conf.json").read_text())
    assert conf["plugins"]["deep-link"]["desktop"]["schemes"] == ["ginu"]


def test_shell_falls_back_to_the_deb_path_when_appdir_is_unset():
    src = (SRC_TAURI / "src" / "lib.rs").read_text()
    assert '"/usr/share/vori"' in src and "runtime/bin/python3" in src
    assert "/usr/share/vori/runtime" in "/" + rt.LINUX_RUNTIME_APPDIR_PATH


def test_buildspec_builds_both_bundles_and_refuses_a_deb_without_the_runtime():
    spec = (ROOT / "scripts" / "buildspec_linux_runtime.yml").read_text()
    assert "--bundles deb,appimage" in spec
    for needle in ("dpkg-deb --info", "usr/share/vori/runtime/bin/python3",
                   "libportaudio.so.2", "x-scheme-handler/ginu", "bundle/deb/*.deb"):
        assert needle in spec, needle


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
