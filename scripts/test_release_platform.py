#!/usr/bin/env python3
"""A Windows update joins a live release without disturbing it.

The claims, each with a test that has been made to fail on purpose
first:

- **merge, not overwrite** — `merge_platform` adds `windows-x86_64` to the
  live latest release and keeps the Mac entry and every older release
  byte-for-byte; `tauri.json` then carries both platforms;
- **refusals** — a platform already published, a version that is not
  latest, a drifted live pair, an unbuilt platform (Linux), a URL outside
  the release, an unsigned update;
- **no loop** — the next Mac-only release drops Windows from `tauri.json`
  instead of carrying an old installer forward under a new version;
- **the gate covers both platforms** — check 8 refuses a platform present
  in one manifest and missing from the other, in either direction, and an
  unsigned or misplaced update; check 4 reads the Windows shell's
  `FileVersion`; check 6 no longer passes a tree it cannot check;
- **the command** — a rehearsal publishes the new objects first and the
  two manifests last; a gate refusal or a wrong-version installer
  publishes nothing;
- **the key** — reaches exactly one child's environment, never an argv,
  never the command log, never a file that outlives the step.

Run:  python3 scripts/test_release_platform.py
"""
from __future__ import annotations

import copy
import io
import json
import py_compile
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release as rel  # noqa: E402
import release_gate as gate  # noqa: E402
import release_manifest as rm  # noqa: E402
import release_platform as rp  # noqa: E402
import runtime_tree as rt  # noqa: E402

FAILED = 0
REPO = Path(__file__).resolve().parent.parent
NOTES = "### Fixed\n\n- The microphone no longer stays open after you close the window."
MAC_SIG = "dW50cnVzdGVkIGNvbW1lbnQ6IG1hYw=="
WIN_SIG = "dW50cnVzdGVkIGNvbW1lbnQ6IHdpbg=="


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def mac(version: str) -> dict[str, rm.Platform]:
    p = rm.release_prefix(version)
    return {"darwin-aarch64": rm.Platform(
        min_os="14.0",
        installer=rm.Installer(url=f"{p}/Ginu-{version}-aarch64.dmg", sha256="a" * 64,
                               size=812739481, format="dmg"),
        update=rm.Update(url=f"{p}/Ginu-{version}-aarch64.app.tar.gz", sha256="b" * 64,
                         size=790000000, signature=MAC_SIG))}


def win(version: str, *, signature: str = WIN_SIG, prefix: str | None = None) -> rm.Platform:
    p = prefix or rm.release_prefix(version)
    url = f"{p}/Ginu-{version}-x86_64-setup.exe"
    return rm.Platform(
        min_os="10.0.17763",
        installer=rm.Installer(url=url, sha256="c" * 64, size=279652280, format="nsis"),
        update=rm.Update(url=url, sha256="c" * 64, size=279652280, signature=signature))


def live_pair(version: str = "0.2.0") -> tuple[dict, dict]:
    """A live history: 0.1.0 then `version`, both Mac-only."""
    m1, _, _ = rm.build("0.1.0", NOTES, mac("0.1.0"), pub_date="2026-09-20T10:00:00Z")
    m2, t2, _ = rm.build(version, NOTES, mac(version), previous=m1,
                         pub_date="2026-09-27T10:00:00Z")
    return m2, t2


def refuses(fn, needle: str) -> tuple[bool, str]:
    try:
        fn()
    except rm.ManifestError as exc:
        return needle in str(exc), str(exc)
    return False, "did not refuse"


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------


