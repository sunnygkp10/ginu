"""T5.1 — export per-target lockfiles from the single uv.lock.
`uv export` has no `--python-platform` flag in the uv version this repo pins
(0.12.5) — that flag exists only on the low-level `uv pip compile`/`uv pip
install`, which do NOT read `uv.lock` and re-resolve from scratch instead. So
this script gets the per-target split a different way: it asks uv to export the
*whole* lock as PEP 751 `pylock.toml` (which preserves each platform fork's own version,
index and marker — the same forks `uv lock` already computed) and then
selects, per target, the packages whose marker is true for that target's
environment.

The property this enforces is the fork itself: `mlx-whisper`/`mlx-lm` carry
`sys_platform == 'darwin'` in pyproject.toml, so on a non-darwin fork the
package is simply absent from `pylock.toml` — there is no name to grep for
because uv never resolved it for that target. Removing the marker (see the
red-proof below) makes it reappear.
"""

import pathlib
import re
import subprocess
import sys
import tomllib

from packaging.markers import Marker

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hosted_wheels  # sibling; the manifest that pins the wheels vori builds itself

ROOT = pathlib.Path(__file__).resolve().parent.parent
PYLOCK = ROOT / "build" / "pylock.toml"
LICENCES = ROOT / "build" / "licence-exceptions.toml"


def bundle_refused() -> set[str]:
    """Packages that must never appear in a shipped bundle, per the licence
    record's `[refused.*]` tables.

    This is the one place a package name legitimately decides inclusion, and
    it is deliberately NOT a marker, because no marker could express it. The
    T4.5 row wants two things at once: `espeakng-loader` absent from every
    `requirements-<target>.txt`, AND "the dev checkout keeps it so this Mac
    is unchanged today". The dev checkout and the macOS installer are the
    same `sys_platform == 'darwin'`, so nothing in `pyproject.toml` or
    `uv.lock` can tell them apart — the distinction is bundle-vs-checkout,
    not platform-vs-platform, and the export step is the first place it
    exists. Dropping the `[en]` extra instead would strip espeakng-loader
    from the lock and take spacy/num2words/phonemizer-fork with it, which
    breaks the misaki_dict path the same row makes the installer default.

    Driven off `[refused.*]` rather than a literal here so the licence
    decision stays in one file.
    That file's header used to say `[refused.*]` was not read by the gate.
    It is now — `scripts/release_gate.py` check 14 (T4.10's gate half, merged)
    fails a bundle carrying a refused package and quotes its `reason`, worded
    differently from a package absent from the file entirely. So this is the
    second consumer of those tables, not the only one, and the two agree by
    construction because they read the same file. The header has been amended to match.
    """
    if not LICENCES.exists():
        # Loud, not silent: if this file goes missing the GPL exclusion
        # quietly stops happening and the exports still look plausible.
        raise SystemExit(
            f"FATAL: {LICENCES.relative_to(ROOT)} is missing — refusing to "
            "export, because the licence exclusions it carries would silently "
            "not be applied."
        )
    with LICENCES.open("rb") as f:
        return set(tomllib.load(f).get("refused", {}))

# Keys of a TARGETS entry that are not PEP 508 marker variables.
TARGET_OPTIONS = ("wheel_required", "exclude", "hosted")

# The aarch64 lock's own substitutions. Same idea as bundle_refused(), and for
# the same reason: no marker can say "not on this arch", because pyproject.toml
# gates on sys_platform only and win_amd64 and win_arm64 are both win32.
#   * ctranslate2/faster-whisper: no win_arm64 wheel; STT on this target is
#     stt_torch_whisper (torch + transformers, already locked).
#   * librosa/numba/llvmlite/soxr: resemblyzer's one resample moves to
#     scipy.signal.resample_poly on this target; none of the four ship (or
#     should ship) a win_arm64 wheel for cp312. librosa's own leaf deps
#     (pooch, msgpack, ...) are pure or wheeled and stay: harmless, and
#     dropping them would mean walking a graph pylock.toml does not carry.
WIN_ARM64_EXCLUDE = frozenset(
    {"ctranslate2", "faster-whisper", "librosa", "numba", "llvmlite", "soxr"}
)
# Locked packages PyPI has no win_arm64 wheel for, that
# .github/workflows/windows-arm64-wheels.yml builds and
# scripts/hosted_wheels_win_arm64.json pins. pywhispercpp is built there too
# but is not in uv.lock, so it has no line here. aiortc's chain stays IN the
# arm64 build: spike run 36540880233 showed cryptography builds on
# windows-11-arm, and hosting it covers that link (cffi, pylibsrtp, av have
# PyPI win_arm64 wheels; google-crc32c does NOT and is not hosted -- see the
# note the export prints).
WIN_ARM64_HOSTED = frozenset({"blis", "cryptography"})

