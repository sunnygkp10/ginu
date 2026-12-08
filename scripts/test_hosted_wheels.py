#!/usr/bin/env python3
"""Hosted wheels (winarm64 B3): a wheel that differs from the manifest is refused.

- verify passes on exactly the pinned set, and refuses on a changed hash, a
  changed size, an unlisted extra wheel, a missing wheel and a bad manifest;
- runtime_tree.install refuses *before* uv runs, and puts --find-links on
  the deps install only for a target that hosts wheels;
- place copies nothing when the artifact does not match the manifest;
- the committed manifest is well-formed.

Run:  python3 scripts/test_hosted_wheels.py
"""
from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hosted_wheels as hw  # noqa: E402
import runtime_tree as rt  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refuses(fn, *needles: str) -> bool:
    try:
        fn()
    except (hw.WheelError, rt.TreeError) as exc:
        return all(n in str(exc) for n in needles)
    return False


def fixture(td: Path) -> tuple[Path, Path]:
    d = td / "build" / "wheels" / "win_arm64"
    d.mkdir(parents=True)
    (d / "blis-1.3.3-cp312-cp312-win_arm64.whl").write_bytes(b"blis wheel bytes")
    (d / "cryptography-50.0.0-cp312-cp312-win_arm64.whl").write_bytes(b"crypto wheel bytes")
    manifest = td / "scripts" / "m.json"
    manifest.parent.mkdir()
    hw.write_manifest(manifest, hw.observe(d))
    return d, manifest


def test_verify():
    print("verify pins the directory exactly")
    with tempfile.TemporaryDirectory() as t:
        d, m = fixture(Path(t))
        check("the pinned set passes", hw.verify(d, m) == 2)
        blis = d / "blis-1.3.3-cp312-cp312-win_arm64.whl"

        blis.write_bytes(b"blis wheel bytez")  # same size, different hash
        check("a changed hash is refused, naming the wheel",
              refuses(lambda: hw.verify(d, m), "blis-1.3.3", "sha256"))
        blis.write_bytes(b"blis wheel bytes")
        check("…and restoring it passes again", hw.verify(d, m) == 2)

        extra = d / "soxr-1.1.0-cp312-cp312-win_arm64.whl"
        extra.write_bytes(b"x")
        check("an unlisted extra wheel is refused",
              refuses(lambda: hw.verify(d, m), "soxr", "not in the manifest"))
        extra.unlink()

        blis.unlink()
        check("a missing pinned wheel is refused",
              refuses(lambda: hw.verify(d, m), "blis", "not in"))
        blis.write_bytes(b"blis wheel bytes")

        raw = json.loads(m.read_text())
        raw["wheels"]["blis-1.3.3-cp312-cp312-win_arm64.whl"]["size"] += 1
        m.write_text(json.dumps(raw))
        check("a size that differs is refused", refuses(lambda: hw.verify(d, m), "size"))

        check("an absent directory is refused when wheels are pinned",
              refuses(lambda: hw.verify(d / "nope", m), "not in"))
        m.write_text("{}")
        check("a manifest with no 'wheels' map is refused", refuses(lambda: hw.verify(d, m), "not a wheel manifest"))
        m.write_text(json.dumps({"wheels": {"../evil.whl": {"sha256": "0" * 64}}}))
        check("a path-shaped manifest key is refused", refuses(lambda: hw.verify(d, m), "malformed"))


def test_install_refuses_before_uv():
    print("runtime_tree.install refuses before uv runs")
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t)
        d, m = fixture(repo)
        target = dataclasses.replace(rt.TARGETS["windows"], wheel_dir="build/wheels/win_arm64",
                                     wheel_manifest="scripts/m.json")
        pin = rt.load_pin(rt.TARGETS["windows"])
        calls: list = []
        run = lambda argv, **kw: calls.append(argv)  # noqa: E731
        rt.install(target, pin, repo / "runtime", run, repo)
        check("matching wheels: both installs run", len(calls) == 2)
        deps = calls[0]
        check("…--find-links points at the hosted dir, on the deps install only",
              deps[deps.index("--find-links") + 1] == str(repo / "build/wheels/win_arm64")
              and "--find-links" not in calls[1])

        calls.clear()
        (d / "blis-1.3.3-cp312-cp312-win_arm64.whl").write_bytes(b"tampered")
        check("a changed wheel: TreeError", refuses(lambda: rt.install(target, pin, repo / "runtime", run, repo), "blis"))
        check("…and uv was never invoked", calls == [])

    plain = rt.install_commands(rt.TARGETS["windows"], rt.load_pin(rt.TARGETS["windows"]),
                                Path("/r"), rt.REPO_ROOT)[0]
    check("a target with no hosted wheels gets no --find-links", "--find-links" not in plain)


def test_place():
    print("place copies only what the committed manifest allows")
    with tempfile.TemporaryDirectory() as t:
        td = Path(t)
        src, m = fixture(td)
        dest = td / "out"
        check("a matching artifact is placed", hw.place(src, dest, m) == 2 and len(list(dest.glob("*.whl"))) == 2)
        (src / "blis-1.3.3-cp312-cp312-win_arm64.whl").write_bytes(b"other")
        dest2 = td / "out2"
        check("a mismatched artifact is refused", refuses(lambda: hw.place(src, dest2, m), "nothing copied"))
        check("…and nothing was copied", not dest2.exists())


def test_committed_manifest():
    print("the committed manifest")
    wheels = hw.load_manifest()
    check("loads and is well-formed", isinstance(wheels, dict))
    check("the CLI verifies an empty manifest against an absent dir",
          hw.main(["verify", "--dir", "/nonexistent-vori-wheels"]) == (0 if not wheels else 1))


def main() -> int:
    test_verify()
    test_install_refuses_before_uv()
    test_place()
    test_committed_manifest()
    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
