#!/usr/bin/env python3
"""L15 — Linux release plumbing, dark: three entries stage, nothing is built.

Claims:
- the manifest accepts the x64 AppImage and both .debs once `built` is
  true, keeps the AppImage alone in `tauri.json`, and refuses a .deb with
  an update block or an AppImage without one;
- `PlatformKind.built` is still false for all three, so the real command
  refuses Linux and the site keeps saying Linux is unavailable;
- the gate reads a shell version from the .deb and refuses a mismatch.

Run:  python3 scripts/test_release_linux_plumbing.py
"""
from __future__ import annotations

import dataclasses
import gzip
import io
import json
import lzma
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_gate as gate  # noqa: E402
import release_manifest as rm  # noqa: E402
import release_platform as rp  # noqa: E402
import test_release_platform as base  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
LINUX_KEYS = ("linux-x86_64", "linux-x86_64-deb", "linux-aarch64-deb")
SIG = "dW50cnVzdGVkIGNvbW1lbnQ6IGxpbnV4"


def entry(key: str, version: str = "0.2.0") -> rm.Platform:
    p = rm.release_prefix(version)
    name = rp.STAGED_NAME[key].format(v=version)
    inst = rm.Installer(url=f"{p}/{name}", sha256="d" * 64, size=1234,
                        format=rm.PLATFORM_KINDS[key].installer_format)
    upd = (rm.Update(url=inst.url, sha256="d" * 64, size=1234, signature=SIG)
           if rm.PLATFORM_KINDS[key].installer_is_update else None)
    return rm.Platform(min_os="", installer=inst, update=upd)


def built(monkey: dict) -> dict:
    return {k: dataclasses.replace(v, built=True) if k in LINUX_KEYS else v
            for k, v in monkey.items()}


class Built:
    """Flip `built` for the Linux kinds for the length of a with-block."""
    def __enter__(self):
        self.saved = dict(rm.PLATFORM_KINDS)
        rm.PLATFORM_KINDS.update(built(self.saved))

    def __exit__(self, *a):
        rm.PLATFORM_KINDS.clear()
        rm.PLATFORM_KINDS.update(self.saved)


