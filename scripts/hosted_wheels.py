#!/usr/bin/env python3
"""hosted_wheels.py — wheels vori builds itself and hosts beside the tree.

Some win_arm64 dependencies (blis, pywhispercpp, cryptography) publish no
wheel, so `.github/workflows/windows-arm64-wheels.yml` builds them from
sdist on a `windows-11-arm` runner. The wheels are binaries: they never go
in git. They live in `build/wheels/win_arm64/` (ignored, like the rest of
`build/`), and are handed to `uv pip install --find-links`.

What *is* tracked is the manifest, `scripts/hosted_wheels_win_arm64.json`:
every wheel filename with its SHA-256 and size. It is the same kind of
pin as `runtime.lock` — the hash is taken from a wheel someone has looked
at, committed deliberately, and everything downstream refuses on a
difference. `verify` is called by `runtime_tree.install` before uv runs,
so a swapped, truncated, unlisted or missing wheel stops the build in
words instead of shipping.

Workflow, by hand:

    1. Run the workflow; download its `windows-arm64-wheels` artifact.
       It carries the wheels and a `candidate-manifest.json` (an
       observation, not a pin).
    2. python3 scripts/hosted_wheels.py record --from <artifact dir>
       writes those hashes into the tracked manifest. Read the diff.
       Commit it.
    3. python3 scripts/hosted_wheels.py place --from <artifact dir>
       checks the artifact against the *committed* manifest and copies it
       into build/wheels/win_arm64/. Nothing is copied on a mismatch.
    4. python3 scripts/hosted_wheels.py verify   (also run by every build)

Run tests:  python3 scripts/test_hosted_wheels.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = Path(__file__).resolve().parent / "hosted_wheels_win_arm64.json"
DEFAULT_DIR = REPO_ROOT / "build" / "wheels" / "win_arm64"

HOW = ("Re-run the workflow, inspect the wheels, then "
       "`python3 scripts/hosted_wheels.py record --from <dir>` and commit the manifest.")


class WheelError(RuntimeError):
    """A hosted wheel does not match what the manifest pins."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict[str, dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        wheels = data["wheels"]
    except FileNotFoundError:
        raise WheelError(f"{path.name} is missing — the manifest is the pin, "
                         f"a wheel directory without one is unverifiable.") from None
    except (ValueError, KeyError, TypeError):
        raise WheelError(f"{path.name} is not a wheel manifest "
                         f"(expected an object with a 'wheels' map).") from None
    for name, entry in wheels.items():
        if (name != Path(name).name or not name.endswith(".whl")
                or not isinstance(entry, dict)
                or len(str(entry.get("sha256", ""))) != 64):
            raise WheelError(f"{path.name}: malformed entry {name!r} — "
                             f"want a bare .whl filename with a 64-hex sha256.")
    return wheels


def problems(wheel_dir: Path, wheels: dict[str, dict]) -> list[str]:
    """Every way `wheel_dir` disagrees with the manifest. Empty means it agrees."""
    found = {p.name: p for p in wheel_dir.glob("*.whl")} if wheel_dir.is_dir() else {}
    out = []
    for name, entry in sorted(wheels.items()):
        path = found.get(name)
        if path is None:
            out.append(f"{name}: pinned but not in {wheel_dir}")
            continue
        actual = sha256_file(path)
        if actual != entry["sha256"].lower():
            out.append(f"{name}: sha256 is {actual}, the manifest pins {entry['sha256']}")
        elif "size" in entry and path.stat().st_size != entry["size"]:
            out.append(f"{name}: size is {path.stat().st_size}, the manifest pins {entry['size']}")
    for name in sorted(found.keys() - wheels.keys()):
        out.append(f"{name}: in {wheel_dir} but not in the manifest — pip would "
                   f"happily prefer it")
    return out


def verify(wheel_dir: Path, manifest: Path = DEFAULT_MANIFEST) -> int:
    """Refuse unless `wheel_dir` holds exactly the pinned wheels. Returns the count."""
    wheels = load_manifest(manifest)
    bad = problems(wheel_dir, wheels)
    if bad:
        raise WheelError(
            f"hosted wheels in {wheel_dir} do not match {manifest.name}:\n  "
            + "\n  ".join(bad) + f"\n{HOW}")
    return len(wheels)


def observe(src: Path) -> dict[str, dict]:
    return {p.name: {"sha256": sha256_file(p), "size": p.stat().st_size}
            for p in sorted(src.glob("*.whl"))}


def write_manifest(path: Path, wheels: dict[str, dict], header: list[str] | None = None) -> None:
    keep = {}
    if path.exists():
        keep = {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items()
                if k != "wheels"}
    if header is not None:
        keep["_"] = header
    path.write_text(json.dumps({**keep, "wheels": wheels}, indent=2) + "\n", encoding="utf-8")


def place(src: Path, dest: Path, manifest: Path = DEFAULT_MANIFEST) -> int:
    """Copy an artifact into `dest` — only if it matches the committed manifest."""
    bad = problems(src, load_manifest(manifest))
    if bad:
        raise WheelError(f"{src} does not match {manifest.name}; nothing copied:\n  "
                         + "\n  ".join(bad) + f"\n{HOW}")
    dest.mkdir(parents=True, exist_ok=True)
    for stale in dest.glob("*.whl"):
        stale.unlink()
    for wheel in src.glob("*.whl"):
        shutil.copy2(wheel, dest / wheel.name)
    return verify(dest, manifest)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=("verify", "place", "record", "observe"))
    ap.add_argument("--from", dest="src", type=Path)
    ap.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--out", type=Path, help="observe: where to write the candidate manifest")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "verify":
            print(f"{verify(args.dir, args.manifest)} hosted wheel(s) match {args.manifest.name}")
        elif args.cmd == "place":
            if not args.src:
                ap.error("place needs --from")
            print(f"placed {place(args.src, args.dir, args.manifest)} wheel(s) in {args.dir}")
        else:
            if not args.src:
                ap.error(f"{args.cmd} needs --from")
            wheels = observe(args.src)
            if not wheels:
                raise WheelError(f"no .whl files in {args.src}")
            if args.cmd == "observe":
                write_manifest(args.out or args.src / "candidate-manifest.json", wheels,
                               ["Observed, not pinned. Adopt with hosted_wheels.py record."])
            else:
                write_manifest(args.manifest, wheels)
            for name, e in wheels.items():
                print(f"{e['sha256']}  {name}")
    except WheelError as exc:
        print(f"refused:\n{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
