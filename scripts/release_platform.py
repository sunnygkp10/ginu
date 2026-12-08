#!/usr/bin/env python3
"""Add a Windows build to a release that is already live.

    python3 scripts/release_platform.py 0.2.0 \\
        --installer ~/Downloads/vori_0.2.0_x64-setup.exe \\
        --live-manifest live/manifest.json --live-tauri live/tauri.json \\
        --bucket s3://… --distribution-id E…
    python3 scripts/release_platform.py 0.2.0 … --dry-run

`release.py` cuts a release on the Mac and publishes `darwin-aarch64`.
The Windows installer is built elsewhere (CodeBuild `vori-xplatbuild-windows`)
and arrives later, so this is a second, short command that **merges** one
platform into the live release instead of rebuilding the manifests:

1. **preflight** — the installer's own version (file name *and* the shell's
   `FileVersion`) is the release's; the live pair names this version as
   latest, does not already carry the platform, and agrees with itself.
2. **stage** — the installer is copied to `vori-<v>-x86_64-setup.exe`.
   The bytes are unchanged; only the name follows the Mac's scheme.
3. **sign** — `tauri signer sign` on **this Mac**, with the same keychain
   key and the same helper as the Mac tarball (`release.sign_update`).
   The private key is never given to the build machine. Then the
   signature is verified against the pubkey the shipped app embeds.
4. **checksums** — `SHA256SUMS-<platform>` and its `.minisig`. The
   release's own `SHA256SUMS` is already published and immutable.
5. **manifests** — `release_manifest.merge_platform` over the live pair.
   Every other platform and every older release are kept unchanged.
6. **gate** — `release_gate.py` over the unpacked installer (`7zz x`, or
   `--payload`), with both manifests and the installer. Check 8 checks
   every platform in both files, so the gate covers the Mac entry too.
7. **upload** — the four new immutable objects first, then the two
   manifests **last**, then an invalidation. The rollback prints both
   previous files, because restoring only `manifest.json` would leave the
   updater offering what the page no longer offers.

`--dry-run` runs every step against real files. It executes no signer,
touches no network and publishes nowhere real: the stand-in bucket is a
directory. The Linux arm64 .deb is refused at step 5 until it has a build.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release as rel  # noqa: E402
import release_gate as gate_mod  # noqa: E402
import release_manifest as rm  # noqa: E402
import release_preflight as preflight  # noqa: E402

REPO_ROOT = rel.REPO_ROOT

#: Where each platform's artefact name puts the arch, matching the Mac's
#: `vori-<v>-aarch64.dmg`. Tauri's NSIS bundle names itself
#: `vori_<v>_x64-setup.exe`; that pattern is how preflight reads the
#: version the installer was built at.
STAGED_NAME = {"windows-x86_64": "Ginu-{v}-x86_64-setup.exe",
               "windows-aarch64": "Ginu-{v}-aarch64-setup.exe",
               "linux-x86_64": "Ginu-{v}-x86_64.AppImage",
               "linux-x86_64-deb": "Ginu-{v}-amd64.deb",
               "linux-aarch64-deb": "Ginu-{v}-arm64.deb"}
BUILT_NAME = {"windows-x86_64": re.compile(r"^(?:vori|Ginu)_(?P<v>[^_]+)_x64-setup\.exe$"),
              "windows-aarch64": re.compile(r"^(?:vori|Ginu)_(?P<v>[^_]+)_arm64-setup\.exe$"),
              # Tauri's own names for the Linux bundles.
              "linux-x86_64": re.compile(r"^(?:vori|Ginu)_(?P<v>[^_]+)_amd64\.AppImage$"),
              "linux-x86_64-deb": re.compile(r"^(?:vori|Ginu)_(?P<v>[^_]+)_amd64\.deb$"),
              "linux-aarch64-deb": re.compile(r"^(?:vori|Ginu)_(?P<v>[^_]+)_arm64\.deb$")}


@dataclasses.dataclass
class Ctx:
    version: str
    platform: str
    installer: Path
    live_manifest: dict
    live_tauri: dict
    repo_root: Path
    build_dir: Path
    rehearsal: bool
    runner: rel.Runner
    publisher: rel.Publisher
    payload: Path | None = None
    skip_checks: tuple[int, ...] = ()
    reaches_upload: bool = True
    facts: dict = dataclasses.field(default_factory=dict)

    @property
    def work(self) -> Path:
        # Its own directory, never the Mac run's `release/<v>/`, so the two
        # commands can share a --build-dir without touching each other's state.
        return self.build_dir / "release" / self.version / "platforms" / self.platform

    @property
    def dist_dir(self) -> Path:
        return self.work / "dist"

    @property
    def kind(self) -> rm.PlatformKind:
        return rm.PLATFORM_KINDS[self.platform]

    def say(self, line: str) -> None:
        print(f"    {line}")


def step_preflight(ctx: Ctx) -> None:
    if ctx.platform not in STAGED_NAME:
        raise rel.ReleaseError(
            f"{ctx.platform} has no release build this command knows how to "
            f"publish ({', '.join(STAGED_NAME)}).")
    if not ctx.installer.is_file():
        raise rel.ReleaseError(f"no installer at {ctx.installer}")

    # The version the installer was *built* at. CodeBuild builds whatever
    # version the checked-in config carries (0.1.0 on main today); an
    # installer built at 0.1.0 and published as 0.2.0 installs, still
    # reports 0.1.0 to the updater, and is offered the same update forever.
    m = BUILT_NAME[ctx.platform].match(ctx.installer.name)
    if m is None:
        raise rel.ReleaseError(
            f"{ctx.installer.name} is not named like a Tauri NSIS bundle "
            f"(Ginu_<version>_<x64|arm64>-setup.exe), so the version it was built at "
            f"cannot be read. Pass the file CodeBuild produced, unrenamed.")
    if m["v"] != ctx.version:
        raise rel.ReleaseError(
            f"{ctx.installer.name} was built at {m['v']}, not {ctx.version}. "
            f"Build the Windows installer from the release commit (the one "
            f"release.py's `version` step made) so the shell reports "
            f"{ctx.version} — otherwise every Windows install loops on this update.")

    # Refuse on the live pair now rather than after signing: a trial merge
    # with a placeholder platform runs every refusal merge_platform has.
    placeholder = rm.Platform(
        min_os=ctx.kind.min_os,
        installer=rm.Installer(url=f"{rm.release_prefix(ctx.version)}/x", sha256="0",
                               size=0, format=ctx.kind.installer_format),
        update=(rm.Update(url=f"{rm.release_prefix(ctx.version)}/x", sha256="0", size=0,
                          signature="preflight") if ctx.kind.installer_is_update else None))
    try:
        rm.merge_platform(ctx.live_manifest, ctx.version, ctx.platform, placeholder,
                          live_tauri=ctx.live_tauri)
    except rm.ManifestError as exc:
        raise rel.ReleaseError(str(exc)) from None

    if not ctx.rehearsal and ctx.kind.installer_is_update:
        for service in (preflight.SIGNING_KEY_SERVICE, preflight.SIGNING_KEY_PASSWORD_SERVICE):
            # Presence only: no -w, so the secret is not read here.
            if subprocess.run(["security", "find-generic-password", "-s", service],
                              capture_output=True).returncode != 0:
                raise rel.ReleaseError(f"no keychain item {service!r}; the update key signs this.")
        if ctx.reaches_upload:
            if isinstance(ctx.publisher, rel.NoPublisher):
                ctx.publisher.put("", ctx.installer)  # refuses, in its own words
            if isinstance(ctx.publisher, rel.S3Publisher) and not ctx.publisher.distribution_id:
                # Checked here because S3Publisher only discovers it after
                # the manifests are already up — a live flip with a stale cache.
                raise rel.ReleaseError(
                    "no --distribution-id, so the two manifests could be uploaded "
                    "but never invalidated. Refusing before anything is signed.")
    ctx.say(f"{ctx.installer.name}: built at {ctx.version}; the live pair accepts {ctx.platform}")


def step_stage(ctx: Ctx) -> None:
    if ctx.dist_dir.exists():
        shutil.rmtree(ctx.dist_dir)
    ctx.dist_dir.mkdir(parents=True)
    staged = ctx.dist_dir / STAGED_NAME[ctx.platform].format(v=ctx.version)
    shutil.copy2(ctx.installer, staged)
    ctx.facts["installer"] = staged
    ctx.say(f"{staged.name}: {rel.human(staged.stat().st_size)}")


def step_sign(ctx: Ctx) -> None:
    staged: Path = ctx.facts["installer"]
    if not ctx.kind.installer_is_update:
        # A .deb is not replaced by the updater (D5): nothing to sign, and
        # an update block would put it in tauri.json.
        ctx.facts["signature"] = None
        ctx.say(f"{staged.name}: not self-updating, nothing to sign")
        return
    sig_path = rel.sign_update(ctx, staged)
    rel._verify_own_signature(ctx, staged, sig_path)
    ctx.facts["signature"] = sig_path.read_text(encoding="utf-8").strip()


def step_checksums(ctx: Ctx) -> None:
    sums = ctx.dist_dir / f"SHA256SUMS-{ctx.platform}"
    artefacts = sorted(f for f in ctx.dist_dir.iterdir()
                       if f.is_file() and not f.name.startswith("SHA256SUMS"))
    sums.write_text("".join(f"{rel.sha256_file(f)}  {f.name}\n" for f in artefacts),
                    encoding="utf-8")
    ctx.runner.run(["shasum", "-a", "256", "-c", sums.name], cwd=ctx.dist_dir,
                   why="the list is checked by the tool a verifier will use",
                   even_in_rehearsal=shutil.which("shasum") is not None)
    sig = ctx.dist_dir / f"{sums.name}.minisig"
    rel.sign_sums(ctx, sums, sig)
    ctx.facts["sums"], ctx.facts["sums_sig"] = sums, sig
    ctx.say(f"{len(artefacts)} artefacts in {sums.name}")


def step_manifests(ctx: Ctx) -> None:
    staged: Path = ctx.facts["installer"]
    prefix = rm.release_prefix(ctx.version)
    sha = rel.sha256_file(staged)
    size = staged.stat().st_size
    url = f"{prefix}/{staged.name}"
    if ctx.platform == "darwin-aarch64":
        raise rel.ReleaseError(f"{ctx.platform}'s update is not its installer; not supported here")
    platform = rm.Platform(
        min_os=ctx.kind.min_os,
        installer=rm.Installer(url=url, sha256=sha, size=size, format=ctx.kind.installer_format),
        update=(rm.Update(url=url, sha256=sha, size=size, signature=ctx.facts["signature"])
                if ctx.kind.installer_is_update else None))
    try:
        manifest, tauri = rm.merge_platform(
            ctx.live_manifest, ctx.version, ctx.platform, platform,
            live_tauri=ctx.live_tauri,
            checksums=(f"{prefix}/{ctx.facts['sums'].name}",
                       f"{prefix}/{ctx.facts['sums_sig'].name}"))
    except rm.ManifestError as exc:
        raise rel.ReleaseError(str(exc)) from None

    (ctx.work / "latest").mkdir(parents=True, exist_ok=True)
    for name, data in (("manifest.json", manifest), ("latest/tauri.json", tauri),
                       ("previous-manifest.json", ctx.live_manifest),
                       ("previous-tauri.json", ctx.live_tauri)):
        (ctx.work / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    ctx.facts["manifest"] = ctx.work / "manifest.json"
    ctx.facts["tauri"] = ctx.work / "latest" / "tauri.json"
    ctx.say(f"tauri.json now carries: {', '.join(sorted(tauri['platforms']))}")


def step_gate(ctx: Ctx) -> None:
    payload = ctx.payload
    if payload is None:
        payload = ctx.work / "payload"
        if payload.exists():
            shutil.rmtree(payload)
        if ctx.platform.startswith("linux"):
            raise rel.ReleaseError(
                "no --payload: unpack the Linux package yourself (`dpkg-deb -x` for "
                "the .deb, `--appimage-extract` for the AppImage) and pass the tree.")
        if shutil.which("7zz") is None and shutil.which("7z") is None:
            raise rel.ReleaseError(
                "no 7zz/7z to unpack the NSIS installer for the gate "
                "(brew install sevenzip), and no --payload was given.")
        # Local and read-only on the installer, so it runs in a rehearsal
        # too: rehearsing against a real CodeBuild installer gates real bytes.
        ctx.runner.run([shutil.which("7zz") or "7z", "x", "-y", f"-o{payload}",
                        str(ctx.facts["installer"])], capture=True,
                       even_in_rehearsal=True, why="unpack the installer to gate its contents")
    skips = [a for n in ctx.skip_checks for a in ("--skip-check", str(n))]
    proc = ctx.runner.run(
        [sys.executable, str(rel.GATE), str(payload),
         "--manifest", str(ctx.facts["manifest"]),
         "--tauri-manifest", str(ctx.facts["tauri"]),
         "--installer", str(ctx.facts["installer"]),
         "--platform", ctx.platform, *skips],
        capture=True, check=False, even_in_rehearsal=True,
        why="the hygiene gate, on the unpacked installer and both manifests")
    print(proc.stdout or "", end="")
    if proc.returncode != 0:
        raise rel.ReleaseError(
            "the hygiene gate refused this platform (above). Nothing has been "
            "uploaded; the live release is untouched.\n" + (proc.stderr or "").strip())
    ctx.facts["gate_passed"] = True


def step_upload(ctx: Ctx) -> None:
    """Immutable, version-scoped objects first; the two manifests last."""
    if not ctx.facts.get("gate_passed"):
        raise rel.ReleaseError("refusing to upload: the gate has not passed in this run.")
    prefix = rm.release_prefix(ctx.version)
    live_names = _names_the_live_release_references(ctx)
    for path in sorted(ctx.dist_dir.iterdir()):
        if path.name in live_names:
            raise rel.ReleaseError(
                f"{prefix}/{path.name} is already published by this release. "
                f"Published objects are immutable; refusing to overwrite it.")
    for path in sorted(ctx.dist_dir.iterdir()):
        if path.is_file():
            ctx.publisher.put(f"{prefix}/{path.name}", path)
    ctx.publisher.put("/releases/manifest.json", ctx.facts["manifest"])
    ctx.publisher.put("/releases/latest/tauri.json", ctx.facts["tauri"])
    ctx.publisher.invalidate(["/releases/manifest.json", "/releases/latest/tauri.json"])

    print("\n  to roll this back, re-publish BOTH previous manifests:")
    for key, name in (("/releases/manifest.json", "previous-manifest.json"),
                      ("/releases/latest/tauri.json", "previous-tauri.json")):
        print(f"    {_copy_command(ctx.publisher, ctx.work / name, key)}")


def _names_the_live_release_references(ctx: Ctx) -> set[str]:
    entry = next(r for r in ctx.live_manifest["releases"] if r.get("version") == ctx.version)
    urls = [entry.get(k) for k in ("notes_url", "checksums_url", "checksums_sig_url")]
    for plat in (entry.get("platforms") or {}).values():
        urls += [plat.get("installer", {}).get("url"), plat.get("update", {}).get("url"),
                 plat.get("checksums_url"), plat.get("checksums_sig_url")]
        if plat.get("update", {}).get("url"):
            urls.append(plat["update"]["url"] + ".sig")
    return {u.rsplit("/", 1)[-1] for u in urls if u}


def _copy_command(publisher: rel.Publisher, source: Path, key: str) -> str:
    if isinstance(publisher, rel.S3Publisher):
        return f"aws s3 cp {source} s3://{publisher.bucket}{key}"
    if isinstance(publisher, rel.LocalPublisher):
        return f"cp {source} {publisher.root}{key}"
    return f"(no bucket) {source} -> {key}"


STEPS = [
    ("preflight", step_preflight),
    ("stage", step_stage),
    ("sign", step_sign),
    ("checksums", step_checksums),
    ("manifests", step_manifests),
    ("gate", step_gate),
    ("upload", step_upload),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Merge a signed Windows build into the live release.")
    parser.add_argument("version")
    parser.add_argument("--platform", default="windows-x86_64")
    parser.add_argument("--installer", type=Path, required=True,
                        help="the NSIS setup .exe exactly as the build produced it")
    parser.add_argument("--live-manifest", type=Path, required=True,
                        help="the manifest.json currently published")
    parser.add_argument("--live-tauri", type=Path, required=True,
                        help="the latest/tauri.json currently published")
    parser.add_argument("--payload", type=Path, default=None,
                        help="an already-unpacked install tree to gate, instead of 7zz x")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--stop-after", choices=[n for n, _ in STEPS], default=None)
    parser.add_argument("--skip-check", type=int, action="append", default=[], metavar="N",
                        help="rehearsal only: forward --skip-check N to the gate")
    parser.add_argument("--bucket", default=None)
    parser.add_argument("--distribution-id", default=None)
    parser.add_argument("--build-dir", type=Path, default=REPO_ROOT / "build")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # a test captures into a StringIO
        sys.stdout.reconfigure(line_buffering=True)

    if args.skip_check and not args.dry_run:
        print("error: --skip-check is for rehearsals. A real publish passes every "
              "gate check or does not publish.", file=sys.stderr)
        return 2

    work = args.build_dir / "release" / args.version / "platforms" / args.platform
    work.mkdir(parents=True, exist_ok=True)
    runner = rel.Runner(rehearsal=args.dry_run, log_path=work / "commands.log")
    publisher = rel.make_publisher(argparse.Namespace(
        bucket=args.bucket, dry_run=args.dry_run, distribution_id=args.distribution_id),
        work, runner)
    ctx = Ctx(version=args.version, platform=args.platform,
              installer=args.installer.expanduser().resolve(),
              live_manifest=json.loads(args.live_manifest.read_text(encoding="utf-8")),
              live_tauri=json.loads(args.live_tauri.read_text(encoding="utf-8")),
              repo_root=REPO_ROOT, build_dir=args.build_dir, rehearsal=args.dry_run,
              runner=runner, publisher=publisher, payload=args.payload,
              skip_checks=tuple(args.skip_check),
              reaches_upload=args.stop_after in (None, "upload"))

    banner = (f"Ginu {args.version} + {args.platform}"
              + ("  —  REHEARSAL, nothing leaves this Mac" if args.dry_run else ""))
    print(f"\n{banner}\n{'=' * len(banner)}\n")
    for index, (name, fn) in enumerate(STEPS, start=1):
        print(f"[{index}/{len(STEPS)}] {name}")
        try:
            fn(ctx)
        except rel.ReleaseError as exc:
            print(f"\nrefused at `{name}`:\n\n{exc}\n", file=sys.stderr)
            return 1
        if name == args.stop_after:
            print(f"\nstopped after `{name}`.")
            return 0
    print(f"\ndone. Published to {publisher.describe()}"
          + ("  (rehearsal: a directory, not a bucket)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
