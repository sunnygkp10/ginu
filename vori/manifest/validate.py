"""The bundle manifest schema (v2) validator — platform-independence T3.1.

Design: platform-independence/design.md §5. One `manifest.json` per target,
written by the release build job at `<runtime>/manifest.json`, describing
what shipped (packages, audio binaries, weights, licences) and how to
verify it. `vori/manifest/schema.json` in this directory is the same shape
written as JSON Schema, for external tooling and as documentation; this
module is what actually runs. The two are kept in sync by hand — a
jsonschema-library validator was rejected here because its errors report a
JSON Pointer into the failing branch of a `oneOf`/`anyOf`, not the specific
field and problem a build failure needs to name at a glance, and this
manifest is small and stable enough that hand-rolling the check is cheaper
than post-processing jsonschema's `ValidationError` tree into the same
thing.

**v1 manifests are rejected, not upgraded, not read with defaults.**
`manifest.json` is written fresh by the release pipeline on every build
from the same commit as this validator — nothing in the product reads a
manifest older than the code that produced it, so there is no compatibility
surface an upgrade path would be buying anything against. `schema` is
checked first, before any other field, so a v1 manifest fails immediately
and by name rather than wherever its shape happens to first disagree with
v2's.

Every check below fails fast on the first problem found, in a fixed order
(schema, then required-keys-present, then no-unknown-keys, then each field
in the order it appears in the manifest). One `ManifestError` per call,
always naming the offending field path and what is wrong with it — a
validator that only ever says "invalid manifest" has not told a build
failure anything it didn't already know.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
_PYVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_GPU_RE = re.compile(r"^(none|optional:[a-z0-9_]+)$")

TARGETS = ("macos-arm64", "windows-x64", "windows-arm64", "linux-x64")
ROLES = ("stt", "tts", "vad", "turn", "addressing", "fingerprint", "embedding")
SERVICES = (
    "keep_awake", "autostart", "secrets", "file_lock",
    "mic_permission", "device_changes", "terminal",
)
TOP_LEVEL_KEYS = (
    "schema", "version", "target", "hardware", "python", "packages",
    "implementations", "services", "audio", "weights", "licenses",
    "accelerated",
)


class ManifestError(ValueError):
    """A manifest is invalid, and exactly why. Always `field: problem`."""


def _fail(field: str, problem: str) -> None:
    raise ManifestError(f"{field}: {problem}")


def _require_keys(obj: Any, required: tuple, path: str) -> None:
    if not isinstance(obj, dict):
        _fail(path, f"must be an object, got {type(obj).__name__}")
    for key in required:
        if key not in obj:
            _fail(path, f"missing required field {key!r}")


def _forbid_unknown(obj: dict, allowed: tuple, path: str) -> None:
    unknown = sorted(set(obj) - set(allowed))
    if unknown:
        _fail(path, f"unknown field(s) {unknown!r} — not part of schema 2")


def _string(value: Any, field: str, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        _fail(field, f"must be a string, got {type(value).__name__}")
    if not allow_empty and value == "":
        _fail(field, "must not be empty")


def _sha256(value: Any, field: str) -> None:
    _string(value, field)
    if not _SHA256_RE.match(value):
        _fail(field, f"must be 64 lowercase hex characters, got {value!r}")


def _positive_int(value: Any, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(field, f"must be an integer, got {type(value).__name__}")
    if value <= 0:
        _fail(field, f"must be a positive integer, got {value}")


def _bool(value: Any, field: str) -> None:
    if not isinstance(value, bool):
        _fail(field, f"must be a boolean, got {type(value).__name__}")


def _enum(value: Any, allowed: tuple, field: str) -> None:
    if value not in allowed:
        _fail(field, f"must be one of {allowed!r}, got {value!r}")


def _list_of(value: Any, field: str, *, min_items: int = 0) -> list:
    if not isinstance(value, list):
        _fail(field, f"must be an array, got {type(value).__name__}")
    if len(value) < min_items:
        _fail(field, f"must have at least {min_items} item(s), got {len(value)}")
    return value


def _validate_hardware(hardware: Any, target: Any) -> None:
    _require_keys(hardware, ("arch", "min_os", "speaker_mode"), "hardware")
    _forbid_unknown(hardware, ("arch", "min_os", "gpu", "speaker_mode"), "hardware")
    _enum(hardware["arch"], ("arm64", "x86_64"), "hardware.arch")
    _string(hardware["min_os"], "hardware.min_os")
    _bool(hardware["speaker_mode"], "hardware.speaker_mode")
    if "gpu" in hardware:
        _string(hardware["gpu"], "hardware.gpu")
        if not _GPU_RE.match(hardware["gpu"]):
            _fail("hardware.gpu", f"must match 'none' or 'optional:<label>', got {hardware['gpu']!r}")
    if target == "macos-arm64" and hardware["arch"] != "arm64":
        _fail("hardware.arch", f"target macos-arm64 requires arch 'arm64', got {hardware['arch']!r}")
    if target == "windows-arm64" and hardware["arch"] != "arm64":
        _fail("hardware.arch", f"target windows-arm64 requires arch 'arm64', got {hardware['arch']!r}")


def _validate_packages(packages: Any) -> None:
    items = _list_of(packages, "packages", min_items=1)
    for i, pkg in enumerate(items):
        path = f"packages[{i}]"
        _require_keys(pkg, ("name", "version", "sha256"), path)
        _forbid_unknown(pkg, ("name", "version", "sha256"), path)
        _string(pkg["name"], f"{path}.name")
        _string(pkg["version"], f"{path}.version")
        _sha256(pkg["sha256"], f"{path}.sha256")


def _validate_implementations(implementations: Any) -> None:
    _require_keys(implementations, ROLES, "implementations")
    _forbid_unknown(implementations, ROLES, "implementations")
    for role in ROLES:
        field = f"implementations.{role}"
        backends = _list_of(implementations[role], field)
        for i, backend in enumerate(backends):
            _string(backend, f"{field}[{i}]")


def _validate_services(services: Any) -> None:
    _require_keys(services, SERVICES, "services")
    _forbid_unknown(services, SERVICES, "services")
    for name in SERVICES:
        value = services[name]
        if value is not None:
            _string(value, f"services.{name}")


def _validate_audio(audio: Any) -> None:
    _require_keys(audio, ("implementations", "binaries", "cancellation", "bypass"), "audio")
    _forbid_unknown(audio, ("implementations", "binaries", "cancellation", "bypass"), "audio")
    impls = _list_of(audio["implementations"], "audio.implementations", min_items=1)
    for i, impl in enumerate(impls):
        _string(impl, f"audio.implementations[{i}]")
    binaries = _list_of(audio["binaries"], "audio.binaries")
    for i, binary in enumerate(binaries):
        path = f"audio.binaries[{i}]"
        _require_keys(binary, ("path", "sha256", "size"), path)
        _forbid_unknown(binary, ("path", "sha256", "size"), path)
        _string(binary["path"], f"{path}.path")
        _sha256(binary["sha256"], f"{path}.sha256")
        _positive_int(binary["size"], f"{path}.size")
    _enum(audio["cancellation"], ("shipped", "unavailable"), "audio.cancellation")
    _bool(audio["bypass"], "audio.bypass")


def _validate_weights(weights: Any) -> None:
    items = _list_of(weights, "weights")
    for i, w in enumerate(items):
        path = f"weights[{i}]"
        _require_keys(w, ("role", "backend", "tier", "url", "sha256", "size"), path)
        _forbid_unknown(w, ("role", "backend", "tier", "url", "sha256", "size"), path)
        _enum(w["role"], ROLES, f"{path}.role")
        _string(w["backend"], f"{path}.backend")
        _string(w["tier"], f"{path}.tier")
        _string(w["url"], f"{path}.url")
        if not w["url"].startswith("https://"):
            _fail(f"{path}.url", f"must start with https://, got {w['url']!r}")
        _sha256(w["sha256"], f"{path}.sha256")
        _positive_int(w["size"], f"{path}.size")


def _validate_licenses(licenses: Any) -> None:
    items = _list_of(licenses, "licenses", min_items=1)
    for i, lic in enumerate(items):
        path = f"licenses[{i}]"
        _require_keys(lic, ("package", "license"), path)
        _forbid_unknown(lic, ("package", "license"), path)
        _string(lic["package"], f"{path}.package")
        _string(lic["license"], f"{path}.license")


def _validate_accelerated(accelerated: Any, target: Any) -> None:
    if target == "macos-arm64":
        if accelerated is not None:
            _fail("accelerated", "must be null on target macos-arm64 (Mac never tiers, no CUDA artefact)")
        return
    if target == "windows-arm64":
        if accelerated is not None:
            _fail("accelerated", "must be null on target windows-arm64 (no CUDA build exists for arm64 Windows)")
        return
    if accelerated is None:
        _fail("accelerated", f"must be an object on target {target!r} (design §4.4: built from the first release)")
    _require_keys(accelerated, ("artefact", "size", "sha256"), "accelerated")
    _forbid_unknown(accelerated, ("artefact", "size", "sha256"), "accelerated")
    _string(accelerated["artefact"], "accelerated.artefact")
    if not accelerated["artefact"].endswith(".zip"):
        _fail("accelerated.artefact", f"must end with .zip, got {accelerated['artefact']!r}")
    _positive_int(accelerated["size"], "accelerated.size")
    _sha256(accelerated["sha256"], "accelerated.sha256")


def validate_manifest(data: Any, *, root_dir: Path | None = None) -> None:
    """Raise `ManifestError` naming the first field that is wrong.

    `root_dir` is the runtime tree `manifest.json` lives in
    (`<app>/resources/runtime/`, design §4.5). When given, `audio.binaries[]`
    hashes are measured from the files on disk under it and must match —
    the manifest's own claim about itself is never trusted (§6.2 step 3,
    FR-16, FR-17). When omitted, only the manifest's shape is checked.
    """
    if not isinstance(data, dict):
        _fail("<manifest>", f"must be a JSON object, got {type(data).__name__}")

    # schema first, and alone, so a v1 (or any non-2) manifest is refused
    # by name before anything else about its shape is even inspected.
    if "schema" not in data:
        _fail("schema", "missing required field")
    if data["schema"] != 2:
        _fail("schema", f"unsupported value {data['schema']!r} — only 2 is accepted; older manifests are rejected, not upgraded")

    _require_keys(data, TOP_LEVEL_KEYS, "<manifest>")
    _forbid_unknown(data, TOP_LEVEL_KEYS, "<manifest>")

    _string(data["version"], "version")
    if not _SEMVER_RE.match(data["version"]):
        _fail("version", f"must be a valid SemVer string, got {data['version']!r}")

    _enum(data["target"], TARGETS, "target")

    _validate_hardware(data["hardware"], data["target"])

    _string(data["python"], "python")
    if not _PYVER_RE.match(data["python"]):
        _fail("python", f"must be an exact X.Y.Z version, got {data['python']!r}")

    _validate_packages(data["packages"])
    _validate_implementations(data["implementations"])
    _validate_services(data["services"])
    _validate_audio(data["audio"])
    _validate_weights(data["weights"])
    _validate_licenses(data["licenses"])
    _validate_accelerated(data["accelerated"], data["target"])

    if root_dir is not None:
        _verify_audio_binaries_on_disk(data["audio"]["binaries"], root_dir)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_audio_binaries_on_disk(binaries: list, root_dir: Path) -> None:
    for i, binary in enumerate(binaries):
        field = f"audio.binaries[{i}]"
        file_path = root_dir / binary["path"]
        if not file_path.is_file():
            _fail(f"{field}.path", f"no file at {file_path} — measured from the tree, never declared")
        actual = _sha256_file(file_path)
        if actual != binary["sha256"]:
            _fail(
                f"{field}.sha256",
                f"does not match {file_path} on disk (manifest says {binary['sha256']}, file hashes to {actual})",
            )


def load_manifest(path: Path, *, root_dir: Path | None = None) -> dict:
    """Read, parse and validate a manifest file. Raises `ManifestError`.

    `root_dir` defaults to `path.parent` — the runtime tree root a
    `manifest.json` normally lives at, so `audio.binaries[].path` entries
    like `native/libwebrtc_apm.dll` resolve relative to it.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        _fail(str(path), f"could not be read: {e}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        _fail(str(path), f"not valid JSON: {e}")
    validate_manifest(data, root_dir=root_dir if root_dir is not None else path.parent)
    return data
