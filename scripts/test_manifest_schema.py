#!/usr/bin/env python3
"""vori/manifest/validate.py — the bundle manifest schema v2 validator.

A schema's value is entirely in what it refuses (platform-independence
T3.1). Every check below either proves a valid manifest passes, or proves
one specific mutation is rejected and names the field responsible.

Run:  python3 scripts/test_manifest_schema.py
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.manifest.validate import ManifestError, load_manifest, validate_manifest  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


WINDOWS_MANIFEST = {
    "schema": 2,
    "version": "0.4.0",
    "target": "windows-x64",
    "hardware": {"arch": "x86_64", "min_os": "10.0.17763", "gpu": "optional:cuda12", "speaker_mode": True},
    "python": "3.12.13",
    "packages": [
        {"name": "torch", "version": "2.13.0+cpu", "sha256": sha("torch")},
        {"name": "ctranslate2", "version": "4.5.0", "sha256": sha("ctranslate2")},
    ],
    "implementations": {
        "stt": ["ct2"], "tts": ["kokoro_torch"], "vad": ["silero_torch", "silero_onnx"],
        "turn": ["smartturn_onnx"], "addressing": [], "fingerprint": ["resemblyzer"],
        "embedding": ["minilm_torch"],
    },
    "services": {
        "keep_awake": "windows", "autostart": "windows", "secrets": "windows",
        "file_lock": "windows", "mic_permission": "windows",
        "device_changes": "windows", "terminal": None,
    },
    "audio": {
        "implementations": ["wasapi_comms", "wasapi_apm"],
        "binaries": [{"path": "native/libwebrtc_apm.dll", "sha256": sha("libwebrtc_apm.dll"), "size": 1840112}],
        "cancellation": "shipped",
        "bypass": True,
    },
    "weights": [
        {"role": "stt", "backend": "ct2", "tier": "turbo",
         "url": "https://huggingface.co/vori-ai/whisper-large-v3-turbo-ct2-int8/resolve/abc123/model.bin",
         "sha256": sha("model.bin"), "size": 812345678},
    ],
    "licenses": [
        {"package": "torch", "license": "BSD-3-Clause"},
        {"package": "webrtc-audio-processing", "license": "BSD-3-Clause"},
    ],
    "accelerated": {"artefact": "vori-accel-windows-x64-0.4.0.zip", "size": 2300000000, "sha256": sha("accel")},
}


def mac_manifest() -> dict:
    m = copy.deepcopy(WINDOWS_MANIFEST)
    m["target"] = "macos-arm64"
    m["hardware"] = {"arch": "arm64", "min_os": "14.0", "speaker_mode": True}
    m["services"]["terminal"] = "darwin"
    m["audio"]["implementations"] = ["core_audio_aec_io"]
    m["audio"]["binaries"] = []
    m["accelerated"] = None
    return m


def v1_manifest() -> dict:
    """A plausible pre-platform-independence bundle manifest: no `schema`
    field at all (schema 1 never needed one to distinguish itself from
    anything), and none of v2's new sections."""
    return {
        "version": "0.3.1",
        "target": "macos-arm64",
        "python": "3.12.13",
        "packages": [{"name": "torch", "version": "2.13.0", "sha256": sha("torch")}],
    }


def valid() -> dict:
    return copy.deepcopy(WINDOWS_MANIFEST)


def expect_rejected(name: str, manifest: dict, expected_fragment: str) -> None:
    try:
        validate_manifest(manifest)
    except ManifestError as e:
        check(name, expected_fragment in str(e), f"got {e!r}")
    else:
        check(name, False, "validate_manifest did not raise")


def test_valid_manifests_pass() -> None:
    print("valid manifests validate")
    try:
        validate_manifest(valid())
        check("a v2 windows-x64 manifest validates", True)
    except ManifestError as e:
        check("a v2 windows-x64 manifest validates", False, str(e))

    try:
        validate_manifest(mac_manifest())
        check("a v2 macos-arm64 manifest (accelerated: null, empty audio.binaries) validates", True)
    except ManifestError as e:
        check("a v2 macos-arm64 manifest (accelerated: null, empty audio.binaries) validates", False, str(e))


def test_v1_rejected() -> None:
    print("v1 manifests are rejected, not upgraded")
    expect_rejected("a v1-shaped manifest (no schema field) is rejected", v1_manifest(), "schema: missing required field")

    old = v1_manifest()
    old["schema"] = 1
    expect_rejected("a manifest declaring schema: 1 is rejected", old, "schema")
    try:
        validate_manifest(old)
    except ManifestError as e:
        check("...naming the actual value seen", "1" in str(e))
    else:
        check("...naming the actual value seen", False)