# A sha256 no file can have. Written for a hosted package whose wheel has not
# been adopted into the manifest yet: `--require-hashes` then refuses the
# install ("THESE PACKAGES DO NOT MATCH THE HASHES"), where leaving the line
# out would install without the package, and leaving the hash off would
# either fail on a differently-worded error or (without --require-hashes)
# fetch an unverified sdist.
UNADOPTED_HASH = "0" * 64

# One environment per target, close enough to PEP 508's marker variables for
# the markers this project actually writes (sys_platform gates everything
# today; python_full_version appears only on transitive CUDA/triton edges
# that no longer exist post the pytorch-cpu pin).
TARGETS = {
    "windows": {
        "sys_platform": "win32",
        "platform_system": "Windows",
        "platform_machine": "AMD64",
        "os_name": "nt",
        "python_version": "3.12",
        "python_full_version": "3.12.13",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        # every one of these substrings must appear in the wheel filename
        "wheel_required": ("win_amd64",),
    },
    "linux": {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "os_name": "posix",
        "python_version": "3.12",
        "python_full_version": "3.12.13",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "wheel_required": ("manylinux", "x86_64"),
    },
    "linux-arm64": {
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "aarch64",
        "os_name": "posix",
        "python_version": "3.12",
        "python_full_version": "3.12.13",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "wheel_required": ("manylinux", "aarch64"),
    },
    "macos": {
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
        "os_name": "posix",
        "python_version": "3.12",
        "python_full_version": "3.12.13",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        # `universal2` is a fat x86_64+arm64 build and runs natively here.
        # Requiring the literal "arm64" dropped sounddevice's only macOS
        # wheel (`macosx_10_6_universal2`, the one carrying PortAudio in
        # `_sounddevice_data`), so the pure Linux wheel won and the Mac app
        # shipped no PortAudio: the first device change killed voice for
        # the rest of the session.
        "wheel_required": ("macosx", ("arm64", "universal2")),
    },
    "windows-arm64": {
        "sys_platform": "win32",
        "platform_system": "Windows",
        "platform_machine": "ARM64",
        "os_name": "nt",
        "python_version": "3.12",
        "python_full_version": "3.12.13",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "wheel_required": ("win_arm64",),
        "exclude": WIN_ARM64_EXCLUDE,
        "hosted": WIN_ARM64_HOSTED,
    },
}

PURE_WHEEL_MARKERS = ("py3-none-any", "-none-any", "py2.py3-none-any")


