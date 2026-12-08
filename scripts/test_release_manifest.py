#!/usr/bin/env python3
"""release_manifest.py — one structure, two files (tasks.md 8.15).

The load-bearing claims, each with a test:

- both manifests come from one entry, so the gate's check 8 passes on
  whatever this module emits — proven by running the real gate over a real
  pair, not by comparing the fields by hand a second time here;
- `unavailable` is populated for every platform this release does not
  carry, so the website's "Mac only for now" is data (acceptance 8);
- a six-release history leaves exactly five with live binaries and flips
  the sixth, keeping its notes (FR-14 + FR-24).

Run:  python3 scripts/test_release_manifest.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_gate as gate  # noqa: E402
import release_manifest as rm  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


NOTES = ("### Fixed\n\n- The microphone no longer stays open after you close "
         "the window.\n\nNothing to do — your settings are untouched.")


def mac(version: str) -> dict[str, rm.Platform]:
    prefix = rm.release_prefix(version)
    return {"darwin-aarch64": rm.Platform(
        min_os="14.0",
        installer=rm.Installer(
            url=f"{prefix}/Ginu-{version}-aarch64.dmg",
            sha256="9f2c" + "0" * 60, size=812739481, format="dmg"),
        update=rm.Update(
            url=f"{prefix}/Ginu-{version}-aarch64.app.tar.gz",
            sha256="1ab7" + "0" * 60, size=806115220,
            signature="untrusted comment: signature from tauri secret key\nRWQabc"),
    )}


# ---------------------------------------------------------------------------


def test_shape():
    print("the manifest's shape (§3.1)")
    manifest, tauri, pruned = rm.build("0.2.0", NOTES, mac("0.2.0"))
    check("schema and channel are present", manifest["schema"] == 1 and manifest["channel"] == "stable")
    check("latest is the version just built", manifest["latest"] == "0.2.0")
    check("nothing is pruned on a first release", pruned == [], str(pruned))

    entry = manifest["releases"][0]
    for field in ("version", "pub_date", "retained", "notes", "notes_url",
                  "checksums_url", "checksums_sig_url", "platforms", "unavailable"):
        check(f"releases[].{field} exists", field in entry, str(sorted(entry)))
    check("pub_date is RFC 3339 UTC", entry["pub_date"].endswith("Z") and "T" in entry["pub_date"],
          entry["pub_date"])
    check("notes are the lifted bytes, unchanged", entry["notes"] == NOTES)
    check("manifest URLs are site-relative (§3.2)",
          entry["notes_url"].startswith("/releases/")
          and entry["platforms"]["darwin-aarch64"]["installer"]["url"].startswith("/releases/"),
          json.dumps(entry["platforms"]))
    check("installer carries size and sha256 (FR-23)",
          entry["platforms"]["darwin-aarch64"]["installer"]["size"] == 812739481
          and entry["platforms"]["darwin-aarch64"]["installer"]["sha256"].startswith("9f2c"))
    check("update carries its minisign signature (FR-19)",
          "RWQ" in entry["platforms"]["darwin-aarch64"]["update"]["signature"])
    check("min_os is stated (FR-23)", entry["platforms"]["darwin-aarch64"]["min_os"] == "14.0")

    check("tauri.json's URL is absolute — the updater cannot resolve a relative one",
          tauri["platforms"]["darwin-aarch64"]["url"]
          == "https://ginu.ai/releases/0.2.0/Ginu-0.2.0-aarch64.app.tar.gz",
          tauri["platforms"]["darwin-aarch64"]["url"])
    check("...and the notes are byte-identical to the other manifest's",
          tauri["notes"] == entry["notes"])
    check("...and the pub_date too", tauri["pub_date"] == entry["pub_date"])


def test_unavailable_is_data():
    print("absent platforms are data, not a hard-coded string (acceptance 8)")
    manifest, _, _ = rm.build("0.2.0", NOTES, mac("0.2.0"))
    entry = manifest["releases"][0]
    check("every platform not carried gets a sentence",
          set(entry["unavailable"]) == {"darwin-x86_64", "windows-x86_64", "windows-aarch64",
                                          "linux-x86_64"},
          str(sorted(entry["unavailable"])))
    check("the carried platform is not in unavailable",
          "darwin-aarch64" not in entry["unavailable"])
    kind = rm.PLATFORM_KINDS["windows-aarch64"]
    check("windows-aarch64 is a known platform: nsis, installer is the update, Windows 11 floor",
          "windows-aarch64" in rm.KNOWN_PLATFORMS and kind.installer_is_update
          and kind.installer_format == "nsis" and kind.min_os == "10.0.22000", str(kind))
    check("...and built: the arm64 lane has shipped, so it can merge", kind.built)
    check("the sentences are the design's words",
          entry["unavailable"]["windows-x86_64"].startswith("Windows is not available yet"),
          entry["unavailable"]["windows-x86_64"])

    # Platform-independence lands Windows by adding a key. Nothing else moves.
    platforms = mac("0.2.0")
    platforms["windows-x86_64"] = rm.Platform(
        min_os="10", installer=rm.Installer(url="/releases/0.2.0/Ginu-0.2.0-x86_64-setup.exe",
                                            sha256="aa" * 32, size=700_000_000, format="exe"),
        update=rm.Update(url="/releases/0.2.0/Ginu-0.2.0-x86_64-setup.exe",
                         sha256="aa" * 32, size=700_000_000, signature="RWQwin"))
    manifest, tauri, _ = rm.build("0.2.0", NOTES, platforms)
    entry = manifest["releases"][0]
    check("adding a platform removes it from unavailable with no code change",
          "windows-x86_64" not in entry["unavailable"] and "windows-x86_64" in entry["platforms"])
    check("...and it reaches tauri.json too", "windows-x86_64" in tauri["platforms"])


def test_retention():
    print("retention: five live, the sixth keeps its words (FR-14, FR-24)")
    manifest = None
    for i in range(1, 7):
        version = f"0.{i}.0"
        previous = manifest
        manifest, _, pruned = rm.build(version, f"Notes for {version}.", mac(version),
                                       previous=previous)
        if i <= 5:
            check(f"{version}: nothing pruned yet", pruned == [], str(pruned))

    check("the sixth release prunes exactly one version", pruned == ["0.1.0"], str(pruned))
    releases = manifest["releases"]
    check("every version is still in the array (FR-14)",
          [r["version"] for r in releases] == ["0.6.0", "0.5.0", "0.4.0", "0.3.0", "0.2.0", "0.1.0"],
          str([r["version"] for r in releases]))
    live = [r for r in releases if r["retained"]]
    check("exactly five have live binaries", len(live) == 5, str([r["version"] for r in live]))
    check("...and they are the five newest",
          [r["version"] for r in live] == ["0.6.0", "0.5.0", "0.4.0", "0.3.0", "0.2.0"])

    oldest = releases[-1]
    check("the pruned entry is flipped, not deleted", oldest["retained"] is False)
    check("...keeps its notes, which is what a user who skipped four versions reads",
          oldest["notes"] == "Notes for 0.1.0.")
    check("...keeps notes_url, which is never deleted from the bucket",
          oldest["notes_url"] == "/releases/0.1.0/notes.md")
    check("...and drops every URL that is about to 404",
          "platforms" not in oldest and "checksums_url" not in oldest,
          str(sorted(oldest)))

    manifest7, _, pruned7 = rm.build("0.7.0", "Notes for 0.7.0.", mac("0.7.0"), previous=manifest)
    check("a seventh release prunes exactly one more", pruned7 == ["0.2.0"], str(pruned7))
    check("...and does not re-prune the already-flipped one",
          len([r for r in manifest7["releases"] if not r["retained"]]) == 2)


def test_refusals():
    print("what the builder refuses")
    for label, fn in (
        ("a release with no platform", lambda: rm.build("0.2.0", NOTES, {})),
        ("a release with empty notes", lambda: rm.build("0.2.0", "   \n", mac("0.2.0"))),
    ):
        try:
            fn()
            check(label, False, "did not refuse")
        except rm.ManifestError as exc:
            check(label, True)
            check(f"...{label}: names the version", "0.2.0" in str(exc), str(exc))

    manifest, _, _ = rm.build("0.2.0", NOTES, mac("0.2.0"))
    try:
        rm.build("0.2.0", NOTES, mac("0.2.0"), previous=manifest)
        check("re-publishing a live version", False, "did not refuse")
    except rm.ManifestError as exc:
        check("re-publishing a live version refuses", "never re-published" in str(exc), str(exc))


def test_the_gate_agrees():
    print("the gate's check 8 passes on what this module emits")
    manifest, tauri, _ = rm.build("0.2.0", NOTES, mac("0.2.0"))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mpath = tmp / "manifest.json"
        tpath = tmp / "tauri.json"
        mpath.write_text(json.dumps(manifest, indent=2))
        tpath.write_text(json.dumps(tauri, indent=2))
        app = tmp / "Ginu.app"
        app.mkdir()
        ctx = gate.GateContext(
            app_path=app, manifest_path=mpath, manifest=manifest,
            tauri_manifest_path=tpath, dmg_path=None, platform="darwin-aarch64",
            info_panel_source=tmp / "content.ts")

        r = gate.check_manifests_agree(ctx)
        check("check 8 passes on a correctly-built pair", r.status == "pass",
              "\n".join(f.render() for f in r.findings))
        r = gate.check_notes_not_empty(ctx)
        check("check 9 passes on real notes", r.status == "pass",
              "\n".join(f.render() for f in r.findings))

        # And the drift it exists to catch is still caught.
        drifted = json.loads(tpath.read_text())
        drifted["signature"] = "RWQtampered"
        drifted["platforms"]["darwin-aarch64"]["signature"] = "RWQtampered"
        tpath.write_text(json.dumps(drifted))
        r = gate.check_manifests_agree(ctx)
        check("a diverging signature still fails check 8", r.status == "fail")
        check("...naming the field", "signature" in "\n".join(f.render() for f in r.findings))

        drifted["platforms"]["darwin-aarch64"]["url"] = "https://elsewhere.example/x.tar.gz"
        tpath.write_text(json.dumps(drifted))
        r = gate.check_manifests_agree(ctx)
        check("a diverging url still fails check 8",
              "url differs" in "\n".join(f.render() for f in r.findings))


def main() -> int:
    test_shape()
    test_unavailable_is_data()
    test_retention()
    test_refusals()
    test_the_gate_agrees()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