def test_missing_required_field() -> None:
    print("missing required fields are named")
    for field in ("hardware", "packages", "implementations", "services", "audio", "weights", "licenses", "accelerated", "python", "version", "target"):
        m = valid()
        del m[field]
        expect_rejected(f"manifest missing top-level '{field}' is rejected", m, field)


def test_malformed_version() -> None:
    print("malformed version strings are rejected")
    for bad in ("1.0", "v1.0.0", "1.0.0.0", "latest", ""):
        m = valid()
        m["version"] = bad
        expect_rejected(f"version={bad!r} is rejected", m, "version")


def test_bad_sha256() -> None:
    print("wrong-length or non-hex sha256 values are rejected")
    m = valid()
    m["packages"][0]["sha256"] = "deadbeef"
    expect_rejected("a 8-char sha256 on packages[0] is rejected", m, "packages[0].sha256")

    m = valid()
    m["audio"]["binaries"][0]["sha256"] = "Z" * 64
    expect_rejected("a non-hex sha256 on audio.binaries[0] is rejected", m, "audio.binaries[0].sha256")

    m = valid()
    m["weights"][0]["sha256"] = "a" * 63
    expect_rejected("a 63-char sha256 on weights[0] is rejected", m, "weights[0].sha256")


def test_unknown_key_forbidden() -> None:
    print("unknown keys are forbidden and named")
    m = valid()
    m["unexpected_field"] = True
    expect_rejected("an unknown top-level key is rejected", m, "unexpected_field")

    m = valid()
    m["hardware"]["extra"] = "nope"
    expect_rejected("an unknown key under hardware is rejected", m, "hardware")

    m = valid()
    m["audio"]["binaries"][0]["mode"] = "unused"
    expect_rejected("an unknown key on an audio.binaries[] entry is rejected", m, "audio.binaries[0]")


def test_field_specific_rejections() -> None:
    print("field-specific value rejections")
    m = valid()
    m["target"] = "linux-arm64"
    expect_rejected("an unsupported target is rejected", m, "target")

    m = valid()
    m["hardware"]["speaker_mode"] = "yes"
    expect_rejected("hardware.speaker_mode as a string instead of bool is rejected", m, "hardware.speaker_mode")

    m = valid()
    m["hardware"]["gpu"] = "yes-please"
    expect_rejected("an unrecognised hardware.gpu value is rejected", m, "hardware.gpu")

    m = valid()
    m["python"] = "3.12"
    expect_rejected("a python version missing the patch component is rejected", m, "python")

    m = valid()
    del m["implementations"]["embedding"]
    expect_rejected("implementations missing the 'embedding' role is rejected", m, "embedding")

    m = valid()
    m["implementations"]["unknown_role"] = ["x"]
    expect_rejected("implementations with an unknown role key is rejected", m, "unknown_role")

    m = valid()
    m["services"]["unknown_service"] = "x"
    expect_rejected("services with an unknown service key is rejected", m, "unknown_service")

    m = valid()
    m["weights"][0]["url"] = "http://huggingface.co/vori-ai/model.bin"
    expect_rejected("a non-https weights[].url is rejected", m, "weights[0].url")

    m = valid()
    m["weights"][0]["role"] = "audio"
    expect_rejected("weights[].role of 'audio' is rejected (audio carries no weights)", m, "weights[0].role")

    m = valid()
    m["audio"]["binaries"][0]["size"] = -5
    expect_rejected("a negative audio.binaries[].size is rejected", m, "audio.binaries[0].size")

    m = valid()
    m["audio"]["binaries"][0]["size"] = 0
    expect_rejected("a zero audio.binaries[].size is rejected", m, "audio.binaries[0].size")

    m = valid()
    m["audio"]["cancellation"] = "maybe"
    expect_rejected("an unrecognised audio.cancellation value is rejected", m, "audio.cancellation")

    m = valid()
    m["packages"] = []
    expect_rejected("an empty packages[] array is rejected", m, "packages")

    m = valid()
    m["accelerated"]["artefact"] = "vori-accel-windows-x64-0.4.0.tar.gz"
    expect_rejected("an accelerated.artefact not ending in .zip is rejected", m, "accelerated.artefact")


def arm64_manifest() -> dict:
    m = mac_manifest()
    m["target"] = "windows-arm64"
    m["hardware"] = {"arch": "arm64", "min_os": "10.0.22000", "speaker_mode": True}
    m["services"]["terminal"] = "windows"
    m["audio"] = copy.deepcopy(WINDOWS_MANIFEST["audio"])
    return m


