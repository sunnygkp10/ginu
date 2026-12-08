#!/usr/bin/env python3
"""Scan, upload and verify release artefacts for the install scripts' bucket.

    scripts/release_upload.py scan   --version 0.3.2 --mac-dist build/release/0.3.2/dist
    scripts/release_upload.py upload --version 0.3.2 --dist D --manifest M --tauri T [--dry-run]
    scripts/release_upload.py verify --version 0.3.2 --dist D --manifest M --tauri T

The install scripts (get.ginu.ai/<CODE>) are served by the install Lambda, which
reads `releases/manifest.json` and `releases/<v>/…` straight out of the releases
bucket and hands the client a presigned S3 URL. So that bucket, not a CloudFront
path, is the publish target. Objects land version-scoped and immutable first;
the two manifests go up last, so a half-finished upload never advertises a file
that is not there. An existing key is never overwritten except the two manifests.

`scan` runs scripts/release_gate.py over what a user would actually receive: the
.app unpacked from the update tarball and the .app inside the mounted DMG.
Windows installers are gated by scripts/release_platform.py (7zz x, then the gate).

`verify` fetches every object back over HTTPS from a presigned bucket URL and
compares sha256 with the local file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE = REPO_ROOT / "scripts" / "release_gate.py"
BUCKET_ENV = "VORI_RELEASES_BUCKET"
REGION = "us-east-1"
PROFILE = "vori"
MANIFEST_KEYS = ("releases/manifest.json", "releases/latest/tauri.json")


def bucket() -> str:
    """The releases bucket, named by the environment. Refuses when unset."""
    name = os.environ.get(BUCKET_ENV, "").strip()
    if not name:
        raise SystemExit(f"{BUCKET_ENV} is not set: export the name of the releases bucket")
    return name


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def aws(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["aws", "--profile", PROFILE, "--region", REGION, *args],
                          capture_output=True, text=True, check=check)


def exists(key: str) -> bool:
    return aws("s3api", "head-object", "--bucket", bucket(), "--key", key,
               check=False).returncode == 0


def gate(app: Path, manifest: Path | None, tauri: Path | None) -> bool:
    cmd = [sys.executable, str(GATE), str(app), "--platform", "darwin-aarch64"]
    if manifest:
        cmd += ["--manifest", str(manifest)]
    if tauri:
        cmd += ["--tauri-manifest", str(tauri)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    print(proc.stdout, end="")
    print(proc.stderr, end="", file=sys.stderr)
    return proc.returncode == 0


def cmd_scan(args) -> int:
    dist = args.mac_dist
    manifest = dist.parent / "manifest.json"
    tauri = dist.parent / "latest" / "tauri.json"
    tarball = dist / f"Ginu-{args.version}-aarch64.app.tar.gz"
    dmg = dist / f"Ginu-{args.version}-aarch64.dmg"
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        print(f"== scan: {tarball.name} (unpacked)")
        subprocess.run(["tar", "xzf", str(tarball), "-C", tmp], check=True)
        ok &= gate(Path(tmp) / "Ginu.app", manifest, tauri)
        print(f"== scan: {dmg.name} (mounted read-only)")
        mnt = Path(tmp) / "dmg"
        mnt.mkdir()
        subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-noverify",
                        "-mountpoint", str(mnt), str(dmg)], check=True, capture_output=True)
        try:
            # Everything on the image, not only the app: a stray note or key next to it counts.
            extras = sorted(p.name for p in mnt.iterdir() if p.name != "Ginu.app"
                            and not p.name.startswith("."))
            print(f"   top level of image besides Ginu.app: {extras or 'nothing'}")
            ok &= not extras
            ok &= gate(mnt / "Ginu.app", manifest, tauri)
        finally:
            subprocess.run(["hdiutil", "detach", str(mnt)], capture_output=True)
    print("SCAN", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


def plan(args) -> list[tuple[str, Path]]:
    files = sorted(p for p in args.dist.iterdir() if p.is_file())
    return [(f"releases/{args.version}/{p.name}", p) for p in files]


def cmd_upload(args) -> int:
    objects = plan(args)
    clash = [k for k, _ in objects if exists(k)]
    if clash:
        print("refusing: already published (immutable):", *clash, sep="\n  ", file=sys.stderr)
        return 1
    for key, path in objects:
        print(f"put s3://{bucket()}/{key}  ({path.stat().st_size} bytes)")
        if not args.dry_run:
            aws("s3", "cp", str(path), f"s3://{bucket()}/{key}", "--only-show-errors")
    for key, path in zip(MANIFEST_KEYS, (args.manifest, args.tauri)):
        print(f"put s3://{bucket()}/{key}  (manifest, last)")
        if not args.dry_run:
            aws("s3", "cp", str(path), f"s3://{bucket()}/{key}", "--only-show-errors",
                "--cache-control", "no-cache")
    return 0


def fetch_sha(key: str) -> tuple[str, int]:
    url = aws("s3", "presign", f"s3://{bucket()}/{key}", "--expires-in", "900").stdout.strip()
    assert url.startswith("https://"), url
    h, n = hashlib.sha256(), 0
    with urllib.request.urlopen(url, timeout=120) as r:
        status = r.status
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
            n += len(chunk)
    print(f"   GET {url.split('?')[0]} -> HTTP {status}, {n} bytes")
    return h.hexdigest(), n


def cmd_verify(args) -> int:
    bad = 0
    for key, path in plan(args) + list(zip(MANIFEST_KEYS, (args.manifest, args.tauri))):
        want = sha256(path)
        got, n = fetch_sha(key)
        match = got == want and n == path.stat().st_size
        bad += not match
        print(f"{'OK  ' if match else 'FAIL'} {key}  sha256={got}  size={n}")
    return 1 if bad else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--version", required=True)
    s.add_argument("--mac-dist", type=Path, required=True)
    for name in ("upload", "verify"):
        s = sub.add_parser(name)
        s.add_argument("--version", required=True)
        s.add_argument("--dist", type=Path, required=True,
                       help="directory whose files go under releases/<version>/")
        s.add_argument("--manifest", type=Path, required=True)
        s.add_argument("--tauri", type=Path, required=True)
        if name == "upload":
            s.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    return {"scan": cmd_scan, "upload": cmd_upload, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