def test_merge_keeps_everything_else():
    print("merge_platform adds Windows and keeps the rest byte-for-byte")
    live, live_tauri = live_pair()
    before = copy.deepcopy(live)
    manifest, tauri = rm.merge_platform(
        live, "0.2.0", "windows-x86_64", win("0.2.0"), live_tauri=live_tauri,
        checksums=("/releases/0.2.0/SHA256SUMS-windows-x86_64",
                   "/releases/0.2.0/SHA256SUMS-windows-x86_64.minisig"))
    check("the live manifest passed in is not mutated", live == before)
    latest = manifest["releases"][0]
    check("the Mac entry is identical",
          latest["platforms"].get("darwin-aarch64") == before["releases"][0]["platforms"]["darwin-aarch64"])
    check("the older release is identical", manifest["releases"][1] == before["releases"][1])
    check("latest, pub_date and notes are unchanged",
          (manifest["latest"], latest["pub_date"], latest["notes"])
          == ("0.2.0", "2026-09-27T10:00:00Z", NOTES))
    check("Windows is added with its own checksum pair",
          latest["platforms"]["windows-x86_64"]["checksums_url"].endswith("SHA256SUMS-windows-x86_64"))
    check("Windows is no longer 'unavailable'", "windows-x86_64" not in latest["unavailable"])
    check("Linux still is", "linux-x86_64" in latest["unavailable"])
    check("tauri.json carries both platforms",
          sorted(tauri["platforms"]) == ["darwin-aarch64", "windows-x86_64"],
          str(sorted(tauri["platforms"])))
    check("the Mac tauri entry is identical to the live one",
          tauri["platforms"].get("darwin-aarch64") == live_tauri["platforms"]["darwin-aarch64"])
    check("the Windows tauri url is absolute on the public host",
          tauri["platforms"]["windows-x86_64"]["url"]
          == "https://ginu.ai/releases/0.2.0/Ginu-0.2.0-x86_64-setup.exe")
    check("the Windows installer is its own update",
          latest["platforms"]["windows-x86_64"]["installer"]["url"]
          == latest["platforms"]["windows-x86_64"]["update"]["url"])


def test_merge_refusals():
    print("merge_platform refuses what would publish a lie")
    live, live_tauri = live_pair()
    once, once_tauri = rm.merge_platform(live, "0.2.0", "windows-x86_64", win("0.2.0"),
                                         live_tauri=live_tauri)
    ok, msg = refuses(lambda: rm.merge_platform(once, "0.2.0", "windows-x86_64", win("0.2.0"),
                                                live_tauri=once_tauri), "already carries")
    check("a platform already published", ok, msg)
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.1.0", "windows-x86_64", win("0.1.0")),
                      "not 0.1.0")
    check("a version that is not latest", ok, msg)
    drifted = copy.deepcopy(live_tauri)
    drifted["platforms"]["darwin-aarch64"]["signature"] = "RWQtampered"
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.2.0", "windows-x86_64", win("0.2.0"),
                                                live_tauri=drifted), "drifted")
    check("a live tauri.json that disagrees with the live manifest", ok, msg)
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.2.0", "linux-aarch64-deb", win("0.2.0")),
                      "no release build")
    check("a Linux kind with no build (arm64 .deb)", ok, msg)
    try:
        rm.merge_platform(live, "0.2.0", "windows-aarch64", win("0.2.0"))
        merged = True
    except rm.ManifestError as exc:
        merged = False
    check("Windows ARM64 merges now that its build has landed", merged)
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.2.0", "windows-riscv64", win("0.2.0")),
                      "not a platform Ginu knows")
    check("an unknown arch is refused by name, never mapped to x64", ok, msg)
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.2.0", "windows-x86_64",
                                                win("0.2.0", prefix="/releases/0.1.0")),
                      "not under /releases/0.2.0/")
    check("an artefact outside the release's prefix", ok, msg)
    ok, msg = refuses(lambda: rm.merge_platform(live, "0.2.0", "windows-x86_64",
                                                win("0.2.0", signature="  ")), "no signature")
    check("an unsigned update", ok, msg)


def test_next_mac_release_drops_windows_from_tauri():
    print("the next Mac-only release does not carry the old Windows build forward")
    live, live_tauri = live_pair()
    merged, _ = rm.merge_platform(live, "0.2.0", "windows-x86_64", win("0.2.0"),
                                  live_tauri=live_tauri)
    manifest, tauri, _ = rm.build("0.3.0", NOTES, mac("0.3.0"), previous=merged)
    check("tauri.json for 0.3.0 has no Windows entry", "windows-x86_64" not in tauri["platforms"],
          str(sorted(tauri["platforms"])))
    older = next(r for r in manifest["releases"] if r["version"] == "0.2.0")
    check("0.2.0's Windows entry survives in the history", "windows-x86_64" in older["platforms"])


# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------


def _gate_ctx(tmp: Path, manifest: dict, tauri: dict, platform="windows-x86_64",
              app: Path | None = None) -> gate.GateContext:
    mpath, tpath = tmp / "manifest.json", tmp / "tauri.json"
    mpath.write_text(json.dumps(manifest, indent=2))
    tpath.write_text(json.dumps(tauri, indent=2))
    if app is None:
        app = tmp / "payload"
        app.mkdir(exist_ok=True)
    return gate.GateContext(app_path=app, manifest_path=mpath, manifest=manifest,
                            tauri_manifest_path=tpath, dmg_path=None, platform=platform,
                            info_panel_source=tmp / "content.ts")


def _findings(r) -> str:
    return "\n".join(f.render() for f in r.findings)


def test_gate_check_8_covers_both_platforms():
    print("the gate's check 8 covers every platform, both directions")
    live, live_tauri = live_pair()
    manifest, tauri = rm.merge_platform(live, "0.2.0", "windows-x86_64", win("0.2.0"),
                                        live_tauri=live_tauri)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        r = gate.check_manifests_agree(_gate_ctx(tmp, manifest, tauri))
        check("a merged pair passes", r.status == "pass", _findings(r))

        t = copy.deepcopy(tauri)
        del t["platforms"]["windows-x86_64"]
        r = gate.check_manifests_agree(_gate_ctx(tmp, manifest, t))
        check("Windows in manifest.json but not tauri.json is refused",
              r.status == "fail" and "no entry in" in _findings(r), _findings(r))

        t = copy.deepcopy(tauri)
        del t["platforms"]["darwin-aarch64"]
        r = gate.check_manifests_agree(_gate_ctx(tmp, manifest, t))
        check("...and the Mac, when only Windows is published",
              r.status == "fail" and "darwin-aarch64" in _findings(r), _findings(r))

        m = copy.deepcopy(manifest)
        del m["releases"][0]["platforms"]["windows-x86_64"]
        r = gate.check_manifests_agree(_gate_ctx(tmp, m, tauri))
        check("Windows in tauri.json but not manifest.json is refused",
              r.status == "fail" and "has no update in" in _findings(r), _findings(r))

        m, t = copy.deepcopy(manifest), copy.deepcopy(tauri)
        m["releases"][0]["platforms"]["windows-x86_64"]["update"]["signature"] = ""
        t["platforms"]["windows-x86_64"]["signature"] = ""
        r = gate.check_manifests_agree(_gate_ctx(tmp, m, t))
        check("an unsigned Windows update is refused even when both files agree",
              r.status == "fail" and "no signature" in _findings(r), _findings(r))

        m, t = copy.deepcopy(manifest), copy.deepcopy(tauri)
        old = "/releases/0.1.0/Ginu-0.1.0-x86_64-setup.exe"
        m["releases"][0]["platforms"]["windows-x86_64"]["update"]["url"] = old
        t["platforms"]["windows-x86_64"]["url"] = rm.absolute(old)
        r = gate.check_manifests_agree(_gate_ctx(tmp, m, t))
        check("an older release's installer under the new version is refused",
              r.status == "fail" and "not under /releases/0.2.0/" in _findings(r), _findings(r))


def fake_pe(version: str) -> bytes:
    """Enough of a VS_VERSIONINFO string table for pe_file_version: a
    decoy hit in 'code' first, then the real key/value, DWORD-aligned."""
    decoy = "FileVersion".encode("utf-16-le") + b"\0\0" + "garbage!".encode("utf-16-le")
    body = b"MZ" + b"\0" * 62 + decoy + b"\0\0\0\0"
    key = "FileVersion".encode("utf-16-le") + b"\0\0"
    blob = body + key
    blob += b"\0" * ((4 - len(blob) % 4) % 4)
    return blob + version.encode("utf-16-le") + b"\0\0" + b"\0" * 16


