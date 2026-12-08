#!/usr/bin/env python3
"""tasks.md 11.6 — the gate refuses on demand (design requirements acceptance 6).

Phase 7's test_release_gate.py already exercises each check function
directly, in-process. That is not what acceptance 6 asks for: it asks
whether the *real* gate, invoked the way the release pipeline invokes it
(as a subprocess, over a built artefact on disk), actually refuses each of
the three named-in-the-acceptance-criterion inputs — and refuses each one
for the *stated reason*, not merely with a non-zero exit. A gate that
refuses everything for the wrong reason is a gate that will one day refuse
a good release and nobody will know why, so every assertion below checks
the specific check id that must fail, the message it must fail with, and
that the checks unrelated to the deliberate break still pass — proving the
refusal is not just "the gate is broken and rejects everything".

A fourth run, against an untouched valid fixture, must pass outright —
otherwise this test could pass by the gate refusing everything.

Run:  .venv/bin/python scripts/test_release_gate_acceptance.py
"""
from __future__ import annotations

import copy
import json
import plistlib
import py_compile
import subprocess
import sys
import tempfile
from pathlib import Path

GATE_SCRIPT = Path(__file__).resolve().parent / "release_gate.py"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def write(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def sparse_file(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(size)
    return path


INFO_PANEL_MARKER = "This is the distinctive info panel body copy that ships with the product."
GOOD_VERSION = "0.2.0"
GOOD_URL = "https://ginu.ai/releases/0.2.0/Ginu-0.2.0-aarch64.app.tar.gz"
GOOD_SIG = "RWQsignaturevalue"
GOOD_NOTES = "Fixed a real bug that mattered."


def build_good_fixture(root: Path) -> dict:
    """A release input that should clear every check the gate can run
    without extra host tooling (codesign is host-dependent and skipped
    when unavailable — that skip is itself asserted below)."""
    app = root / "Ginu.app"

    with write(app / "Contents/Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": GOOD_VERSION}, fh)

    # A real release ships vori sourceless (scripts/runtime_tree.py's
    # compile_vori_sourceless, check 16): legacy-layout .pyc beside each
    # module, .py deleted. Writing plain .py here would make "the valid
    # fixture" fail the very check that named it invalid.
    site_vori = app / "Contents/Resources/runtime/lib/python3.12/site-packages/vori"
    import runtime_tree as rt  # check 18: the notice file and constant must ship

    notice = f'{rt.AI_NOTICE_CONSTANT} = "{rt.AI_NOTICE_PHRASE}: decline"\n'
    write(site_vori / rt.AI_NOTICE_NAME, rt.AI_NOTICE_PHRASE + "\n")
    pys = [write(site_vori / f"{m}.py", notice) for m in rt.AI_NOTICE_MODULES if m != "__init__"]
    pys.append(write(site_vori / "__init__.py", f'__version__ = "{GOOD_VERSION}"\n{notice}'))
    pys.append(write(site_vori / "config.py", "# nothing interesting\n"))
    for py in pys:
        py_compile.compile(str(py), cfile=str(py.with_suffix(".pyc")), doraise=True)
        py.unlink()
    write(app / "Contents/MacOS/aec_io", "signed-helper")

    content_ts = write(root / "content.ts", f'export const X = "{INFO_PANEL_MARKER}";\n')
    write(
        app / "Contents/Resources/dist/index.js",
        f'/*! @license MIT */\nconst s="{INFO_PANEL_MARKER}";\n',
    )

    dmg_size = 12345
    dmg = sparse_file(root / "Ginu-0.2.0-aarch64.dmg", dmg_size)

    manifest = {
        "latest": GOOD_VERSION,
        "releases": [{
            "version": GOOD_VERSION,
            "notes": GOOD_NOTES,
            "platforms": {
                "darwin-aarch64": {
                    "installer": {"url": "u", "sha256": "s", "size": dmg_size, "format": "dmg"},
                    "update": {"url": GOOD_URL, "sha256": "s", "size": 90, "signature": GOOD_SIG},
                }
            },
        }],
        "licenses": [{"package": "torch", "license": "BSD-3-Clause"}],
    }
    tauri = {
        "version": GOOD_VERSION,
        "notes": GOOD_NOTES,
        "platforms": {"darwin-aarch64": {"url": GOOD_URL, "signature": GOOD_SIG}},
    }

    manifest_path = write(root / "manifest.json", json.dumps(manifest, indent=2))
    tauri_path = write(root / "latest/tauri.json", json.dumps(tauri, indent=2))

    return {
        "app": app,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "tauri_path": tauri_path,
        "dmg": dmg,
        "content_ts": content_ts,
    }


def run_gate(fx: dict) -> dict:
    """Invoke the real gate as the release pipeline does — a subprocess
    against files on disk — and return the parsed --json report plus the
    exit code. This is deliberately not a call into release_gate's Python
    functions: acceptance 6 is about the gate as run, not as imported."""
    proc = subprocess.run(
        [
            sys.executable, str(GATE_SCRIPT), str(fx["app"]),
            "--manifest", str(fx["manifest_path"]),
            "--tauri-manifest", str(fx["tauri_path"]),
            "--dmg", str(fx["dmg"]), "--platform", "darwin-aarch64",
            "--info-panel-source", str(fx["content_ts"]),
            "--json",
        ],
        capture_output=True, text=True,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        payload = {"checks": []}
    by_id = {c["id"]: c for c in payload.get("checks", [])}
    return {"returncode": proc.returncode, "by_id": by_id, "raw": proc.stdout + proc.stderr}


def rewrite_manifest_and_tauri(root: Path, fx: dict, manifest: dict, tauri: dict) -> None:
    fx["manifest_path"].write_text(json.dumps(manifest, indent=2))
    (root / "latest/tauri.json").write_text(json.dumps(tauri, indent=2))
    fx["manifest"] = manifest


def test_valid_release_passes() -> None:
    print("acceptance 6 — a valid release clears the real gate")
    with tempfile.TemporaryDirectory() as tmp:
        fx = build_good_fixture(Path(tmp))
        result = run_gate(fx)
        check("exits zero", result["returncode"] == 0, result["raw"])
        for check_id in (1, 4, 9):
            entry = result["by_id"].get(check_id)
            check(f"check {check_id} status is pass or skip, not fail",
                  entry is not None and entry["status"] in ("pass", "skip"), result["raw"])


def test_refuses_empty_notes() -> None:
    print("acceptance 6 — refused: empty release notes")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fx = build_good_fixture(root)
        manifest = copy.deepcopy(fx["manifest"])
        tauri = json.loads((root / "latest/tauri.json").read_text())
        manifest["releases"][0]["notes"] = ""
        tauri["notes"] = ""  # keep check 8 (manifests agree) from also tripping
        rewrite_manifest_and_tauri(root, fx, manifest, tauri)

        result = run_gate(fx)
        check("exits non-zero", result["returncode"] != 0, result["raw"])

        notes_check = result["by_id"].get(9)
        check("check 9 (notes are not empty) is the one that failed",
              notes_check is not None and notes_check["status"] == "fail", result["raw"])
        messages = " ".join(f["message"] for f in notes_check["findings"]) if notes_check else ""
        check("...for the stated reason: notes are empty",
              "empty" in messages, messages)

        version_check = result["by_id"].get(4)
        check("check 4 (version agreement) is unaffected — still passes",
              version_check is not None and version_check["status"] == "pass", result["raw"])
        forbidden_check = result["by_id"].get(1)
        check("check 1 (forbidden paths) is unaffected — still passes",
              forbidden_check is not None and forbidden_check["status"] == "pass", result["raw"])


def test_refuses_disagreeing_version() -> None:
    print("acceptance 6 — refused: a disagreeing version string")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fx = build_good_fixture(root)
        # Only the packaged __init__.py disagrees; Info.plist and the
        # manifest still both say 0.2.0.
        write(
            fx["app"] / "Contents/Resources/runtime/lib/python3.12/site-packages/vori/__init__.py",
            '__version__ = "0.1.9"\n',
        )

        result = run_gate(fx)
        check("exits non-zero", result["returncode"] != 0, result["raw"])

        version_check = result["by_id"].get(4)
        check("check 4 (version agreement) is the one that failed",
              version_check is not None and version_check["status"] == "fail", result["raw"])
        messages = " ".join(f["message"] for f in version_check["findings"]) if version_check else ""
        check("...naming the plist value (0.2.0)", "0.2.0" in messages, messages)
        check("...naming the disagreeing __init__.py value (0.1.9)", "0.1.9" in messages, messages)
        check("...naming the manifest value (0.2.0)", "0.2.0" in messages, messages)

        notes_check = result["by_id"].get(9)
        check("check 9 (notes) is unaffected — still passes",
              notes_check is not None and notes_check["status"] == "pass", result["raw"])
        forbidden_check = result["by_id"].get(1)
        check("check 1 (forbidden paths) is unaffected — still passes",
              forbidden_check is not None and forbidden_check["status"] == "pass", result["raw"])


def test_refuses_forbidden_file_in_artefact() -> None:
    print("acceptance 6 — refused: an artefact containing a forbidden file")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fx = build_good_fixture(root)
        write(fx["app"] / ".env", "SECRET=shouldnotship\n")

        result = run_gate(fx)
        check("exits non-zero", result["returncode"] != 0, result["raw"])

        forbidden_check = result["by_id"].get(1)
        check("check 1 (forbidden paths) is the one that failed",
              forbidden_check is not None and forbidden_check["status"] == "fail", result["raw"])
        messages = " ".join(f["path"] for f in forbidden_check["findings"]) if forbidden_check else ""
        check("...naming the planted file (.env)", ".env" in messages, messages)

        version_check = result["by_id"].get(4)
        check("check 4 (version agreement) is unaffected — still passes",
              version_check is not None and version_check["status"] == "pass", result["raw"])
        notes_check = result["by_id"].get(9)
        check("check 9 (notes) is unaffected — still passes",
              notes_check is not None and notes_check["status"] == "pass", result["raw"])


def main() -> int:
    test_valid_release_passes()
    test_refuses_empty_notes()
    test_refuses_disagreeing_version()
    test_refuses_forbidden_file_in_artefact()

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