def make_deb(path: Path, version: str, *, compression: str = "gz") -> Path:
    control = f"Package: ginu\nVersion: {version}\nArchitecture: arm64\n".encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("./control")
        info.size = len(control)
        tar.addfile(info, io.BytesIO(control))
    raw = buf.getvalue()
    members = {"gz": ("control.tar.gz", gzip.compress(raw)),
               "xz": ("control.tar.xz", lzma.compress(raw)),
               "zst": ("control.tar.zst", b"\x28\xb5\x2f\xfd not really zstd")}
    cname, cbytes = members[compression]
    out = b"!<arch>\n"
    for name, body in (("debian-binary", b"2.0\n"), (cname, cbytes)):
        out += f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(body):<10}`\n".encode()
        out += body + (b"\n" if len(body) % 2 else b"")
    path.write_bytes(out)
    return path


def test_only_the_unbuilt_linux_kind_is_refused_by_the_real_manifest():
    live, tauri = base.live_pair()
    for key in ("linux-x86_64", "linux-x86_64-deb"):
        assert rm.PLATFORM_KINDS[key].built is True, key
        rm.merge_platform(live, "0.2.0", key, entry(key), live_tauri=tauri)
    for key in ("linux-aarch64-deb",):
        assert rm.PLATFORM_KINDS[key].built is False, key
        base_err = None
        try:
            rm.merge_platform(live, "0.2.0", key, entry(key), live_tauri=tauri)
        except rm.ManifestError as exc:
            base_err = str(exc)
        assert base_err and "no release build" in base_err, (key, base_err)


def test_the_page_still_says_linux_is_unavailable():
    live, _ = base.live_pair()
    assert "linux-x86_64" in live["releases"][0]["unavailable"]
    assert not any(k.endswith("-deb") for k in live["releases"][0]["unavailable"])
    fixture = json.loads((REPO / "vori-site/fixtures/manifest.json").read_text())
    assert all("linux" in v["unavailable"] and "linux" not in v["platforms"]
               for v in fixture["versions"])


def test_three_entries_merge_and_only_the_appimage_reaches_the_updater():
    live, tauri = base.live_pair()
    with Built():
        manifest, tauri_out = live, tauri
        for key in LINUX_KEYS:
            manifest, tauri_out = rm.merge_platform(
                manifest, "0.2.0", key, entry(key), live_tauri=tauri_out)
    plats = manifest["releases"][0]["platforms"]
    assert set(LINUX_KEYS) <= set(plats)
    assert "update" in plats["linux-x86_64"]
    for key in ("linux-x86_64-deb", "linux-aarch64-deb"):
        assert "update" not in plats[key], key
        assert plats[key]["installer"]["format"] == "deb"
    assert sorted(tauri_out["platforms"]) == ["darwin-aarch64", "linux-x86_64"]
    assert "linux-x86_64" not in manifest["releases"][0]["unavailable"]
    # the Mac entry survives untouched
    assert plats["darwin-aarch64"] == live["releases"][0]["platforms"]["darwin-aarch64"]


def test_a_missing_field_or_a_wrong_update_block_is_refused():
    live, tauri = base.live_pair()
    with Built():
        deb_with_update = dataclasses.replace(entry("linux-x86_64-deb"),
                                               update=entry("linux-x86_64").update)
        ok, msg = base.refuses(lambda: rm.merge_platform(
            live, "0.2.0", "linux-x86_64-deb", deb_with_update, live_tauri=tauri), "not self-updating")
        assert ok, msg
        bare = dataclasses.replace(entry("linux-x86_64"), update=None)
        ok, msg = base.refuses(lambda: rm.merge_platform(
            live, "0.2.0", "linux-x86_64", bare, live_tauri=tauri), "no update block")
        assert ok, msg
        unsigned = entry("linux-x86_64")
        unsigned = dataclasses.replace(
            unsigned, update=dataclasses.replace(unsigned.update, signature=" "))
        ok, msg = base.refuses(lambda: rm.merge_platform(
            live, "0.2.0", "linux-x86_64", unsigned, live_tauri=tauri), "no signature")
        assert ok, msg
        outside = dataclasses.replace(entry("linux-aarch64-deb"),
                                      installer=dataclasses.replace(
                                          entry("linux-aarch64-deb").installer, url="/elsewhere/x.deb"))
        ok, msg = base.refuses(lambda: rm.merge_platform(
            live, "0.2.0", "linux-aarch64-deb", outside, live_tauri=tauri), "not under")
        assert ok, msg


def test_the_release_command_names_and_still_refuses_linux():
    for key in LINUX_KEYS:
        assert key in rp.STAGED_NAME and key in rp.BUILT_NAME
    assert rp.BUILT_NAME["linux-x86_64-deb"].match("Ginu_0.2.0_amd64.deb")["v"] == "0.2.0"
    assert rp.BUILT_NAME["linux-aarch64-deb"].match("Ginu_0.2.0_arm64.deb")["v"] == "0.2.0"
    assert not rp.BUILT_NAME["linux-aarch64-deb"].match("Ginu_0.2.0_amd64.deb")
    assert rp.BUILT_NAME["linux-x86_64"].match("Ginu_0.2.0_amd64.AppImage")
    # Windows names untouched
    assert rp.STAGED_NAME["windows-x86_64"] == "Ginu-{v}-x86_64-setup.exe"


def test_deb_version_is_read_without_dpkg():
    with tempfile.TemporaryDirectory() as td:
        for comp in ("gz", "xz"):
            deb = make_deb(Path(td) / f"a-{comp}.deb", "0.2.0", compression=comp)
            assert gate.deb_control_version(deb) == "0.2.0", comp
        assert gate.deb_control_version(make_deb(Path(td) / "z.deb", "0.2.0", compression="zst")) is None
        junk = Path(td) / "junk.deb"
        junk.write_bytes(b"not an archive")
        assert gate.deb_control_version(junk) is None
        assert gate.deb_control_version(Path(td) / "absent.deb") is None


def _ctx(td: Path, deb: Path | None, latest: str, init_version: str | None) -> gate.GateContext:
    site = td / "tree/lib/python3.12/site-packages/vori"
    site.mkdir(parents=True, exist_ok=True)
    if init_version is not None:
        (site / "__init__.py").write_text(f'__version__ = "{init_version}"\n')
    manifest = td / "manifest.json"
    manifest.write_text(json.dumps({"latest": latest, "releases": []}))
    return gate.GateContext(
        app_path=td / "tree", manifest_path=manifest, manifest={"latest": latest, "releases": []},
        tauri_manifest_path=None, dmg_path=deb, platform="linux-aarch64-deb",
        info_panel_source=td / "x")


def test_gate_check_4_reads_the_deb_and_refuses_a_mismatch():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        deb = make_deb(td / "g.deb", "0.2.0")
        assert gate.check_version_agreement(_ctx(td, deb, "0.2.0", "0.2.0")).status == "pass"
        assert gate.check_version_agreement(_ctx(td, deb, "0.3.0", "0.2.0")).status == "fail"
        assert gate.check_version_agreement(_ctx(td, deb, "0.2.0", "0.1.9")).status == "fail"
        assert gate.check_version_agreement(_ctx(td, None, "0.2.0", "0.2.0")).status == "skip"
        bad = make_deb(td / "u.deb", "0.2.0", compression="zst")
        assert gate.check_version_agreement(_ctx(td, bad, "0.2.0", "0.2.0")).status == "fail"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn) and not name.startswith("test_release_platform"):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                failed += 1
                print(f"FAIL  {name}: {exc}")
    sys.exit(1 if failed else 0)