def make_payload(root: Path, version: str, shell_version: str | None = None) -> Path:
    """A Windows install tree the real gate can judge: the shell, a
    sourceless vori, and a web bundle carrying the real info-panel copy."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "ginu-desktop.exe").write_bytes(fake_pe(shell_version or version))
    site = root / "runtime" / "Lib" / "site-packages"
    (site / "vori").mkdir(parents=True, exist_ok=True)
    src = root / "_init_src.py"
    src.write_text(f'__version__ = "{version}"\n')
    # Gate check 18: the notice file at the top of vori/, and every module on
    # the hardening list compiled with the notice constant in its .pyc.
    (site / "vori" / rt.AI_NOTICE_NAME).write_text(
        rt.AI_NOTICE_PHRASE + "\n", encoding="utf-8")
    for mod in rt.AI_NOTICE_MODULES:
        cfile = site / "vori" / f"{mod}.pyc"
        cfile.parent.mkdir(parents=True, exist_ok=True)
        src.write_text((f'__version__ = "{version}"\n' if mod == "__init__" else "")
                       + f'{rt.AI_NOTICE_CONSTANT} = "{rt.AI_NOTICE_PHRASE}"\n')
        py_compile.compile(str(src), cfile=str(cfile), doraise=True)
    src.unlink()
    dist = site / "vori-web" / "dist"
    (dist / "assets").mkdir(parents=True, exist_ok=True)
    markers = gate._extract_info_panel_markers(
        (REPO / "vori-web" / "src" / "infopanel" / "content.ts").read_text(encoding="utf-8"))
    (dist / "assets" / "index.js").write_text(
        "/*! @license MIT — third-party licence comments are retained (FR-26) */\n"
        "const INFO_PANEL=[" + "".join(f'"{m}",' for m in markers) + "];export default INFO_PANEL;\n")
    (dist / "index.html").write_text("<!doctype html><html><body></body></html>\n")
    return root


def test_gate_windows_checks_4_and_6():
    print("checks 4 and 6 judge a Windows tree honestly")
    live, live_tauri = live_pair()
    manifest, tauri = rm.merge_platform(live, "0.2.0", "windows-x86_64", win("0.2.0"),
                                        live_tauri=live_tauri)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        good = make_payload(tmp / "good", "0.2.0")
        r = gate.check_version_agreement(_gate_ctx(tmp, manifest, tauri, app=good))
        check("check 4 passes when FileVersion, vori and the manifest agree",
              r.status == "pass", _findings(r))
        stale = make_payload(tmp / "stale", "0.2.0", shell_version="0.1.0")
        r = gate.check_version_agreement(_gate_ctx(tmp, manifest, tauri, app=stale))
        check("check 4 refuses a shell built at 0.1.0 published as 0.2.0",
              r.status == "fail" and "FileVersion='0.1.0'" in _findings(r), _findings(r))
        r = gate.check_codesign(_gate_ctx(tmp, manifest, tauri, app=good))
        check("check 6 is a named SKIP on Windows, not a pass",
              r.status == "skip" and "T6.8" in (r.skip_reason or ""), r.status)


# ---------------------------------------------------------------------------
# the command, rehearsed
# ---------------------------------------------------------------------------


def _run(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = rp.main(argv)
    return code, out.getvalue() + err.getvalue()


def _setup(tmp: Path, installer_version: str = "0.2.0", payload_version: str = "0.2.0"):
    live, live_tauri = live_pair()
    (tmp / "live").mkdir()
    (tmp / "live" / "manifest.json").write_text(json.dumps(live, indent=2))
    (tmp / "live" / "tauri.json").write_text(json.dumps(live_tauri, indent=2))
    exe = tmp / f"vori_{installer_version}_x64-setup.exe"
    exe.write_bytes(b"MZ stand-in NSIS installer\n" + b"\0" * 4096)
    payload = make_payload(tmp / "payload", payload_version)
    bucket = tmp / "bucket"
    # Check 12 scans the repo's sources, not this payload, and is red on
    # main for a reason unrelated to publishing (vori/onboarding/pathprobe.py
    # imports winreg; audit §6). Skipping it here keeps this test about the
    # command; release_gate's own suite owns check 12.
    argv = ["0.2.0", "--dry-run", "--installer", str(exe),
            "--live-manifest", str(tmp / "live" / "manifest.json"),
            "--live-tauri", str(tmp / "live" / "tauri.json"),
            "--payload", str(payload), "--build-dir", str(tmp / "build"),
            "--bucket", f"file://{bucket}", "--skip-check", "12"]
    return live, live_tauri, argv, bucket


def _published(bucket: Path) -> list[str]:
    return sorted(str(p.relative_to(bucket)) for p in bucket.rglob("*") if p.is_file())


def test_command_publishes_manifest_last():
    print("release_platform.py, rehearsed: new objects first, the two manifests last")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        live, live_tauri, argv, bucket = _setup(tmp)
        seen: list[rel.LocalPublisher] = []
        real = rel.make_publisher

        def spy(*a, **k):
            p = real(*a, **k)
            seen.append(p)
            return p
        rel.make_publisher = spy
        try:
            code, out = _run(argv)
        finally:
            rel.make_publisher = real
        check("the rehearsal completes", code == 0, out[-1500:])
        if code != 0:
            return
        keys = seen[0].put_keys
        check("six objects are put", len(keys) == 6, str(keys))
        check("the two manifests are the last two puts",
              keys[-2:] == ["/releases/manifest.json", "/releases/latest/tauri.json"], str(keys))
        check("every earlier put is under /releases/0.2.0/",
              all(k.startswith("/releases/0.2.0/") for k in keys[:-2]), str(keys))
        check("both manifests are invalidated",
              sorted(seen[0].invalidated) == ["/releases/latest/tauri.json", "/releases/manifest.json"])
        published = json.loads((bucket / "releases" / "manifest.json").read_text())
        check("the published manifest keeps the Mac entry exactly",
              published["releases"][0]["platforms"]["darwin-aarch64"]
              == live["releases"][0]["platforms"]["darwin-aarch64"])
        check("...and the older release", published["releases"][1] == live["releases"][1])
        t = json.loads((bucket / "releases" / "latest" / "tauri.json").read_text())
        check("the published tauri.json carries both platforms",
              sorted(t["platforms"]) == ["darwin-aarch64", "windows-x86_64"], str(t["platforms"]))
        check("the rollback restores both manifests",
              "previous-manifest.json" in out and "previous-tauri.json" in out)


def test_command_refusals_publish_nothing():
    print("release_platform.py refuses early and publishes nothing")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _, _, argv, bucket = _setup(tmp, installer_version="0.1.0")
        argv[argv.index("--installer") + 1] = str(tmp / "vori_0.1.0_x64-setup.exe")
        code, out = _run(argv)
        check("an installer built at 0.1.0 is refused for 0.2.0",
              code == 1 and "was built at 0.1.0" in out, out[-800:])
        check("...before anything is published", _published(bucket) == [], str(_published(bucket)))

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _, _, argv, bucket = _setup(tmp, payload_version="0.1.9")
        code, out = _run(argv)
        check("a payload whose vori disagrees is refused by the real gate",
              code == 1 and "refused at `gate`" in out and "[4/20] version agreement ... FAIL" in out,
              out[-1500:])
        check("...and nothing is published", _published(bucket) == [], str(_published(bucket)))

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _, _, argv, _ = _setup(tmp)
        argv.remove("--dry-run")
        code, out = _run(argv)
        check("--skip-check is refused outside a rehearsal", code == 2 and "rehearsals" in out, out)


# ---------------------------------------------------------------------------
# the key
# ---------------------------------------------------------------------------


class RecordingRunner(rel.Runner):
    """Runs nothing; records argv, env and stdin of every call."""

    def __init__(self, log_path: Path):
        super().__init__(rehearsal=False, log_path=log_path)
        self.calls: list[tuple[list[str], dict | None, str | None]] = []

    def run(self, argv, *, cwd=None, env=None, input=None, **kw):
        argv = [str(a) for a in argv]
        self.calls.append((argv, dict(env) if env is not None else None, input))
        self._log("$ " + " ".join(argv))
        if argv[:4] == ["pnpm", "tauri", "signer", "sign"]:
            Path(argv[4] + ".sig").write_text("c2lnbmF0dXJl\n")
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_key_reaches_one_child_only():
    print("the private key reaches one child's environment and nothing else")
    # Starts like a decoded minisign key so sign_sums writes it as-is.
    secret = "untrusted comment: SENTINEL-PRIVATE-KEY-7f3a"
    password = "SENTINEL-PASSWORD-91c2"
    real = rel._keychain_secret
    rel._keychain_secret = lambda service, account=None: (
        password if service == rel.preflight.SIGNING_KEY_PASSWORD_SERVICE else secret)
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            work = tmp / "work"
            work.mkdir()
            exe = work / "Ginu-0.2.0-x86_64-setup.exe"
            exe.write_bytes(b"MZ")
            runner = RecordingRunner(work / "commands.log")

            class C:
                rehearsal = False
                repo_root = REPO
            ctx = C()
            ctx.runner, ctx.work = runner, work
            rel.sign_update(ctx, exe)
            sums = work / "SHA256SUMS-windows-x86_64"
            sums.write_text("x  y\n")
            rel.sign_sums(ctx, sums, work / "SHA256SUMS-windows-x86_64.minisig")

            with_key = [c for c in runner.calls if c[1] and secret in c[1].values()]
            check("exactly one call carries the key in its env", len(with_key) == 1,
                  str([c[0][:4] for c in with_key]))
            check("...and it is the signer",
                  bool(with_key) and with_key[0][0][:4] == ["pnpm", "tauri", "signer", "sign"])
            check("the key is in no argv",
                  not any(secret in " ".join(c[0]) or password in " ".join(c[0]) for c in runner.calls))
            check("the password reaches minisign on stdin only",
                  any(c[2] and password in c[2] and c[0][0] == "minisign" for c in runner.calls))
            leftovers = [p.name for p in tmp.rglob("*") if p.is_file()
                         and (secret in p.read_text(errors="ignore")
                              or password in p.read_text(errors="ignore"))]
            check("no file left behind contains the key or its password", leftovers == [],
                  str(leftovers))
            check("the decoded key file used by minisign is gone",
                  not (work / "minisign.key").exists())
    finally:
        rel._keychain_secret = real


def test_arm64_names():
    print("windows-aarch64 has its own staged and built names (Tauri's arm64 suffix)")
    check("staged name carries aarch64, not x86_64",
          rp.STAGED_NAME["windows-aarch64"].format(v="0.2.0") == "Ginu-0.2.0-aarch64-setup.exe")
    m = rp.BUILT_NAME["windows-aarch64"].match("vori_0.2.0_arm64-setup.exe")
    check("Tauri's vori_<v>_arm64-setup.exe is read for its version", bool(m) and m["v"] == "0.2.0")
    check("an x64 installer is not mistaken for an arm64 one",
          rp.BUILT_NAME["windows-aarch64"].match("vori_0.2.0_x64-setup.exe") is None
          and rp.BUILT_NAME["windows-x86_64"].match("vori_0.2.0_arm64-setup.exe") is None)


def main() -> int:
    test_arm64_names()
    test_merge_keeps_everything_else()
    test_merge_refusals()
    test_next_mac_release_drops_windows_from_tauri()
    test_gate_check_8_covers_both_platforms()
    test_gate_windows_checks_4_and_6()
    test_command_publishes_manifest_last()
    test_command_refusals_publish_nothing()
    test_key_reaches_one_child_only()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