def test_windows_arm64_target() -> None:
    print("windows-arm64 is a target, and refuses to read as anything wider")
    m = arm64_manifest()
    try:
        validate_manifest(m)
        check("a v2 windows-arm64 manifest validates", True)
    except ManifestError as e:
        check("a v2 windows-arm64 manifest validates", False, str(e))
    m = arm64_manifest()
    m["hardware"]["arch"] = "x86_64"
    expect_rejected("windows-arm64 with hardware.arch x86_64 is rejected", m, "hardware.arch")
    m = arm64_manifest()
    m["accelerated"] = {"artefact": "vori-accel-windows-arm64-0.4.0.zip", "size": 100, "sha256": sha("x")}
    expect_rejected("accelerated present on windows-arm64 is rejected", m, "accelerated")


def test_accelerated_target_conditional() -> None:
    print("accelerated is conditional on target (design §4.4)")
    m = mac_manifest()
    m["accelerated"] = {"artefact": "vori-accel-macos-arm64-0.4.0.zip", "size": 100, "sha256": sha("x")}
    expect_rejected("accelerated present (non-null) on macos-arm64 is rejected", m, "accelerated")

    m = valid()
    m["accelerated"] = None
    expect_rejected("accelerated null on windows-x64 is rejected", m, "accelerated")


def test_audio_binaries_on_disk() -> None:
    print("audio.binaries[].sha256 is measured from the tree, never declared")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "native").mkdir()
        payload = b"pretend webrtc apm dll bytes"
        (root / "native" / "libwebrtc_apm.dll").write_bytes(payload)
        real_hash = hashlib.sha256(payload).hexdigest()

        m = valid()
        m["audio"]["binaries"][0] = {"path": "native/libwebrtc_apm.dll", "sha256": real_hash, "size": len(payload)}
        try:
            validate_manifest(m, root_dir=root)
            check("a manifest whose declared hash matches the file on disk validates", True)
        except ManifestError as e:
            check("a manifest whose declared hash matches the file on disk validates", False, str(e))

        m2 = valid()
        m2["audio"]["binaries"][0] = {"path": "native/libwebrtc_apm.dll", "sha256": sha("wrong"), "size": len(payload)}
        try:
            validate_manifest(m2, root_dir=root)
            check("a manifest whose declared hash does not match the file on disk is rejected", False, "did not raise")
        except ManifestError as e:
            check("a manifest whose declared hash does not match the file on disk is rejected", "audio.binaries[0].sha256" in str(e), str(e))

        m3 = valid()
        m3["audio"]["binaries"][0] = {"path": "native/does_not_exist.dll", "sha256": real_hash, "size": len(payload)}
        try:
            validate_manifest(m3, root_dir=root)
            check("a manifest pointing at a missing file is rejected", False, "did not raise")
        except ManifestError as e:
            check("a manifest pointing at a missing file is rejected", "audio.binaries[0]" in str(e) and "no file at" in str(e), str(e))


def test_load_manifest_from_disk() -> None:
    print("load_manifest reads, parses and validates a real file")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        payload = b"apm bytes"
        (root / "native").mkdir()
        (root / "native" / "libwebrtc_apm.dll").write_bytes(payload)

        m = valid()
        m["audio"]["binaries"][0] = {
            "path": "native/libwebrtc_apm.dll",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size": len(payload),
        }
        manifest_path = root / "manifest.json"
        manifest_path.write_text(json.dumps(m))

        loaded = load_manifest(manifest_path)
        check("load_manifest returns the parsed dict on a valid manifest", loaded["target"] == "windows-x64")

        manifest_path.write_text("{not json")
        try:
            load_manifest(manifest_path)
            check("load_manifest rejects malformed JSON", False, "did not raise")
        except ManifestError as e:
            check("load_manifest rejects malformed JSON", str(manifest_path) in str(e))

        missing = root / "does-not-exist.json"
        try:
            load_manifest(missing)
            check("load_manifest rejects a missing file", False, "did not raise")
        except ManifestError as e:
            check("load_manifest rejects a missing file", str(missing) in str(e))


def main() -> int:
    test_valid_manifests_pass()
    test_v1_rejected()
    test_missing_required_field()
    test_malformed_version()
    test_bad_sha256()
    test_unknown_key_forbidden()
    test_field_specific_rejections()
    test_windows_arm64_target()
    test_accelerated_target_conditional()
    test_audio_binaries_on_disk()
    test_load_manifest_from_disk()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