def export_pylock() -> dict:
    """Regenerate build/pylock.toml from the current uv.lock and load it.

    This is the one network/subprocess step; everything after is pure
    filtering of what uv already resolved, so the property lives in the
    lock, not in this script.
    """
    PYLOCK.parent.mkdir(exist_ok=True)
    subprocess.run(
        ["uv", "export", "--format", "pylock.toml", "-o", str(PYLOCK)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    with PYLOCK.open("rb") as f:
        return tomllib.load(f)


PY312_COMPATIBLE = ("cp312", "abi3", "py3-", "py2.py3-")


def _matches(filename: str, required: tuple) -> bool:
    """`required` is all-of; an element that is itself a tuple is any-of."""
    if not any(m in filename for m in PY312_COMPATIBLE):
        return False  # e.g. a cp313t/cp311-only wheel — wrong interpreter
    if any(m in filename for m in PURE_WHEEL_MARKERS):
        return True
    return all(any(a in filename for a in m) if isinstance(m, tuple)
               else m in filename for m in required)


def wheels_for_target(pkg: dict, wheel_required: tuple) -> list[dict]:
    """Every 3.12-compatible wheel that could plausibly run on the target
    OS/arch.

    Deliberately coarse beyond that (e.g. no macOS-deployment-target
    narrowing) — picking the one exact wheel among several that all satisfy
    the same interpreter and OS/arch is the installer's job, not this
    script's; the caller passes every matching hash through so
    `uv pip install`/pip can choose at real install time and still verify.
    """
    wheels = pkg.get("wheels", [])
    return [w for w in wheels if _matches(w["url"].rsplit("/", 1)[-1], wheel_required)]


def hosted_requirement(name: str, version: str, manifest: dict[str, dict]) -> tuple[str, str | None]:
    """The requirement line for a package the workflow builds, and a problem
    if the manifest cannot back it.

    The hash is the manifest's, i.e. the hash of a wheel someone inspected;
    pip finds the file through `--find-links build/wheels/win_arm64` and
    `--require-hashes` checks it against this line, so a wheel swapped after
    adoption fails twice (hosted_wheels.verify, then pip). Wheels of the
    wrong version (a lock bump that outran the rebuild) or none at all get
    UNADOPTED_HASH: the install refuses, and the reason is printed here.
    """
    pat = re.compile(rf"^{re.escape(name.replace('-', '_'))}-{re.escape(version)}-.*win_arm64\.whl$", re.I)
    hashes = sorted(e["sha256"].lower() for f, e in manifest.items() if pat.match(f))
    if hashes:
        return f"{name}=={version} " + " ".join(f"--hash=sha256:{h}" for h in hashes), None
    return (
        f"{name}=={version} --hash=sha256:{UNADOPTED_HASH}",
        f"note: {name}=={version} is a hosted wheel with no matching entry in "
        f"{hosted_wheels.DEFAULT_MANIFEST.name}; wrote an unmatchable hash so "
        "the install refuses until the wheel run is adopted "
        "(hosted_wheels.py record --from <artifact>) and this is re-exported",
    )


def build_target_file(
    pylock: dict, target: str, env: dict, refused: set[str]
) -> tuple[list[str], list[str]]:
    """Returns (requirement_lines, problems)."""
    wheel_required = env["wheel_required"]
    exclude = env.get("exclude", frozenset())
    hosted = env.get("hosted", frozenset())
    marker_env = {k: v for k, v in env.items() if k not in TARGET_OPTIONS}
    hosted_manifest = hosted_wheels.load_manifest() if hosted else {}

    lines = []
    problems = []
    seen = set()
    dropped = []
    for pkg in pylock["packages"]:
        name = pkg["name"]
        if name in refused:
            # Never bundled — see bundle_refused(). Reported per target
            # below rather than dropped quietly, so the exclusion is
            # visible in the build log every single run.
            dropped.append(f"{name}=={pkg.get('version', '?')}")
            continue
        if name in exclude:
            # Per-target substitution (WIN_ARM64_EXCLUDE): the marker split
            # cannot express it. Named in the build log below, like refused.
            dropped.append(f"{name}=={pkg.get('version', '?')} [{target} substitution]")
            continue
        if "directory" in pkg:
            # vori itself: copied into runtime/vori/ in §6.2 step 2, not
            # installed from an index into site/.
            continue
        marker_str = pkg.get("marker")
        if marker_str is not None and not Marker(marker_str).evaluate(marker_env):
            continue
        if name in seen:
            # A package can appear twice (once per fork) when its version
            # differs by platform (torch/torch+cpu); the marker already
            # made exactly one of the two forks match this environment, so
            # a second match here means the split was ambiguous.
            problems.append(f"{name}: matched more than one fork for {target}")
            continue
        seen.add(name)

        if name in hosted:
            # Never the sdist fall-through: that would compile it at install.
            line, note = hosted_requirement(name, pkg["version"], hosted_manifest)
            lines.append(line)
            if note:
                problems.append(note)
            continue

        archive = pkg.get("archive")
        if archive is not None:
            # A direct `name @ url` dependency (en-core-web-sm) is a PEP 751
            # "archive", not an indexed wheel: one URL, already a specific
            # file, used as-is if it matches this target.
            fname = archive["url"].rsplit("/", 1)[-1]
            if not _matches(fname, wheel_required):
                problems.append(f"{name}=={pkg['version']}: archive doesn't match {target}")
                continue
            sha256 = archive["hashes"]["sha256"]
            lines.append(f"{name} @ {archive['url']} --hash=sha256:{sha256}")
            continue

        wheels = wheels_for_target(pkg, wheel_required)
        if wheels:
            if pkg.get("index") not in (None, "https://pypi.org/simple"):
                # Off the default index (torch, from the pytorch-cpu pin).
                # A bare `name==version` would need `--extra-index-url` in
                # the file, and pytorch-cpu mirrors enough unrelated package
                # names that uv's dependency-confusion guard then binds
                # *every* package's version lookup to whichever index it
                # first sees it on — wrong index, unrelated packages start
                # failing to resolve. A direct URL sidesteps index lookup
                # entirely, so pin one exact wheel here instead of a hash
                # set (multiple non-default-index candidates would reopen
                # the same ambiguity `wheels_for_target` otherwise leaves
                # to the installer).
                w = wheels[0]
                if len(wheels) > 1:
                    problems.append(
                        f"note: {name}=={pkg['version']} has {len(wheels)} candidate "
                        f"wheels on {pkg['index']} for {target}; pinned the first"
                    )
                sha256 = w["hashes"]["sha256"]
                lines.append(f"{name} @ {w['url']} --hash=sha256:{sha256}")
            else:
                hashes = sorted({w["hashes"]["sha256"] for w in wheels})
                hash_flags = " ".join(f"--hash=sha256:{h}" for h in hashes)
                lines.append(f"{name}=={pkg['version']} {hash_flags}")
            continue

        sdist = pkg.get("sdist")
        if sdist is None:
            problems.append(f"{name}=={pkg['version']}: no wheel and no sdist for {target}")
            continue
        # A real NFR-7 gap, not this script's to fix: building from source
        # needs a compiler present at build time. Fine in the CI job (§6.2
        # step 2); the compiler must still be gone before the hygiene/seam
        # gates run over the shipped tree (§6.2 step 5).
        problems.append(
            f"note: {name}=={pkg['version']} has no {target} wheel, only sdist "
            "(builds from source at CI time)"
        )
        sha256 = sdist["hashes"]["sha256"]
        lines.append(f"{name} @ {sdist['url']} --hash=sha256:{sha256}")

    lines.sort()
    for d in dropped:
        why = "target substitution" if "substitution" in d else "licence: refused"
        problems.append(f"note: {d.split(' [')[0]} excluded from the {target} bundle ({why})")
    return lines, problems


def main() -> int:
    pylock = export_pylock()
    refused = bundle_refused()
    print(f"licence: {len(refused)} package(s) refused from every bundle: "
          f"{', '.join(sorted(refused)) or '(none)'}")
    exit_code = 0
    for target, env in TARGETS.items():
        lines, problems = build_target_file(pylock, target, env, refused)
        out = ROOT / f"requirements-{target}.txt"
        find_links = (
            "--find-links build/wheels/win_arm64\n"
            if env.get("hosted") else ""
        )
        header = (
            f"# Generated by scripts/export_target_lockfiles.py from uv.lock.\n"
            f"# Target: {target}. Do not hand-edit — re-run the script instead.\n"
            f"#\n"
            f"# Install with --no-deps. These lines are the complete, resolved\n"
            f"# set; without --no-deps pip re-resolves misaki[en] and pulls the\n"
            f"# licence-refused packages straight back in.\n"
        )
        if find_links:
            header += (
                "#\n"
                "# Hosted wheels (blis, cryptography) are found in the directory below,\n"
                "# which scripts/hosted_wheels.py verifies against its committed\n"
                "# manifest; their hashes here come from that manifest. A hash of all\n"
                "# zeros means the wheel is not adopted yet: install refuses.\n"
                + find_links
            )
        out.write_text(header + "\n".join(lines) + "\n")
        print(f"{target}: {len(lines)} packages -> {out.relative_to(ROOT)}")
        for p in problems:
            if p.startswith("note:"):
                print(f"  {p}")
            else:
                print(f"  PROBLEM: {p}")
                exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
