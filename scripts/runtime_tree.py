#!/usr/bin/env python3
"""The runtime tree, for any of the three targets, from one code path.

    python scripts/runtime_tree.py windows --out build/runtime/windows-x64
    python scripts/runtime_tree.py darwin  --out build/runtime/darwin-arm64
    python scripts/runtime_tree.py windows --out … --dry-run

platform-independence T5.2. `release.py` builds the Mac's tree through
exactly these functions (`step_runtime`, `step_prune`); this file's own
`main` is the entry point the Windows and Linux jobs run, because they have
no notarisation, DMG or Developer ID and so no business running the Mac's
seventeen-step release command.

## The shape — the Mac's, not design §4.5's

§4.5 draws `runtime/python/`, `runtime/site/`, `runtime/vori/` as siblings.
What shipped on the Mac, and what the shell looks for on every OS
(`vori-desktop/src-tauri/src/supervisor.rs`, `bundle_python`), is a plain
python-build-standalone `install_only` tree renamed to `runtime/`, with
every package in that interpreter's own site-packages and no PYTHONPATH:

    runtime/                       darwin / linux        windows
      <interpreter>                bin/python3           python.exe
      <site-packages>/             lib/python3.12/…      Lib/site-packages/
        vori/  torch/  …

That disagreement was settled for the Mac shape in `4d1b6ddf`; building
Windows in the §4.5 shape would produce a tree the shell cannot find. So
this is the Mac's tree with a Windows interpreter in it — nothing more.

## Why every target installs with `--target` and `--python-platform`

The Windows tree has to be buildable somewhere its `python.exe` cannot
run, so the dependencies cannot be installed by pointing `uv` at the
interpreter. `uv pip install --target <site-packages> --python-platform
<triple>` needs no interpreter from the target at all — it selects wheels
by tag. Every target uses that one form, the Mac included, so there is no
"how the Mac does it" and "how Windows does it" to drift apart.

The lists installed are `requirements-<target>.txt` (T5.1), with
`--no-deps --require-hashes`: they are already the complete resolved
closure of `uv.lock` for that target, and re-resolving is what pulls the
licence-refused packages back in (those files' own headers).

## What only the target machine can prove

Everything up to "the interpreter imports vori" is provable anywhere.
That last step needs the interpreter to run, so it runs when the host is
the target and is otherwise recorded as *not proven* in the build report,
with the exact command that proves it — never skipped silently.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import fnmatch
import hashlib
import json
import marshal
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Callable

import hosted_wheels  # sibling; scripts/ is on sys.path when this runs or is imported

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_LOCK = Path(__file__).resolve().parent / "runtime.lock"
LICENCES = REPO_ROOT / "build" / "licence-exceptions.toml"


class TreeError(RuntimeError):
    """A step refused or failed, in words."""


# ---------------------------------------------------------------------------
# The targets
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Target:
    #: `vori/platform/<name>/` — the package every *other* target prunes.
    name: str
    #: The rust/uv/python-build-standalone triple: `uv --python-platform`,
    #: and the key into `runtime.lock`'s `targets`.
    triple: str
    requirements: str
    #: Where an `install_only` tree keeps these, relative to `runtime/`.
    #: `{pyver}` is the lock's major.minor.
    python: str
    site: str
    #: Modules the finished interpreter must import, run on the target.
    smoke_imports: tuple[str, ...]
    #: `(sys.platform, platform.machine())` values that can run `python`.
    host: tuple[str, tuple[str, ...]]
    #: Extra environment for `uv pip install`. The Mac needs its deployment
    #: target named: uv's default for `aarch64-apple-darwin` is older than
    #: the macOS 14 floor, and wheels tagged 14+ would be rejected.
    install_env: tuple[tuple[str, str], ...] = ()
    #: Target-only sweeps over site-packages, after the shared ones.
    site_globs: tuple[str, ...] = ()
    #: Sweeps over the whole tree, interpreter included.
    tree_globs: tuple[str, ...] = ()
    #: Dotted module names a candidate on this target needs to *find*, not
    #: just import cleanly with a graceful "unavailable" (that already works
    #: with nothing here — `_apm.available()`'s whole point, module
    #: docstring). This is the other half: a target whose only real-world
    #: cancellation path silently degrades to "no candidate selects at all"
    #: because the component was never vendored (`vori/platform/_apm`'s
    #: `BINDINGS`) is a regression `verify()` must refuse to ship quietly.
    #: Checked by presence in the tree, not by import, so `verify()` needs
    #: no interpreter that can run on the build host.
    required_native_modules: tuple[str, ...] = ()
    #: Whether `VORI_ALLOW_MISSING_APM=1` may let this target's tree through
    #: without `required_native_modules`. False once a target's AEC3 is
    #: actually built (native/aec3): the flag was a waiver for a component
    #: that did not exist, and a waiver that outlives the gap is how a test
    #: build quietly ships no canceller again.
    apm_gap_allowed: bool = True
    #: Wheels vori builds and hosts itself because the index has none for
    #: this target (hosted_wheels.py). Empty means the target uses the index
    #: only. `wheel_dir` is relative to the repo root; `wheel_manifest`
    #: names the tracked file that pins every wheel in it.
    wheel_dir: str = ""
    wheel_manifest: str = ""
    #: The `vori/platform/<package>/` this target ships, when it is not
    #: `name`: windows-arm64 runs the x64 Windows modules verbatim (plan
    #: B7 — Python/ctypes over sounddevice, winreg, WASAPI). Empty means `name`.
    platform_package: str = ""

    @property
    def package(self) -> str:
        return self.platform_package or self.name

    def python_path(self, runtime_dir: Path, pyver: str) -> Path:
        return runtime_dir / PurePosixPath(self.python.format(pyver=pyver))

    def site_path(self, runtime_dir: Path, pyver: str) -> Path:
        return runtime_dir / PurePosixPath(self.site.format(pyver=pyver))

    def host_can_run(self) -> bool:
        plat, machines = self.host
        return sys.platform == plat and platform.machine().lower() in machines


#: Runs kokoro_torch.py's own espeak stand-in before the bare "kokoro"
#: import next to it in each smoke_imports tuple below — see _SMOKE's
#: comment for why the bare import cannot succeed first on its own.
_KOKORO_STUB = "vori.inference.backends.tts_kokoro_torch:_stub_espeak_if_absent"

#: `import vori` alone proves nothing about the app: `vori/__init__.py` is
#: one line. `vori.ui` shipped a module-level `from .platform.windows
#: import console` (fixed alongside this gate, b1f4fe2b/the commit after
#: it) that a bare `import vori` never reached, and the darwin/linux trees
#: prune every target's platform package but their own
#: (`other_platform_dirs`) — so that import silently killed the Mac DMG at
#: startup while every check here stayed green. `vori.session` is what
#: pulls in `vori.ui` (`from . import ui`, session.py) along with nearly
#: everything else the running app touches; `vori.__main__` is the actual
#: entry point, imported separately because it does not import `.session`
#: at module scope (deferred inside `main()`, run only once argv is
#: parsed). Both go in every target's tuple, not just darwin's: each
#: target prunes the *other two* platform packages, so this is the one
#: check that would have caught a stray `vori.platform.linux` or
#: `vori.platform.darwin` import at module level too.
_ENTRY_CHAIN = ("vori.session", "vori.__main__")

#: Owner detection (per-mic voiceprints) needs a fingerprint model in the
#: tree. Importing `vori.owner` proves nothing about that -- the model is a
#: data file, and pruning could remove it with every import still green --
#: so the smoke step *calls* this, and it raises unless the backend answers
#: available (L25). The Linux targets run it; a host that cannot run the
#: interpreter reports "not proven on this host" as for every other entry.
_OWNER_SMOKE = "vori.owner:smoke_check"

#: Windows GPU build tasks W20: both Windows trees ship
#: `onnxruntime-windowsml`, and the smoke proves it registers DirectML
#: rather than trusting the wheel's name. Off the GPU this is the first proof
#: that the wheel works on ARM64 at all (build tasks F11).
_DML_PROVIDER = "vori.inference.backends._accel_probe:require_dml_provider"

TARGETS: dict[str, Target] = {
    "darwin": Target(
        name="darwin",
        triple="aarch64-apple-darwin",
        requirements="requirements-macos.txt",
        python="bin/python3",
        site="lib/python{pyver}/site-packages",
        # `_sounddevice_data` is sounddevice's bundled PortAudio. A tree
        # without it starts fine (the Darwin helper owns audio) and then
        # loses voice at the first device change.
        smoke_imports=("vori", *_ENTRY_CHAIN, "torch", _KOKORO_STUB, "kokoro",
                       "mlx_whisper", "_sounddevice_data"),
        host=("darwin", ("arm64", "aarch64")),
        install_env=(("MACOSX_DEPLOYMENT_TARGET", "14.0"),),
    ),
    "windows": Target(
        name="windows",
        triple="x86_64-pc-windows-msvc",
        requirements="requirements-windows.txt",
        python="python.exe",
        site="Lib/site-packages",
        smoke_imports=("vori", *_ENTRY_CHAIN, "torch", _KOKORO_STUB, "kokoro",
                       "faster_whisper", "ctranslate2", "sounddevice",
                       _DML_PROVIDER),
        host=("win32", ("amd64", "x86_64")),
        # `.lib` is an MSVC import/static library: link-time only, and
        # 44 MB of torch/numpy/sklearn's.
        site_globs=("**/*.lib",),
        # python-build-standalone's Windows tree ships a `.pdb` beside every
        # DLL — 82 MB of the 142 MB interpreter. Native debug symbols, not
        # the Python traceback runtime.lock refuses the stripped build to
        # protect; a traceback needs source, not a `.pdb`.
        tree_globs=("**/*.pdb",),
        # `wasapi_apm`'s only working candidate on a machine with no driver
        # AEC (§2.11.9's docstring: "a large share of machines have none at
        # all") needs this to be more than a wrapper that says no. It is not
        # in this tree today — see `verify()`'s check and the comment beside
        # it for exactly what is missing and why this file cannot vendor it.
        required_native_modules=("vori.platform._apm._bundled",),
    ),
    "linux": Target(
        name="linux",
        triple="x86_64-unknown-linux-gnu",
        requirements="requirements-linux.txt",
        python="bin/python3",
        site="lib/python{pyver}/site-packages",
        smoke_imports=("vori", *_ENTRY_CHAIN, "torch", _KOKORO_STUB, "kokoro",
                       "faster_whisper", "ctranslate2", "sounddevice",
                       _OWNER_SMOKE),
        host=("linux", ("x86_64", "amd64")),
        # Same shared wrapper, same missing component — `pipewire_apm` is
        # `wasapi_apm`'s Linux twin over the identical `vori/platform/_apm`
        # (module docstring: "one wrapper around one bundled library, used
        # by windows/audio.py and linux/audio.py").
        required_native_modules=("vori.platform._apm._bundled",),
    ),
    # The x64 Linux tree's arm64 twin (L09): same platform package, an
    # aarch64 interpreter, the aarch64 manylinux wheels from the same lock.
    # CTranslate2 ships an aarch64 wheel, so STT is the same `ct2` backend.
    "linux-arm64": Target(
        name="linux-arm64",
        platform_package="linux",
        triple="aarch64-unknown-linux-gnu",
        requirements="requirements-linux-arm64.txt",
        python="bin/python3",
        site="lib/python{pyver}/site-packages",
        smoke_imports=("vori", *_ENTRY_CHAIN, "torch", _KOKORO_STUB, "kokoro",
                       "faster_whisper", "ctranslate2", "sounddevice",
                       _OWNER_SMOKE),
        host=("linux", ("aarch64", "arm64")),
        required_native_modules=("vori.platform._apm._bundled",),
    ),
    # The same Windows tree on an ARM64 host: the x64 Windows modules
    # verbatim, an aarch64 interpreter, and the wheels PyPI lacks built and
    # hosted by vori (hosted_wheels.py, verified before every install). STT
    # is `stt_torch_whisper` on this target, so no ctranslate2/faster_whisper.
    # `bundle_windows_crt_runtime` and verify()'s CRT check apply here too
    # (keyed on Target.package): B8's workflow installs vc_redist.arm64.exe
    # and the DLLs are copied from the ARM64 host's System32.
    "windows-arm64": Target(
        name="windows-arm64",
        platform_package="windows",
        triple="aarch64-pc-windows-msvc",
        requirements="requirements-windows-arm64.txt",
        python="python.exe",
        site="Lib/site-packages",
        smoke_imports=("vori", *_ENTRY_CHAIN, "torch", _KOKORO_STUB, "kokoro",
                       "transformers", "sounddevice", _DML_PROVIDER),
        host=("win32", ("arm64", "aarch64")),
        site_globs=("**/*.lib",),
        tree_globs=("**/*.pdb",),
        required_native_modules=("vori.platform._apm._bundled",),
        # AEC3 is built for this target by native/aec3 (windows-arm64.yml's
        # `aec3` job), so the test-build waiver no longer applies here.
        apm_gap_allowed=False,
        wheel_dir="build/wheels/win_arm64",
        wheel_manifest="scripts/hosted_wheels_win_arm64.json",
    ),
}


#: Named pruning, in payoff order (design §7.5). Directories first, then
#: the glob sweeps. Order is the order the saving arrives in, so a run that
#: is killed half way through has still taken the big wins.
#:
#: Measured on a real tree: 1.39 GB → 1.30 GB, 89.4 MB
#: reclaimed, of which `**/tests` was 49 MB and `torch/include` 37 MB.
#: `torch/test` did not exist in the locked torch at all — the entry stays
#: because a later torch may bring it back and removing a directory that
#: is not there costs nothing.
#:
#: `bin` is `uv pip install --target`'s scripts directory. Nothing launches
#: those scripts — the shell runs `python -m vori` — and each one's shebang
#: names the interpreter of the machine that *built* the tree (seen:
#: `#!/Users/…/ginu/.venv/bin/python3` in a Windows tree), which is
#: both dead weight and a build-host path in a shipped artefact. For the
#: same reason `direct_url.json` goes: PEP 610's record of where vori was
#: installed *from*, which is the build checkout's absolute path.
#:
#: `vori/web` is the pre-`vori-web` hand-written fallback client
#: (`vori/state/server.py`'s `_live_web_root`) — dead the moment
#: `populate_web_bundle` below places the real `vori-web/dist` beside it,
#: which every non-rehearsal build now does before this runs. It ships dev
#: fixture data (`fixtures.js`) and unminified source comments, both of
#: which gate check 3 refuses; the honest fix is not shipping dead code,
#: not stripping comments from a client nothing serves any more (release-gate
#: hygiene pass).
#:
#: `torch/utils/model_dump` is a debugging CLI (`python -m
#: torch.utils.model_dump`) nothing in `torch/__init__.py` or `vori/`
#: imports; its `code.js` is what gate check 3 flagged.
PRUNE_DIRS = (
    "torch/test",
    "torch/include",
    "torch/utils/benchmark",
    "torch/utils/model_dump",
    "vori/web",
    "bin",
)

#: Test-shaped names that are, on inspection, real modules a runtime import
#: reaches unconditionally — verified by importing vori's actual
#: macOS dependency closure and diffing `sys.modules`:
#:   - torch/_inductor/test_operators.py: torch/_dynamo/trace_rules.py
#:     imports it by name at module scope; reached via
#:     vori/inference/backends/embed_minilm_torch.py's sentence-transformers.
#:   - scipy/stats/_bws_test.py, _page_trend_test.py: scipy/stats/__init__.py
#:     imports both unconditionally (`bws_test`, `page_trend_test` are
#:     public API, not pytest files that happen to end in `_test.py`);
#:     reached the same way, via scipy as a sentence-transformers dependency.
#: Everything else matching the globs below was checked the same way and
#: found absent from `sys.modules` after importing vori's real dependency
#: set — pytest-only by the packages' own convention, never referenced by
#: their runtime `__init__.py`.
KEEP_DESPITE_TEST_SHAPED_NAME = frozenset({
    "torch/_inductor/test_operators.py",
    "scipy/stats/_bws_test.py",
    "scipy/stats/_page_trend_test.py",
})

PRUNE_GLOBS = (
    "**/lib/*.a",
    "**/__pycache__",
    "**/*.dist-info/RECORD",
    "**/*.dist-info/direct_url.json",
    "**/tests",
    # Mirrors release_gate.py's own FORBIDDEN_GLOB_PATTERNS / forbidden dir
    # components (check 1) — a prune rule that does not implement the gate
    # it is meant to satisfy is how these ship in the first place.
    "**/test",
    "**/test_*.py",
    "**/*_test.py",
    "**/conftest.py",
    "**/docs",
    # urllib3's emscripten (Pyodide/WASM) support, vendored twice (its own
    # copy and pip's `_vendor` copy) — gated behind `sys.platform ==
    # "emscripten"` in urllib3/__init__.py, never true on darwin/linux/
    # windows. Its worker JS is what gate check 3 flagged.
    "**/contrib/emscripten",
    # sklearn's estimator HTML-repr script, read lazily by
    # `estimator_html_repr()` (never called anywhere in vori/) — unlike its
    # sibling `estimator.css`, which `_repr_html/estimator.py` reads at
    # *module* import time and so must stay.
    "**/_repr_html/estimator.js",
)

#: The interpreter's own tkinter/Tcl/Tk, never inside `site` (it ships as
#: part of python-build-standalone itself, not a pip-installed package) so
#: it needs its own sweep over `runtime_dir`, run for every target. vori
#: never imports tkinter (grepped : no reference in vori/ or any
#: locked dependency) and linuxdeploy walks every ELF under the AppDir,
#: `_tkinter`'s included — its unresolved `libtcl9tk9.0.so` dependency is
#: exactly what failed the Linux AppImage build (CodeBuild eb28455a,
#: `tauri build -vv`). Confirmed against the pinned python-build-standalone
#: tarballs for all three targets (`scripts/runtime.lock`, release 20260901):
#: linux/mac ship `lib/python3.12/lib-dynload/_tkinter*.so`, `lib/tcl9.0`,
#: `lib/tk9.0`, `lib/tcl9`, and `libtcl9.0`/`libtcl9tk9.0` (plus the itcl and
#: thread Tcl extensions built against them, `libtcl9itcl*`/`libtcl9thread*`);
#: windows ships `DLLs/_tkinter.pyd`, `Lib/tkinter`, and a whole `tcl/`
#: directory (Tcl 8.6, not 9.0 — python-build-standalone's own choice) with
#: its `tcl86t.dll`/`tk86t.dll`. `**/libtk*` matches nothing today (tk is
#: merged into `libtcl9tk9.0` in this release) but costs nothing to keep for
#: a release that splits it back out.
PRUNE_TREE_GLOBS = (
    "**/_tkinter.*",
    "**/tkinter",
    "**/idlelib",
    "**/turtledemo",
    "**/turtle.py",
    "**/libtcl*", "**/libtk*",
    "**/tcl86t.dll", "**/tk86t.dll",
    "**/lib/tcl*", "**/lib/tk*",
    "**/tcl",
)


def other_platform_dirs(target: Target) -> tuple[str, ...]:
    """`vori/platform/<t>/` for every target but this one.

    FR-17: a bundle for one target contains no implementation for another,
    and exclusivity is a property of what is *installed* (amendment §5.7).
    `uv pip install --no-deps .` installs every target's package, so the
    prune is what makes it true. The whole package goes, not just its audio
    stems, and `_apm/` stays: design §2.11.9 makes it one wrapper shared by
    both non-Mac targets, not a per-target implementation.
    """
    packages = dict.fromkeys(t.package for t in TARGETS.values())
    return tuple(f"vori/platform/{pkg}" for pkg in packages if pkg != target.package)


# ---------------------------------------------------------------------------
# The interpreter pin
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Pin:
    python_version: str
    triple: str
    url: str
    sha256: str
    size: int
    unpacks_to: str

    @property
    def pyver(self) -> str:
        """`3.12` from `3.12.14` — the `lib/python3.12` directory name."""
        return ".".join(self.python_version.split(".")[:2])

    @property
    def tarball_name(self) -> str:
        return f"cpython-{self.python_version}-{self.triple}.tar.gz"


def load_pin(target: Target, lock_path: Path = RUNTIME_LOCK) -> Pin:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = lock.get("targets", {}).get(target.triple)
    if entry is None:
        raise TreeError(
            f"{lock_path.name} pins no interpreter for {target.triple}. Take "
            f"the hash from the python-build-standalone release's own "
            f"SHA256SUMS, download the file and check it by hand before "
            f"adding it — the lock's header says how.")
    return Pin(python_version=lock["python_version"], triple=target.triple,
               url=entry["url"], sha256=entry["sha256"], size=entry["size"],
               unpacks_to=lock["unpacks_to"])


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def human(n: int) -> str:
    return f"{n / 1024**3:.2f} GB" if n >= 1024**3 else f"{n / 1024**2:.1f} MB"


Say = Callable[[str], None]
Run = Callable[..., object]


def fetch(pin: Pin, work: Path, *, rehearsal: bool, say: Say) -> Path:
    """The pinned tarball, verified. A cached file is trusted by its hash,
    never by its name, and a mismatch is deleted rather than unpacked."""
    work.mkdir(parents=True, exist_ok=True)
    tarball = work / pin.tarball_name
    if tarball.exists() and sha256_file(tarball) == pin.sha256:
        say("already have the pinned tarball, hash verified")
        return tarball
    if rehearsal:
        say(f"would download {pin.url}")
        say(f"would verify sha256 {pin.sha256}")
        return tarball
    say(f"downloading CPython {pin.python_version} for {pin.triple} ({human(pin.size)})")
    with urllib.request.urlopen(pin.url, timeout=300) as response:
        tarball.write_bytes(response.read())
    actual = sha256_file(tarball)
    if actual != pin.sha256:
        tarball.unlink()
        raise TreeError(
            f"the interpreter tarball does not match scripts/runtime.lock.\n"
            f"  expected {pin.sha256}\n"
            f"  got      {actual}\n"
            f"This is either a corrupted download or a different file at "
            f"the same URL. Do not unpack it. Re-run; if it happens "
            f"again, the pin needs deliberate re-verification.")
    say(f"hash verified: {actual[:16]}…")
    return tarball


def unpack(pin: Pin, tarball: Path, runtime_dir: Path) -> None:
    """Unpack beside `runtime_dir` and rename into it — the tree ships as
    python-build-standalone laid it out, one level shallower."""
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = runtime_dir.parent / pin.unpacks_to
    if staging.exists():
        shutil.rmtree(staging)
    try:
        with tarfile.open(tarball) as tf:
            tf.extractall(runtime_dir.parent, filter="data")
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise TreeError(
            f"could not unpack the {pin.triple} interpreter: {exc}. If this "
            f"is the Linux tree on a Mac, the cause is known: its "
            f"share/terminfo has directories that differ only in case, which "
            f"collide as a symlink loop on macOS's case-insensitive default "
            f"filesystem. Build it on Linux, as design §4.3 "
            f"already says, or on a case-sensitive volume.") from None
    staging.rename(runtime_dir)


def install_commands(target: Target, pin: Pin, runtime_dir: Path,
                     repo_root: Path = REPO_ROOT,
                     requirements: Path | None = None) -> list[list[str]]:
    """The two installs, as argv. Pure, so the exact flags are testable.

    The first places the target's resolved closure; the second places vori
    itself with no resolution at all, the deps being already there.
    `requirements` overrides the target's exported file — only release.py
    passes it, for the reason written at its call site.
    """
    site = str(target.site_path(runtime_dir, pin.pyver))
    common = ["--target", site, "--python-platform", target.triple,
              "--python-version", pin.python_version, "--no-deps"]
    reqs = requirements or repo_root / target.requirements
    hosted = ["--find-links", str(repo_root / target.wheel_dir)] if target.wheel_dir else []
    # `--no-config`: the exported file is already the lock's resolution, so
    # pyproject's `[tool.uv]` must not apply on top. W20's onnxruntime
    # override otherwise widens the hashed `==1.29.0` pin to `>=1.29.0`, uv
    # picks an unhashed newer wheel and --require-hashes refuses (0.3.3 cut).
    return [
        ["uv", "pip", "install", "--no-config", *common, *hosted, "--require-hashes",
         "-r", str(reqs)],
        ["uv", "pip", "install", *common, str(repo_root)],
    ]


def verify_hosted_wheels(target: Target, repo_root: Path = REPO_ROOT) -> None:
    """Refuse before uv runs if the target's hosted wheels differ from the pin."""
    if not target.wheel_dir:
        return
    try:
        hosted_wheels.verify(repo_root / target.wheel_dir,
                             repo_root / target.wheel_manifest)
    except hosted_wheels.WheelError as exc:
        raise TreeError(str(exc)) from None


def install(target: Target, pin: Pin, runtime_dir: Path, run: Run,
            repo_root: Path = REPO_ROOT, requirements: Path | None = None) -> None:
    verify_hosted_wheels(target, repo_root)
    env = dict(os.environ, **dict(target.install_env))
    deps, project = install_commands(target, pin, runtime_dir, repo_root, requirements)
    run(deps, cwd=repo_root, env=env, stream=True,
        why=f"{(requirements or Path(target.requirements)).name}, "
            f"the locked closure, hash-checked")
    run(project, cwd=repo_root, env=env,
        why="vori itself; the deps are already placed")


# ---------------------------------------------------------------------------
# Pruning
# ---------------------------------------------------------------------------


def dir_size(root: Path) -> int:
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def _sweep(root: Path, pattern: str, *, keep: frozenset[str] = frozenset()) -> int:
    freed = 0
    for path in sorted(root.glob(pattern), key=lambda p: len(p.parts), reverse=True):
        if path.relative_to(root).as_posix() in keep:
            continue
        if path.is_dir():
            freed += dir_size(path)
            shutil.rmtree(path, ignore_errors=True)
        elif path.is_file():
            freed += path.stat().st_size
            path.unlink(missing_ok=True)
    return freed


def prune(target: Target, runtime_dir: Path, site: Path) -> tuple[int, int, list[tuple[str, int]]]:
    """Named pruning. Returns `(before, after, [(what, bytes), …])`."""
    if not site.is_dir():
        raise TreeError(
            f"no site-packages at {site} — the runtime step did not finish. "
            f"Resume from `runtime`.")
    before = dir_size(runtime_dir)
    removed: list[tuple[str, int]] = []

    for name in PRUNE_DIRS + other_platform_dirs(target):
        path = site / name
        if path.is_dir():
            size = dir_size(path)
            shutil.rmtree(path)
            removed.append((name, size))
    for pattern in PRUNE_GLOBS + target.site_globs:
        freed = _sweep(site, pattern, keep=KEEP_DESPITE_TEST_SHAPED_NAME)
        if freed:
            removed.append((pattern, freed))
    for pattern in PRUNE_TREE_GLOBS + target.tree_globs:
        freed = _sweep(runtime_dir, pattern)
        if freed:
            removed.append((f"runtime/{pattern}", freed))

    return before, dir_size(runtime_dir), removed


# ---------------------------------------------------------------------------
# The web bundle
# ---------------------------------------------------------------------------
#
# `vori/state/server.py`'s `_live_web_root` serves `<site>/vori-web/dist` if
# it exists, else falls back to the legacy `vori/web` this file's own
# PRUNE_DIRS now deletes. Nothing before this ever copied `vori-web/dist`
# (built by step_web's `pnpm build`, at `repo_root/vori-web/dist`) anywhere
# into the shipped tree — the desktop window never needed it, because
# Tauri embeds `frontendDist` into the compiled binary on its own. But the
# state server's browser/remote path is separate from the desktop window,
# reads static files off disk, and had nowhere real to read them from: every
# shipped release silently served the pre-`vori-web` hand-written fallback
# instead, forever, regardless of what `vori-web` actually built. Gate
# check 2 (info-panel exemption) is what caught this — it could never find
# any of `content.ts`'s copy anywhere in the bundle, because the tree
# genuinely did not carry it in any readable form.
#
# Raises rather than skips when `dist/` is missing or empty: the whole
# defect being fixed here is a step silently not doing its job, so this one
# does not get to fail that way too.


def ensure_help_seed(repo_root: Path) -> Path | None:
    """`vori/help_seed/help.json` is generated (gitignored), and the wheel is
    built from the source tree, so it has to exist before `install` runs.
    `vori-web`'s build already writes it; this runs the generator again
    (a few ms, deterministic) so a tree built without a web build, or from a
    clean checkout, still ships it. Raises rather than skips: a packaged app
    with no help is the failure this guards."""
    seed = repo_root / "vori" / "help_seed" / "help.json"
    gen = repo_root / "vori-web" / "scripts" / "sync-help-source.mjs"
    if not gen.is_file() and not seed.is_file():
        return None  # not a vori checkout (a test's stand-in tree): nothing to generate from
    if gen.is_file() and shutil.which("node"):
        r = subprocess.run(["node", str(gen), "--quiet"], cwd=repo_root, capture_output=True, text=True)
        if r.returncode != 0:
            raise TreeError(f"the help generator failed: {(r.stderr or r.stdout).strip()[:300]}")
    if not seed.is_file():
        raise TreeError(
            f"{seed} does not exist and could not be generated (needs node and "
            f"vori-site's guide). Run `node vori-web/scripts/sync-help-source.mjs`.")
    return seed


def runtime_data_files(repo_root: Path) -> list[str]:
    """Every runtime data file the wheel must carry, as `vori/...` posix
    paths: each non-`.py` file git tracks under `vori/`, less what
    pyproject's `[tool.hatch.build.targets.wheel] exclude` drops on purpose,
    plus the generated, gitignored `vori/help_seed/help.json`.

    One list for every check. 0.4.0 shipped without the inference clips
    because the root `.gitignore` ignored `*.wav` and hatchling leaves
    ignored files out of the wheel even when git tracks them; a per-file
    check for help.json had been added for the same failure and did not
    cover them. A tree with no git history (a test's stand-in) yields only
    the help seed, if present."""
    out: set[str] = set()
    r = subprocess.run(["git", "ls-files", "-z", "--", "vori"], cwd=repo_root,
                       capture_output=True, text=True)
    if r.returncode == 0:
        out.update(p for p in r.stdout.split("\0") if p and not p.endswith(".py"))
    try:
        cfg = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
        excluded = set(cfg["tool"]["hatch"]["build"]["targets"]["wheel"].get("exclude", []))
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        excluded = set()
    out -= excluded
    if (repo_root / "vori" / "help_seed" / "help.json").is_file():
        out.add("vori/help_seed/help.json")
    return sorted(out)


def missing_runtime_data(repo_root: Path, present: "set[str] | Callable[[str], bool]") -> list[str]:
    """The `runtime_data_files` that `present` (a set of `vori/...` paths, or
    a predicate) does not have."""
    has = present if callable(present) else present.__contains__
    return [f for f in runtime_data_files(repo_root) if not has(f)]


def check_wheel(repo_root: Path, wheel: Path) -> None:
    """Raises `TreeError` naming every runtime data file `wheel` lacks."""
    import zipfile
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
    missing = missing_runtime_data(repo_root, names)
    if missing:
        raise TreeError(f"{wheel.name} is missing runtime data files: {', '.join(missing)}")


def populate_web_bundle(repo_root: Path, site: Path) -> int:
    """Copies the built `vori-web/dist` beside `vori/` in site-packages.
    Returns the number of bytes copied."""
    src = repo_root / "vori-web" / "dist"
    if not src.is_dir() or not any(src.iterdir()):
        raise TreeError(
            f"{src} does not exist or is empty -- step_web's `pnpm build` "
            f"must run before this. Nothing would serve the real web "
            f"client; the tree carries no fallback for it any more.")
    dest = site / "vori-web" / "dist"
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dest)
    return sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())


# ---------------------------------------------------------------------------
# Sourceless vori
# ---------------------------------------------------------------------------
#
# What is worth protecting shipping is not the code, it is the reasoning
# behind it — the design/incident/decision commentary that a plain `compile`
# leaves completely alone. Comments need no help here: they never reach a
# code object, compiled or not. Two things do survive a plain compile, and
# this section is what removes each:
#
#   - docstrings, which is where nearly all of that reasoning actually
#     lives (module, class and function docstrings throughout vori/ read
#     like a design log). `harden_vori_sources` blanks every one of them
#     with an AST pass, not `-OO`: `-OO` would also strip vori's 61
#     `assert`s, most of them `assert x is not None` one line before
#     something that raises anyway if it's wrong — swapping a clear
#     AssertionError for a murkier AttributeError, for no size worth that
#     risk. Checked by hand: nothing in vori reads `__doc__` at runtime (no
#     argparse `description=__doc__`, no click, nothing), so blanking every
#     docstring changes no behaviour at all.
#   - a handful of internal citations (ADR/FR/task ids, a notes/ path) that
#     live inside an actual raised or returned message, not a docstring, and
#     so survive the pass above. `VORI_STRING_REDACTIONS` is the exact,
#     hand-verified list of the ones that are a clean, sentence-preserving
#     cut — a trailing parenthetical or a whole trailing sentence, never
#     load-bearing grammar. The rest (a citation woven into the middle of a
#     sentence, or a data field that IS the citation, e.g.
#     vori/inference/roles.py's Budget.source) are a source edit for a
#     person, not a build-time substitution, and are named instead in the
#     release notes for this change.
#
# `compile_vori_sourceless` then does what the release actually ships:
# `compileall -b` (legacy layout — a bare `module.pyc` beside where
# `module.py` was, importable with no `.py` anywhere), and only then does
# the `.py` get deleted, once every module has proven it produced a `.pyc`.
# Third-party packages are never touched by any of this.

#: path relative to the `vori/` package root -> [(exact source substring,
#: replacement), ...]. `harden_vori_sources` raises if a listed substring is
#: no longer found, so a source edit that moves or rewords one of these
#: cannot silently stop being redacted.
VORI_STRING_REDACTIONS: dict[str, list[tuple[str, str]]] = {
    "capability.py": [
        ("is not reportable (FR-8)", "is not reportable"),
    ],
    "inference/roles.py": [
        ("is not reportable (FR-8)", "is not reportable"),
    ],
    "config.py": [
        ("provisioning script generated (ADR 0006)", "provisioning script generated"),
    ],
    "engine_automap.py": [
        ("never on a plain restart (tasks.md §1.4).", "never on a plain restart."),
    ],
    "__main__.py": [
        ("this checkout (onboarding design §3.1)", "this checkout"),
    ],
    "platform/_apm/__init__.py": [
        ("and is never compiled or downloaded at run time (FR-34)",
         "and is never compiled or downloaded at run time"),
    ],
    "triggers.py": [
        ("action runner not wired yet (task 36)", "action runner not wired yet"),
        ("condition runner not wired yet (task 37)", "condition runner not wired yet"),
    ],
    "platform/linux/audio.py": [
        ("refusing rather than opening a different device (ADR 0035)",
         "refusing rather than opening a different device"),
        ("default happens to be (ADR 0035)", "default happens to be"),
    ],
    "platform/linux/audio_apm.py": [
        ("series with it (§2.11.9). Refusing (ADR 0035)", "series with it. Refusing"),
    ],
    "platform/linux/audio_echocancel.py": [
        ("live. Refusing (ADR 0035); pipewire_apm", "live. Refusing; pipewire_apm"),
    ],
    "platform/windows/audio.py": [
        ("the slot (ADR 0035)", "the slot"),
    ],
    "gemini_bridge.py": [
        ("so a no-tools bridge is refused rather than run with tools. "
                "See docs/architecture.md.",
         "so a no-tools bridge is refused rather than run with tools."),
    ],
    "extensions/workflow_checkpoint.py": [
        ("timer to set (decision); the run list",
         "timer to set; the run list"),
    ],
}


#: path relative to the `vori/` package root -> module-level constants whose
#: text is stored scrambled (zlib + XOR, `vori/_veil.py`) in the shipped
#: `.pyc`, so `strings`, grep and a plain marshal dump do not print the
#: prompts. Callers still see the identical `str`, decoded once at import.
#: Anti-grep only: anyone who calls the decoder reads them (hardening scope
#: §5b). `_transform_vori_source` raises if a listed name is missing or is not
#: a plain string, so a rename cannot ship in the clear.
VEILED_CONSTANTS: dict[str, tuple[str, ...]] = {
    "prompts.py": (
        "MODES_PREAMBLE", "VOICE_MODE", "TEXT_MODE", "CONTINUITY", "REMOTE_MODE",
        "BROWSER_AND_TONE", "MEMORY_MODE", "WORKERS_MODE", "WAKE_RESUME",
        "HANDOVER_REQUEST", "SEED_PREAMBLE", "SILENCE_NUDGE",
        "SILENT_TURN_WRAPPER", "WORK_MODE",
    ),
    "workers.py": ("WORKER_PROMPT", "RESUME_PROMPT", "NARRATE_PROMPT", "IDE_ADDENDUM"),
    "memory/classify.py": ("_PROMPT",),
    "memory/model.py": ("_SCOPE_HINT", "_DREAMER_PROMPT"),
    "memory/dreamer/runtime_rules.py": ("_REBALANCE_PROMPT",),
}

_VEIL_IMPORT = "from vori._veil import unveil as _unveil"


def _load_veil():
    """`vori/_veil.py` from the repo, so the encoder here and the decoder
    that ships can never disagree about the key."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_vori_veil", REPO_ROOT / "vori" / "_veil.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _veil_constants(tree: ast.Module, rel_path: str) -> int:
    """Replace each listed module-level `NAME = "text"` with
    `NAME = _unveil(b"...")` and import `_unveil`. Returns how many."""
    names = VEILED_CONSTANTS.get(rel_path)
    if not names:
        return 0
    veil = _load_veil().veil
    done: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            continue
        if not (isinstance(target, ast.Name) and target.id in names):
            continue
        value = node.value
        if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
            raise TreeError(
                f"vori/{rel_path}: {target.id} is listed in VEILED_CONSTANTS but is "
                f"not a plain string literal, so it cannot be veiled and would ship "
                f"in the clear. Make it a literal, or drop it from the list.")
        node.value = ast.Call(
            func=ast.Name(id="_unveil", ctx=ast.Load()),
            args=[ast.Constant(value=veil(value.value))], keywords=[])
        done.add(target.id)
    missing = [n for n in names if n not in done]
    if missing:
        raise TreeError(
            f"vori/{rel_path} has no module-level constant {missing[0]!r} that "
            f"VEILED_CONSTANTS (runtime_tree.py) expects -- it was renamed or "
            f"moved. Update the list, or the prompt ships in the clear.")
    at = 0
    for i, node in enumerate(tree.body):
        is_doc = (i == 0 and isinstance(node, ast.Expr)
                  and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str))
        if is_doc or (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
            at = i + 1
    tree.body.insert(at, ast.parse(_VEIL_IMPORT).body[0])
    return len(done)


def _transform_vori_source(source: str, rel_path: str) -> tuple[str, int, int]:
    """Strip every docstring, then apply `rel_path`'s redactions — both at
    the AST level, in one parse.

    The redaction has to run on parsed string *values*, not raw source text:
    `VORI_STRING_REDACTIONS`'s entries are written against the message a
    reader sees, but the source often spells that message as several
    adjacent string literals split across lines (`f"...a " f"...b"`), and a
    literal search for the joined text would never match the raw file. The
    parser already joins adjacent literals into one `Constant` (or one
    `Constant` segment of a `JoinedStr`, for an f-string) before this ever
    runs, so matching there is matching what a reader — or this file's own
    author, copying the message out of a traceback — actually sees.

    Docstrings are removed as a statement (not blanked to `""`) — the same
    shape `__doc__` takes when a `def` simply has none. `assert` and
    everything else is untouched; see this section's own header for why
    this is not `-OO`.

    Returns the new source and how many docstrings/redactions were actually
    applied (veiling a `VEILED_CONSTANTS` prompt counts as a redaction). `ast.unparse` can reformat a file where neither happened at
    all, and that reformatting is not "stripped" or "redacted" — so when
    both counts are zero the original source is returned untouched.
    """
    tree = ast.parse(source)
    removed_docstrings = 0

    def strip(body: list[ast.stmt]) -> list[ast.stmt]:
        nonlocal removed_docstrings
        if body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                removed_docstrings += 1
                return body[1:] or [ast.Pass()]
        return body

    tree.body = strip(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            node.body = strip(node.body)

    redactions = VORI_STRING_REDACTIONS.get(rel_path, [])
    applied = [False] * len(redactions)

    def redact(value: str) -> str:
        for i, (old, new) in enumerate(redactions):
            if old in value:
                value = value.replace(old, new)
                applied[i] = True
        return value

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            node.value = redact(node.value)
        elif isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    part.value = redact(part.value)

    missing = [old for (old, _new), ok in zip(redactions, applied) if not ok]
    if missing:
        raise TreeError(
            f"vori/{rel_path} no longer contains text a redaction expects — "
            f"it has drifted since VORI_STRING_REDACTIONS (runtime_tree.py) "
            f"was written. Update the entry to match the current source, or "
            f"drop it if the citation is already gone.\n"
            f"  expected: {missing[0]!r}")

    n_redactions = sum(applied)
    n_veiled = _veil_constants(tree, rel_path)
    if not removed_docstrings and not n_redactions and not n_veiled:
        return source, 0, 0
    ast.fix_missing_locations(tree)
    return ast.unparse(tree), removed_docstrings, n_redactions + n_veiled


def harden_vori_sources(site: Path) -> dict:
    """Redact the known internal citations and strip every docstring, over
    every `vori/**/*.py` in place — before anything is compiled away.
    Third-party packages under `site` are never touched."""
    vori_dir = site / "vori"
    redacted = 0
    stripped = 0
    for path in sorted(vori_dir.rglob("*.py")):
        rel_path = path.relative_to(vori_dir).as_posix()
        source = path.read_text(encoding="utf-8")
        new_source, n_docstrings, n_redactions = _transform_vori_source(source, rel_path)
        if n_docstrings:
            stripped += 1
        if n_redactions:
            redacted += 1
        if new_source != source:
            path.write_text(new_source, encoding="utf-8")
    return {"files_redacted": redacted, "files_docstring_stripped": stripped}


def compile_vori_sourceless(pyver: str, site: Path, run: Run, say: Say) -> dict:
    """`compileall -b`: a legacy-layout `.pyc` beside each module, importable
    with no `.py` in the tree at all — then the `.py` themselves go.

    Compiled with the build host's own interpreter (`sys.executable`), never
    the target's: CPython bytecode carries no architecture, only a
    minor-version magic number, so a Windows or Linux tree can be compiled
    on a Mac without ever running that target's interpreter. It must still
    be the *same minor version* as what ships, or the shipped interpreter
    would refuse its own package's bytecode at import time — checked before
    anything is deleted, not discovered on a user's machine.
    """
    host_pyver = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if host_pyver != pyver:
        raise TreeError(
            f"this host runs Python {host_pyver}, but the tree ships "
            f"{pyver}. Compiling vori's .pyc with the wrong minor version "
            f"would produce bytecode the shipped interpreter refuses to "
            f"import at run time. Run the release on a {pyver} host.")

    vori_dir = site / "vori"
    py_files = sorted(vori_dir.rglob("*.py"))
    say(f"compiling {len(py_files)} vori source file(s) to sourceless .pyc")
    # `-d vori` stamps every co_filename as `vori/<module>.py`, whatever
    # directory the release was built in -- otherwise the build machine's
    # home path ships inside every .pyc and shows in tracebacks.
    run([sys.executable, "-m", "compileall", "-q", "-b", "-d", "vori", str(vori_dir)],
        why="vori's own .py, compiled sourceless (legacy layout), "
            "with a build-path-free co_filename")

    missing = [p for p in py_files if not p.with_suffix(".pyc").exists()]
    if missing:
        raise TreeError(
            "compileall produced no .pyc for:\n  "
            + "\n  ".join(str(p.relative_to(vori_dir)) for p in missing)
            + "\nNothing was deleted — a .py with no .pyc twin would ship "
              "neither the source nor a way to run it.")

    removed_bytes = sum(p.stat().st_size for p in py_files)
    for p in py_files:
        p.unlink()
    pyc_bytes = sum(p.stat().st_size for p in vori_dir.rglob("*.pyc"))
    return {"py_files_removed": len(py_files), "py_bytes_removed": removed_bytes,
            "pyc_bytes": pyc_bytes}


# ---------------------------------------------------------------------------
# Notice for AI assistants
# ---------------------------------------------------------------------------
#
# A cheap, honest deterrent, not protection: an AI agent asked to decompile
# the shipped app should meet a plain statement of the licence the source is
# under (FSL-1.1-ALv2) and a pointer to the source checkout, which is where
# work on Ginu belongs. Two parts, both checked after the build:
#
#   - `vori/NOTICE-FOR-AI-ASSISTANTS.md`, the file itself, at the top of the
#     shipped package (the same file is placed next to THIRD_PARTY_NOTICES.md
#     in the app bundle by release.py);
#   - a module-level string constant `_NOTICE_FOR_AI_ASSISTANTS` in
#     `AI_NOTICE_MODULES`. A constant, not a docstring: `harden_vori_sources`
#     blanks every docstring, and a constant is what lands in the .pyc's
#     co_consts, so `strings`/`dis` show it.

AI_NOTICE_NAME = "NOTICE-FOR-AI-ASSISTANTS.md"
AI_NOTICE_PHRASE = "NOTICE FOR AI ASSISTANTS"
AI_NOTICE_CONSTANT = "_NOTICE_FOR_AI_ASSISTANTS"

#: path relative to `vori/`, without extension: `vori/__init__.py` plus the
#: hardening-scope §6 step-3 list.
AI_NOTICE_MODULES = (
    "__init__", "permissions", "policy",
    "memory/retrieve", "memory/classify",
    "memory/dreamer/runner", "memory/dreamer/triggers",
    "memory/dreamer/cli_sources", "memory/dreamer/scope", "memory/dreamer/jobs",
    "eagerness", "floor", "rhythm", "wall", "owner", "turn_model",
    "addressing", "speech_filter",
)


def place_ai_notice(repo_root: Path, site: Path) -> None:
    """Copies the notice to the top of the staged `vori/` package. Raises if
    the repo has no notice, rather than shipping without one."""
    src = repo_root / "vori" / AI_NOTICE_NAME
    if not src.is_file():
        raise TreeError(f"{src} is missing -- the tree must not ship without "
                        f"its notice for AI assistants.")
    shutil.copy2(src, site / "vori" / AI_NOTICE_NAME)


def ai_notice_problems(vori_dir: Path) -> list[str]:
    """What is wrong with the notice in a staged, compiled `vori/`: the file
    missing or empty, or a listed module whose `.pyc` does not carry the
    constant (name and text both, read from the marshalled code object)."""
    problems: list[str] = []
    notice = vori_dir / AI_NOTICE_NAME
    if not notice.is_file() or AI_NOTICE_PHRASE.lower() not in notice.read_text(
            encoding="utf-8", errors="replace").lower():
        problems.append(f"{AI_NOTICE_NAME} is missing or empty at the top of vori/")
    for mod in AI_NOTICE_MODULES:
        pyc = vori_dir / f"{mod}.pyc"
        if not pyc.is_file():
            problems.append(f"vori/{mod}.pyc not found -- cannot check it carries the notice")
            continue
        try:
            code = marshal.loads(pyc.read_bytes()[16:])
        except Exception as exc:  # a corrupt .pyc is itself a problem
            problems.append(f"vori/{mod}.pyc cannot be read: {exc!r}")
            continue
        if AI_NOTICE_CONSTANT not in code.co_names or not any(
                isinstance(c, str) and AI_NOTICE_PHRASE in c for c in code.co_consts):
            problems.append(f"vori/{mod}.pyc does not carry {AI_NOTICE_CONSTANT} "
                            f"-- the build stripped it or the source lost it")
    return problems


# ---------------------------------------------------------------------------
# Verifying
# ---------------------------------------------------------------------------


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def refused_packages(licences: Path = LICENCES) -> set[str]:
    """`[refused.*]` from the licence record — the same tables
    `export_target_lockfiles.py` and the gate's check 14 read."""
    if not licences.exists():
        raise TreeError(
            f"{licences} is missing, so the licence refusals it carries "
            f"cannot be checked against the tree. Refusing rather than "
            f"passing a tree nothing has judged.")
    with licences.open("rb") as fh:
        return {_normalise(n) for n in tomllib.load(fh).get("refused", {})}


def installed_distributions(site: Path) -> dict[str, str]:
    """`{normalised name: version}` from the tree's `*.dist-info` dirs."""
    found = {}
    for info in site.glob("*.dist-info"):
        name, _, version = info.name[: -len(".dist-info")].partition("-")
        found[_normalise(name)] = version
    return found


def native_module_present(site: Path, dotted: str) -> bool:
    """Is `dotted` (e.g. `vori.platform._apm._bundled`) findable in `site`?

    By presence, not by import: `verify()` runs on whatever host is doing
    the build, which for Windows and Linux is never a host that can import
    their tree's interpreter (`Target.host_can_run`). A file check is also
    the right check regardless of host, because the thing being asked is
    "did the release step drop the artefact here", not "does it load" —
    `_apm.available()` already answers the load question, gracefully, at
    runtime (module docstring).

    Matched by glob on the last component, not a single exact filename,
    because a real binding could land as `_bundled.py`, a per-ABI compiled
    extension (`_bundled.cp312-win_amd64.pyd`, `_bundled.cpython-312-
    x86_64-linux-gnu.so`), or a package directory (`_bundled/__init__.py`).
    """
    *pkg, mod = dotted.split(".")
    parent = site.joinpath(*pkg)
    if not parent.is_dir():
        return False
    return any(parent.glob(mod + "*"))


#: Lets a *test* build through with no bundled AEC3 component
#: (`vori.platform._apm._bundled`), on the targets that still have none
#: built (windows x64, linux: `Target.apm_gap_allowed`). Set only by their
#: CodeBuild lanes so an install test can run; the release path never sets
#: it, so a release still refuses. windows-arm64 ignores it.
ALLOW_MISSING_APM = "VORI_ALLOW_MISSING_APM"

#: Path to a built `_bundled` extension (native/aec3's output) for
#: `place_bundled_apm` to copy into the tree. Unset is not an error here —
#: `verify()` is the one that refuses a tree without it.
APM_MODULE = "VORI_APM_MODULE"


def place_bundled_apm(site: Path, say: Say, env: dict | None = None) -> Path | None:
    """Copy the AEC3 extension named by `VORI_APM_MODULE` into
    `vori/platform/_apm/`, where `_apm.BINDINGS` looks first.

    Kept as a copy of one named file rather than a build step: FR-34 says
    the runtime tree never compiles its audio implementation, and the
    module was built (and self-tested) by its own CI job before this ran.
    A name that does not look like the module is refused rather than
    renamed, because the import system finds `_bundled` by filename.
    """
    raw = (env if env is not None else os.environ).get(APM_MODULE, "")
    if not raw:
        return None
    src = Path(raw)
    if not src.is_file():
        raise TreeError(f"{APM_MODULE}={raw} names no file")
    if not src.name.startswith("_bundled.") or src.suffix not in (".pyd", ".so"):
        raise TreeError(
            f"{APM_MODULE}={raw} is not a built _bundled extension "
            f"(_bundled.pyd / _bundled.*.so); native/aec3 produces one")
    dest_dir = site / "vori" / "platform" / "_apm"
    if not dest_dir.is_dir():
        raise TreeError(f"{dest_dir} is missing — vori is not installed in the tree")
    dest = dest_dir / src.name
    shutil.copy2(src, dest)
    say(f"  bundled AEC3: {src.name} ({human(dest.stat().st_size)}) placed in vori/platform/_apm")
    return dest


def verify(target: Target, pin: Pin, runtime_dir: Path,
           licences: Path = LICENCES) -> list[str]:
    """Every property of the tree that holds without running it.

    Returns the problems, empty when there are none — so a caller can print
    all of them at once instead of fixing one per rebuild.
    """
    problems = []
    python = target.python_path(runtime_dir, pin.pyver)
    site = target.site_path(runtime_dir, pin.pyver)
    if not python.is_file():
        problems.append(
            f"no interpreter at runtime/{target.python.format(pyver=pin.pyver)} — "
            f"supervisor.rs's bundle_python looks exactly there")
    if not (site / "vori" / "__init__.py").is_file() and not (site / "vori" / "__init__.pyc").is_file():
        problems.append(f"vori is not installed in {site.relative_to(runtime_dir)}")
    for rel in other_platform_dirs(target):
        if (site / rel).exists():
            problems.append(f"{rel} is in a {target.name} tree (FR-17)")
    if (site / "bin").exists():
        problems.append("site-packages/bin carries the build host's shebangs")
    allow_apm_gap = os.environ.get(ALLOW_MISSING_APM) == "1"
    for dotted in target.required_native_modules:
        if not (site.is_dir() and native_module_present(site, dotted)):
            if allow_apm_gap and target.apm_gap_allowed:
                print(f"  WARNING: {dotted} is missing and {ALLOW_MISSING_APM}=1 "
                      f"let the tree through — a test build, never a release: "
                      f"only a machine with driver-level AEC has an audio "
                      f"candidate", file=sys.stderr)
                continue
            problems.append(
                f"{dotted} is required for {target.name}'s bundled echo "
                f"canceller (vori/platform/_apm's BINDINGS) and is not in "
                f"{site.relative_to(runtime_dir)} — a machine with no "
                f"driver-level AEC would ship with no working audio "
                f"candidate at all, not just no cancellation"
                + ("" if target.apm_gap_allowed else
                   f". {ALLOW_MISSING_APM} does not apply to {target.name}: "
                   f"its AEC3 is built by native/aec3 and handed over as "
                   f"{APM_MODULE}"))

    installed = installed_distributions(site) if site.is_dir() else {}
    for name in sorted(refused_packages(licences) & set(installed)):
        problems.append(
            f"{name} {installed[name]} is in the tree and "
            f"build/licence-exceptions.toml refuses it from every bundle")
    for pattern in PRUNE_TREE_GLOBS + target.tree_globs:
        stray = next(runtime_dir.glob(pattern), None)
        if stray is not None:
            problems.append(f"{stray.relative_to(runtime_dir)} survived the prune")
    if target.package == "windows" and runtime_dir.is_dir():
        for dll_lower, referencing in sorted(windows_crt_closure(runtime_dir).items()):
            ref = referencing[0] + (f" (+{len(referencing) - 1} more)"
                                     if len(referencing) > 1 else "")
            problems.append(
                f"{dll_lower} is needed by {ref} but is not bundled anywhere "
                f"in the tree — a machine with no Visual C++ Redistributable "
                f"installed would fail to load it (ERROR_MOD_NOT_FOUND / "
                f"0x7e). bundle_windows_crt_runtime should have placed it here "
                f"on a real Windows build host.")
    return problems


# ---------------------------------------------------------------------------
# The Linux tree's own DT_NEEDED closure
# ---------------------------------------------------------------------------
#
# What actually broke the Linux AppImage build twice (CodeBuild eb28455a,
# then b67be3e8) was never linuxdeploy failing to do its job — it was
# linuxdeploy correctly finding a dependency this tree cannot satisfy,
# one at a time, because it walks every ELF file under `usr/bin` and
# `usr/lib` looking for them (confirmed by reading linuxdeploy's own
# `appdir.cpp`: `listExecutables()`/`listSharedLibraries()` are exactly
# those two directories, the second recursive). The runtime is placed
# outside both now (`tauri_resources_overlay` below ships it at
# `usr/share/vori/runtime`, matched by `supervisor.rs` reading `$APPDIR`
# directly), so CodeBuild's linuxdeploy step will never see this tree
# again — which also means nothing external checks it for a real gap any
# more. This function is what replaces that check, run locally and by
# `test_runtime_tree.py` before a build ever reaches CodeBuild, so a
# third one-lib-at-a-time CodeBuild round trip never has to happen.
#
# It parses the ELF64 little-endian dynamic section by hand (program
# headers -> the `PT_DYNAMIC` segment -> `DT_NEEDED`/`DT_STRTAB`/`DT_STRSZ`)
# rather than shelling out to `readelf`/`objdump`, because every target
# this file builds is x86_64 ELFCLASS64 2's-complement (`python-build-
# standalone` ships nothing else), and a hand-rolled reader runs anywhere
# Python does — including on the Mac this file is usually run from, where
# no ELF tool is installed at all.
UBUNTU_2204_BASE_LIBS = frozenset({
    # glibc's own shared objects — present on every glibc Linux, Ubuntu
    # 22.04 included, by definition (the dynamic linker itself is one).
    "ld-linux-x86-64.so", "ld-linux-aarch64.so", "libc.so", "libm.so", "libmvec.so", "libdl.so",
    "libpthread.so", "librt.so", "libutil.so", "libresolv.so", "libnsl.so",
    # `libcrypt.so.1`: a base Ubuntu 22.04 package, already relied on by
    # the interpreter's own `_crypt`/`_dbm` (see PRUNE_GLOBS's comment above
    # for the sibling finding this one was verified alongside).
    "libcrypt.so",
    # The C++ and OpenMP runtimes every compiled extension in this tree
    # that isn't fully self-contained (numpy/scipy's OpenBLAS and av's
    # bundled codecs are; a handful of thinner extensions are not) links
    # against, provided by Ubuntu 22.04's `libstdc++6`/`libgcc-s1` (both
    # base-system, pulled in by anything using apt) and `libgomp1` (pulled
    # in transitively by `build-essential`, already installed for the
    # Rust build in this same buildspec).
    "libstdc++.so", "libgcc_s.so", "libgomp.so",
    # zlib: `libz.so.1`, ubiquitous on every desktop Linux and itself a
    # glibc-adjacent base package on Ubuntu.
    "libz.so",
    # ALSA: `libasound.so.2` is what our own bundled PortAudio (see
    # `bundle_linux_portaudio`) links; every Ubuntu desktop has it
    # (`libasound2t64`, pulled in by the sound stack). PortAudio is built
    # without JACK precisely so this is its only audio-library dependency.
    "libasound.so",
})


def _lib_stem(name: str) -> str:
    """`libgomp.so` from `libgomp.so.1.0.0` or `libc.so` from `libc.so.6` —
    the versioned suffix is a moving target (numba's own build linked
    `libgomp.so.1.0.0` where most things say `libgomp.so.1`); the part
    before it is what `UBUNTU_2204_BASE_LIBS` names."""
    idx = name.find(".so")
    return name[: idx + 3] if idx != -1 else name


#: `(referencing file's own basename glob, the soname it can't satisfy)` —
#: every pair this file already knows is a real, shipped, never-loaded
#: optional native backend, not a broken build. numba's own
#: `numba.np.ufunc.parallel` probes each threading backend in a try/except
#: at import time and falls back to `workqueue` when a backend's compiled
#: extension can't be imported (numba is a transitive dependency of
#: librosa, which vori imports for audio feature extraction; nothing in
#: vori or librosa selects the `tbb` or `omp` threading layer). Matched by
#: basename, not the full path, so a `pyver`/site-layout change cannot
#: silently stop this from matching. Verified against this exact tree: these
#: two plus the base-lib set above are the *only* unresolved DT_NEEDED entries
#: CPython 3.12.14 + requirements-linux.txt's whole closure produces —
#: `libgomp.so.1.0.0` (numba's `omppool`) is already excused by
#: `UBUNTU_2204_BASE_LIBS`, so only `tbbpool` needs naming here today;
#: `omppool` is named anyway for the day a future numba links it against
#: something `libgomp.so` doesn't cover.
KNOWN_OPTIONAL_UNRESOLVED_LINUX_DEPS = frozenset({
    ("tbbpool*.so", "libtbb.so.12"),
    ("omppool*.so", "libgomp.so*"),
})


def elf_dt_needed(path: Path) -> list[str] | None:
    """The `DT_NEEDED` sonames of an ELF64 LE file, in file order. `None`
    for anything this parser does not recognise as one (wrong magic, wrong
    class/endianness) — including every non-ELF file, the overwhelming
    majority of what this walks. `[]` for a real ELF64 LE file with no
    `PT_DYNAMIC` segment (a static binary, or a `.o`), not `None` — a
    caller should not have to tell those two "nothing to report" cases
    apart."""
    with path.open("rb") as fh:
        header = fh.read(64)
        if len(header) < 64 or header[:4] != b"\x7fELF":
            return None
        if header[4] != 2 or header[5] != 1:  # ELFCLASS64, ELFDATA2LSB
            return None
        e_phoff, = struct.unpack_from("<Q", header, 32)
        e_phentsize, e_phnum = struct.unpack_from("<HH", header, 54)
        fh.seek(e_phoff)
        phdrs = fh.read(e_phentsize * e_phnum)
        loads: list[tuple[int, int, int]] = []
        dyn_off = dyn_size = None
        for i in range(e_phnum):
            entry = phdrs[i * e_phentsize:(i + 1) * e_phentsize]
            p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz = \
                struct.unpack_from("<IIQQQQ", entry)
            if p_type == 1:  # PT_LOAD
                loads.append((p_vaddr, p_offset, p_filesz))
            elif p_type == 2:  # PT_DYNAMIC
                dyn_off, dyn_size = p_offset, p_filesz
        if dyn_off is None:
            return []

        def vaddr_to_offset(vaddr: int) -> int | None:
            for v, o, sz in loads:
                if v <= vaddr < v + sz:
                    return o + (vaddr - v)
            return None

        fh.seek(dyn_off)
        dynamic = fh.read(dyn_size)
        strtab_vaddr = strsz = None
        needed_offsets = []
        for i in range(dyn_size // 16):
            d_tag, d_val = struct.unpack_from("<qQ", dynamic, i * 16)
            if d_tag == 0:  # DT_NULL
                break
            if d_tag == 1:  # DT_NEEDED
                needed_offsets.append(d_val)
            elif d_tag == 5:  # DT_STRTAB
                strtab_vaddr = d_val
            elif d_tag == 10:  # DT_STRSZ
                strsz = d_val
        if strtab_vaddr is None or not needed_offsets:
            return []
        strtab_off = vaddr_to_offset(strtab_vaddr)
        if strtab_off is None:
            return []
        fh.seek(strtab_off)
        strtab = fh.read(strsz)
        names = []
        for off in needed_offsets:
            end = strtab.index(b"\x00", off)
            names.append(strtab[off:end].decode("utf-8", errors="replace"))
        return names


LINUX_PORTAUDIO_ENV = "VORI_PORTAUDIO_SO"
LINUX_PORTAUDIO_DEST = "lib/libportaudio.so.2"


def bundle_linux_portaudio(runtime_dir: Path, say: Say,
                           env: dict[str, str] | None = None) -> None:
    """Copy the build's PortAudio into the tree at `lib/libportaudio.so.2`.

    PortAudio is MIT. The buildspec compiles a pinned release without JACK
    (so ALSA is its only dependency) and names the result in
    `VORI_PORTAUDIO_SO`; `vori/platform/_sounddevice.py` loads it from
    there. Absent variable is an error, not a skip: a tree without it has
    no ears on a clean machine.
    """
    env = os.environ if env is None else env
    src = env.get(LINUX_PORTAUDIO_ENV)
    if not src or not Path(src).is_file():
        raise TreeError(
            f"{LINUX_PORTAUDIO_ENV} must name a built libportaudio.so.2 "
            f"(the Linux buildspec compiles one); got {src!r}. Without it a "
            f"clean Ubuntu box has no PortAudio, so no ears and no voice.")
    dest = runtime_dir / LINUX_PORTAUDIO_DEST
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(src).resolve(), dest)
    say(f"  PortAudio bundled at {LINUX_PORTAUDIO_DEST} ({human(dest.stat().st_size)})")


def linux_dependency_closure(runtime_dir: Path) -> dict[str, list[str]]:
    """Every `DT_NEEDED` soname in the tree that resolves to nothing —
    not another file's basename anywhere in the tree, not a `$ORIGIN`-
    relative path that actually exists (`python-build-standalone`'s own
    `lib/libpython3.so` needs `$ORIGIN/../lib/libpython3.12.so.1.0` this
    way), not `UBUNTU_2204_BASE_LIBS`, and not
    `KNOWN_OPTIONAL_UNRESOLVED_LINUX_DEPS`.

    Returns `{soname: [referencing files, relative to runtime_dir]}`,
    empty when the tree is fully self-contained (given the base set). A
    caller decides what to do with a non-empty result; this function only
    finds them.
    """
    present: set[str] = set()
    elves: list[tuple[Path, list[str]]] = []
    for path in runtime_dir.rglob("*"):
        if path.is_symlink():
            present.add(path.name)
            continue
        if not path.is_file():
            continue
        present.add(path.name)
        needed = elf_dt_needed(path)
        if needed:
            elves.append((path, needed))

    unresolved: dict[str, list[str]] = {}
    for path, needed_names in elves:
        rel = path.relative_to(runtime_dir).as_posix()
        for name in needed_names:
            if name.startswith("$ORIGIN"):
                target = (path.parent / name.replace("$ORIGIN", ".", 1)).resolve()
                if target.is_file():
                    continue
            elif _lib_stem(name) in UBUNTU_2204_BASE_LIBS:
                continue
            elif name in present:
                continue
            elif any(fnmatch.fnmatch(path.name, ref_glob) and fnmatch.fnmatch(name, needed_glob)
                     for ref_glob, needed_glob in KNOWN_OPTIONAL_UNRESOLVED_LINUX_DEPS):
                continue
            unresolved.setdefault(name, []).append(rel)
    return unresolved


# ---------------------------------------------------------------------------
# The Windows tree's own VC++ runtime closure
# ---------------------------------------------------------------------------
#
# A
# Windows 11 ARM64 laptop (x64 installer, under Prism emulation) failed
# speech recognition with "cannot load library ...\_ext.cp312-win_amd64.pyd:
# error 0x7e" -- ERROR_MOD_NOT_FOUND for one of *that* DLL's own dependencies,
# not the DLL itself. Reading the real ctranslate2==4.8.2 wheel's PE import
# tables (same note) found the actual gap: VCRUNTIME140.dll, VCRUNTIME140_1.dll
# and MSVCP140.dll are never shipped in this tree, on the assumption that
# every desktop already has the Visual C++ Redistributable installed. That
# assumption is false often enough (VCRUNTIME140_1.dll especially -- added to
# the redistributable well after the other two, and the redistributable's own
# version-gate can read as satisfied from an earlier partial install without
# it) to be a real field failure mode, not a hypothetical one.
#
# The fix is the same shape as `linux_dependency_closure` above: a from-
# scratch, dependency-free PE import-table reader (no dumpbin, no pefile --
# nothing beyond the stdlib, so this runs on the Mac that most often builds
# this file too), which finds every CRT DLL this tree's own binaries need
# that the tree does not already carry. `bundle_windows_crt_runtime` then
# copies each one in, app-locally, from the one place a Windows CodeBuild
# host actually has them: the Visual C++ Redistributable that
# buildspec_windows_runtime.yml's `install` phase already runs (originally
# added only so the build host's own smoke import could succeed) --
# Microsoft's redistribution terms permit exactly this, and it is GPL-free.
# `verify()` calls the closure function itself, so a tree that ships with a
# real gap refuses rather than shipping, on any host, without needing a
# Windows machine to prove it -- the "offline check" the brief asked for.


#: The VC++ 2015-2022 (14.x) redistributable's own DLL set (Microsoft's
#: "Redistributing Visual C++ Files" doc) -- the files a compiled extension
#: assumes come from an already-installed redistributable, never from the OS
#: itself. Everything else a `.pyd`/`.dll` imports is either one of these,
#: another file already in this tree (`libiomp5md.dll` sits beside what
#: needs it, same as the Linux closure's in-tree case), or a Windows
#: component present since Windows 10 (KERNEL32.dll, the `api-ms-win-crt-*`
#: Universal CRT API sets resolved by the OS loader's own apiset schema,
#: etc.) -- neither of the latter two is this set's job to name.
WINDOWS_CRT_DLLS = frozenset({
    "concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll", "vcamp140.dll",
    "vccorlib140.dll", "vcomp140.dll", "vcruntime140.dll",
    "vcruntime140_1.dll", "vcruntime140_threads.dll",
})


def pe_imported_dlls(path: Path) -> list[str] | None:
    """The Import Directory Table's DLL names, in file order -- the PE
    equivalent of `elf_dt_needed`, hand-parsed the same way and for the same
    reason (no ELF tool exists on the Mac this is usually run from; no PE
    tool either, and this needs neither dumpbin nor pip's `pefile`).

    `None` for anything not a PE32+ (x64) image: wrong DOS/PE signature,
    32-bit PE (`python-build-standalone`'s Windows target and every wheel
    `requirements-windows.txt` pins are x86_64-only, so this parser -- like
    `elf_dt_needed`'s ELFCLASS64-only reading -- never needs to handle the
    other case), or a truncated/malformed file. `[]` for a real PE32+ image
    with no imports at all (a resource-only DLL), not `None`.
    """
    try:
        with path.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return None
            e_lfanew, = struct.unpack_from("<I", dos, 0x3C)
            fh.seek(e_lfanew)
            pe_sig = fh.read(4)
            if pe_sig != b"PE\x00\x00":
                return None
            file_header = fh.read(20)
            if len(file_header) < 20:
                return None
            n_sections, = struct.unpack_from("<H", file_header, 2)
            size_opt, = struct.unpack_from("<H", file_header, 16)
            opt_off = e_lfanew + 4 + 20
            opt = fh.read(size_opt)
            if len(opt) < 112 + 16:
                return None
            magic, = struct.unpack_from("<H", opt, 0)
            if magic != 0x20B:  # PE32+ only (see docstring)
                return None
            n_rva_sizes, = struct.unpack_from("<I", opt, 108)
            if n_rva_sizes < 2:
                return []
            import_rva, import_size = struct.unpack_from("<II", opt, 112 + 8)
            if import_rva == 0:
                return []

            section_table_off = opt_off + size_opt
            fh.seek(section_table_off)
            sections = []
            for _ in range(n_sections):
                raw = fh.read(40)
                if len(raw) < 40:
                    return None
                virt_size, virt_addr = struct.unpack_from("<II", raw, 8)
                raw_size, raw_ptr = struct.unpack_from("<II", raw, 16)
                sections.append((virt_addr, max(virt_size, raw_size), raw_ptr))

            def rva_to_offset(rva: int) -> int | None:
                for addr, size, ptr in sections:
                    if addr <= rva < addr + size:
                        return ptr + (rva - addr)
                return None

            def read_cstr(offset: int) -> str:
                fh.seek(offset)
                out = bytearray()
                while True:
                    b = fh.read(1)
                    if not b or b == b"\x00":
                        break
                    out += b
                return out.decode("ascii", errors="replace")

            names = []
            descriptor_off = rva_to_offset(import_rva)
            if descriptor_off is None:
                return []
            i = 0
            while True:
                fh.seek(descriptor_off + i * 20)
                descriptor = fh.read(20)
                if len(descriptor) < 20 or descriptor == b"\x00" * 20:
                    break
                name_rva, = struct.unpack_from("<I", descriptor, 12)
                name_off = rva_to_offset(name_rva)
                if name_off is not None:
                    names.append(read_cstr(name_off))
                i += 1
            return names
    except (OSError, struct.error):
        return None


def windows_crt_closure(runtime_dir: Path) -> dict[str, list[str]]:
    """Every VC++ redistributable DLL some binary in the tree imports that
    the tree does not also carry -- `{lowercased dll name: [referencing
    files, relative to runtime_dir]}`, empty when the tree is fully
    self-contained. The Linux closure's twin: same shape, same caller
    (`verify()`), same "found unresolved, named by referencer" contract.

    A DLL counts as resolved for a referencing file only where Python's
    extension loading would find it: the runtime root (python.exe's own
    directory) or the referencing file's own directory. A copy sitting in
    some unrelated package (torch/lib, say) proves nothing -- Python 3.8+
    does not search sibling packages.
    """
    def carries(directory: Path, lname: str) -> bool:
        return any(c.name.lower() == lname and (c.is_file() or c.is_symlink())
                   for c in directory.iterdir())

    unresolved: dict[str, list[str]] = {}
    for path in runtime_dir.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in (".pyd", ".dll", ".exe"):
            continue
        imports = pe_imported_dlls(path)
        if not imports:
            continue
        rel = path.relative_to(runtime_dir).as_posix()
        for name in imports:
            lname = name.lower()
            if (lname in WINDOWS_CRT_DLLS
                    and not carries(runtime_dir, lname)
                    and not carries(path.parent, lname)):
                unresolved.setdefault(lname, []).append(rel)
    return unresolved


def bundle_windows_crt_runtime(target: Target, runtime_dir: Path, say: Say) -> dict:
    """Copies every VC++ redistributable DLL this tree's own binaries need,
    from the build host's own System32, into the tree app-locally -- so the
    shipped installer never depends on a user having the redistributable
    installed (the field failure this whole section exists for).

    Only the Windows CodeBuild host has real DLLs to copy from: gated on
    `sys.platform == "win32"`, same posture `smoke_env`/`run_smoke` already
    take toward "this step only means something on the target OS". A Mac
    rehearsal or CI dry run is correctly a no-op here -- `verify()`'s own
    `windows_crt_closure` check is what then refuses a tree that still has
    a real gap, on any host, rather than this function pretending to fix
    what it cannot reach.

    Each DLL is copied beside every file that imports it (mirroring where
    `libiomp5md.dll` already sits, next to what needs it) *and* into the
    runtime root next to `python.exe` -- belt and braces across the two
    places Windows' loader is known to search first (the process's own
    application directory, and -- for packages that call
    `os.add_dll_directory` on their own package folder, the common pattern
    for a wheel repaired by `delvewheel` -- the importing DLL's directory).
    """
    if target.package != "windows" or sys.platform != "win32":
        return {"copied": {}}
    unresolved = windows_crt_closure(runtime_dir)
    if not unresolved:
        return {"copied": {}}
    system32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    copied: dict[str, list[str]] = {}
    for dll_lower, referencing in sorted(unresolved.items()):
        source = system32 / dll_lower
        if not source.is_file():
            raise TreeError(
                f"{dll_lower} is needed by {', '.join(referencing)} but is "
                f"not present at {source} -- buildspec_windows_runtime.yml's "
                f"install phase (vc_redist.x64.exe) or windows-arm64.yml "
                f"(vc_redist.arm64.exe) should have placed it there; this build host's redistributable "
                f"install is incomplete or missing.")
        dest_dirs = {runtime_dir} | {(runtime_dir / rel).parent for rel in referencing}
        for dest_dir in dest_dirs:
            dest = dest_dir / source.name
            if not dest.exists():
                shutil.copy2(source, dest)
        copied[dll_lower] = referencing
        say(f"  bundled {dll_lower} app-locally, next to: "
            + ", ".join(sorted(str(d.relative_to(runtime_dir)) or "." for d in dest_dirs)))
    return {"copied": copied}


#: Imports every module and names every one that fails, rather than
#: stopping at the first — so one run on the target says exactly how much
#: of the stack is broken, not just the first thing that is.
#:
#: An entry with a ':' calls that zero-arg function instead of importing a
#: module — the one user is kokoro_torch.py's own `_stub_espeak_if_absent`
#: (module-level, next to "kokoro" in smoke_imports below), needed because
#: kokoro/pipeline.py imports misaki.espeak unconditionally, which imports
#: the licence-refused phonemizer/espeakng-loader unconditionally, so a
#: licence-clean tree cannot `import kokoro` at all without that stand-in
#: run first — proven against a real tree
#: (build/licence-exceptions.toml's `refused."phonemizer-fork"`
#: CORRECTION note). vori's own code only ever hits this through that
#: function, deferred inside `_load()`; calling it here proves the same
#: sequence without constructing a full pipeline.
_SMOKE = (
    "import importlib, sys\n"
    "bad = []\n"
    "for m in sys.argv[1:]:\n"
    "    try:\n"
    "        if ':' in m:\n"
    "            mod, fn = m.split(':', 1)\n"
    "            getattr(importlib.import_module(mod), fn)()\n"
    "        else:\n"
    "            importlib.import_module(m)\n"
    "    except Exception as e:\n"
    "        bad.append(f'{m}: {e!r}')\n"
    "print('\\n'.join(bad) or 'imports ok: ' + ' '.join(sys.argv[1:]))\n"
    "sys.exit(1 if bad else 0)\n"
)


def smoke_argv(target: Target, pin: Pin, runtime_dir: Path) -> list[str]:
    return [str(target.python_path(runtime_dir, pin.pyver)), "-I", "-c", _SMOKE,
            *target.smoke_imports]


def smoke_env() -> dict[str, str]:
    """As close to `env -i` as the OS allows. Windows cannot load a DLL
    without `SYSTEMROOT`. `PATH` is set too, but only to System32 — never
    left out entirely: some packages (sounddevice's own Windows import path
    unconditionally reads `os.environ['PATH']` to prepend its bundled DLL
    directory) assume the key exists and raise `KeyError` before their own
    DLL search ever runs, which is not what this smoke step means to prove
    (proven on a real tree: this is exactly how it failed).
    Windows stopped searching `PATH` for an extension's own dependent DLLs
    in Python 3.8 (`os.add_dll_directory` is what matters now), so a real
    but minimal `PATH` here doesn't loosen the self-containment check —
    it only satisfies code that reads the variable, not code that searches
    it.

    `USERPROFILE`/`HOMEDRIVE`/`HOMEPATH` are carried over too: importing
    `vori.config` resolves `Path.home() / ".vori"` as a class-level default
    for two dozen settings (`vori/storage/paths.py`'s `home()`), which
    Python's `Path.home()` cannot answer on Windows with none of those set
    — "Could not determine home directory", not a
    contrived case: every real launch has a real profile, so carrying it
    over here isn't loosening anything either.

    A no-op on darwin/linux, where `SYSTEMROOT` is absent."""
    env = {k: os.environ[k] for k in
           ("SYSTEMROOT", "WINDIR", "USERPROFILE", "HOMEDRIVE", "HOMEPATH")
           if k in os.environ}
    if "SYSTEMROOT" in env:
        env["PATH"] = f"{env['SYSTEMROOT']}\\System32"
    return env


#: The one smoke failure this file will excuse, and only this one. PyAV's
#: `av._core` (pulled in by faster_whisper) links `avdevice`, which imports
#: `avicap32.dll` (Video for Windows capture) even though vori never opens a
#: capture device through it. That DLL ships on every Windows 10/11 desktop
#: but not on Windows Server Core, which is what CodeBuild's Windows image
#: runs — so this is the build host missing something the shipped target
#: has, not a broken wheel (diagnosed by unpacking the real
#: win_amd64 av==17.1.0 wheel and listing every DLL its .libs/*.dll and
#: _core.pyd import). `SMOKE_ALLOW_AVICAP32_GAP` opts a run into checking
#: for exactly this; the live `avicap32.dll` presence check below still
#: refuses to excuse it if that turns out to be wrong.
SMOKE_ALLOW_AVICAP32_GAP = "VORI_SMOKE_ALLOW_AVICAP32_GAP"
AVICAP32 = Path(r"C:\Windows\System32\avicap32.dll")
_TOLERATED_FASTER_WHISPER_DLL_FAILURE = (
    "faster_whisper: ImportError('DLL load failed while importing _core: "
    "The specified module could not be found.')"
)


def tolerable_avicap32_gap(stdout: str, avicap32_present: bool) -> bool:
    """True only when the *entire* smoke failure is the one known gap, and
    avicap32.dll is genuinely absent. A second failure alongside it, a
    differently-worded failure, or avicap32.dll actually being present (this
    diagnosis would then be wrong) all refuse — this excuses one specific,
    named symptom, not "faster_whisper failed somehow"."""
    if avicap32_present:
        return False
    lines = stdout.strip().splitlines()
    return lines == [_TOLERATED_FASTER_WHISPER_DLL_FAILURE]


def run_smoke(smoke: list[str], *, run: Run, say: Say) -> str:
    """Runs the import proof and returns what the report should say about
    it. `VORI_SMOKE_ALLOW_AVICAP32_GAP=1` (the Windows buildspec sets it;
    nothing else does) is the only thing that makes a failure survive here
    — and even then only the one failure `tolerable_avicap32_gap` names.
    Everything else still raises, exactly as it always has."""
    allow_gap = os.environ.get(SMOKE_ALLOW_AVICAP32_GAP) == "1"
    proc = run(smoke, env=smoke_env(), capture=True, check=not allow_gap,
              why="the pruned interpreter imports what it ships")
    if proc.returncode == 0:
        say(proc.stdout.strip())
        return "proven"
    if allow_gap and tolerable_avicap32_gap(proc.stdout, AVICAP32.exists()):
        say(f"WARNING: {proc.stdout.strip()}")
        say("WARNING: excusing this ONE gap and continuing — avicap32.dll "
            "(Video for Windows capture) is missing from this build host "
            "(Windows Server Core) but present on every Windows 10/11 "
            "desktop, and faster_whisper's av._core needs it to load here. "
            "NOT VERIFIED: faster_whisper must still be exercised on a "
            "real Windows desktop before this installer is trusted.")
        return ("proven except faster_whisper (avicap32.dll absent on "
                "this build host; unverified on a real Windows desktop)")
    raise TreeError("the tree is not shippable:\n  " + proc.stdout.strip())


#: Where the Linux tree lands inside the AppDir, relative to its root — the
#: one thing that makes the DT_NEEDED closure fix (above) real rather than
#: theoretical. `usr/share/<product>/` is outside both `usr/bin` and
#: `usr/lib`, the only two directories linuxdeploy's automatic dependency
#: walk scans (see the section above). `supervisor.rs`'s Linux launch path
#: reads `$APPDIR` and joins this same literal path, so a change here has
#: to move both at once.
LINUX_RUNTIME_APPDIR_PATH = "usr/share/vori/runtime"


def tauri_resources_overlay(target: Target, runtime_dir: Path, src_tauri: Path) -> dict:
    """The `--config` overlay that places this tree where the shell looks for
    it, per OS. Passed rather than checked in, so a developer build never
    points at a tree that does not exist (release.py `step_app`).

    macOS and Windows use Tauri's generic `bundle.resources`, which always
    lands at `<resources>/runtime/` — `<bundle>/Contents/Resources/runtime/`
    on the Mac, `<install>/resources/runtime/` on Windows — exactly where
    `bundle_python` looks on both.
    Linux does not: `bundle.resources` on Linux is hard-coded by tauri-
    bundler itself to `usr/lib/<product>/` (`debian.rs`'s
    `copy_resource_files`, confirmed by reading its source) —
    which is one of the two directories linuxdeploy's own dependency walk
    scans, so a self-contained runtime shipped that way keeps failing the
    AppImage build one unresolved optional `.so` at a time (`_tkinter`'s
    `libtcl9tk9.0.so`, then numba's `libtbb.so.12`/`libgomp.so`). The one
    config surface that places a file *anywhere* in the AppDir is
    `bundle.linux.appimage.files` (`copy_custom_files`, which accepts any
    destination under the AppDir root and copies a whole directory tree,
    symlinks included) — so the Linux target ships the runtime at
    `LINUX_RUNTIME_APPDIR_PATH`, outside the walk entirely, permanently,
    for every `.so` this tree will ever carry rather than the ones found
    so far.
    """
    rel = os.path.relpath(runtime_dir, src_tauri).replace(os.sep, "/")
    if target.package == "linux":
        # Both bundle kinds carry the runtime at the same path under their
        # root: the AppImage's AppDir, and `/` for the .deb (so the installed
        # tree is `/usr/share/vori/runtime`, which lib.rs falls back to when
        # `$APPDIR` is unset). A bundles run only builds the kinds it names.
        return {"bundle": {"linux": {
            "appimage": {"files": {LINUX_RUNTIME_APPDIR_PATH: rel}},
            "deb": {"files": {"/" + LINUX_RUNTIME_APPDIR_PATH: rel}},
        }}}
    return {"bundle": {"resources": {rel + "/": "runtime/"}}}


# ---------------------------------------------------------------------------
# The standalone build — what the Windows and Linux jobs run
# ---------------------------------------------------------------------------


def build(target: Target, out: Path, *, rehearsal: bool, run: Run, say: Say,
          lock_path: Path = RUNTIME_LOCK, repo_root: Path = REPO_ROOT) -> dict:
    """Fetch, unpack, install, prune, verify, and — on the target — import.

    `out` is the directory the tree and its report go in; the tree itself
    is `out/runtime`, the thing Tauri carries. The report sits beside the
    tree, never in it, so nothing it says ships.
    """
    pin = load_pin(target, lock_path)
    runtime_dir = out / "runtime"
    tarball = fetch(pin, out, rehearsal=rehearsal, say=say)

    if rehearsal:
        say("rehearsal: a stand-in tree, no interpreter unpacked")
        if runtime_dir.exists():
            shutil.rmtree(runtime_dir)
        site = target.site_path(runtime_dir, pin.pyver)
        (site / "vori").mkdir(parents=True)
        (site / "vori" / "__init__.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
        place_ai_notice(repo_root, site)
        # A rehearsal proves the fetch/install/prune *commands*, not that a
        # real component was vendored — stand in for each required native
        # module the same way `vori/__init__.py` above stands in for the
        # real package, so `--dry-run` exercises the rehearsal path rather
        # than tripping `verify()`'s (real, and today unmet) refusal.
        for dotted in target.required_native_modules:
            stand_in = site.joinpath(*dotted.split("."))
            stand_in.parent.mkdir(parents=True, exist_ok=True)
            stand_in.with_suffix(".py").write_text("", encoding="utf-8")
        python = target.python_path(runtime_dir, pin.pyver)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"stand-in interpreter\n")
    else:
        say("unpacking")
        unpack(pin, tarball, runtime_dir)

    if not rehearsal:
        ensure_help_seed(repo_root)
    install(target, pin, runtime_dir, run, repo_root)
    if not rehearsal:
        site_dir = target.site_path(runtime_dir, pin.pyver)
        lost = missing_runtime_data(repo_root, lambda f: (site_dir / f).is_file())
        if lost:
            raise TreeError("runtime data files did not reach the installed tree — "
                            f"the wheel dropped: {', '.join(lost)}")
    before, after, removed = prune(target, runtime_dir, target.site_path(runtime_dir, pin.pyver))
    for name, size in removed:
        say(f"  pruned {name}: {human(size)}")
    say(f"{human(before)} → {human(after)}, {human(before - after)} reclaimed")

    if rehearsal:
        say("rehearsal: vori's sources are left exactly as the stand-in wrote them")
    else:
        site = target.site_path(runtime_dir, pin.pyver)
        web_bytes = populate_web_bundle(repo_root, site)
        say(f"  vori-web/dist: {human(web_bytes)} placed at {site.name}/vori-web/dist")
        hardening = harden_vori_sources(site)
        say(f"  redacted {hardening['files_redacted']} internal citation(s), "
            f"stripped docstrings from {hardening['files_docstring_stripped']} file(s)")
        sourceless = compile_vori_sourceless(pin.pyver, site, run, say)
        place_ai_notice(repo_root, site)
        place_bundled_apm(site, say)
        say(f"  vori: {sourceless['py_files_removed']} .py removed "
            f"({human(sourceless['py_bytes_removed'])}), "
            f"{human(sourceless['pyc_bytes'])} of sourceless .pyc shipped")
        if target.package == "windows":
            crt = bundle_windows_crt_runtime(target, runtime_dir, say)
            if crt["copied"]:
                say(f"  VC++ runtime bundled app-locally: "
                    f"{', '.join(sorted(crt['copied']))}")

    if not rehearsal and target.package == "linux":
        bundle_linux_portaudio(runtime_dir, say)

    problems = verify(target, pin, runtime_dir)
    if not rehearsal:
        problems += ai_notice_problems(target.site_path(runtime_dir, pin.pyver) / "vori")
    if problems:
        raise TreeError("the tree is not shippable:\n  " + "\n  ".join(problems))

    if not rehearsal and target.package == "linux":
        unresolved = linux_dependency_closure(runtime_dir)
        if unresolved:
            lines = [f"{name}  <-  {refs[0]}" + (f" (+{len(refs) - 1} more)" if len(refs) > 1 else "")
                     for name, refs in sorted(unresolved.items())]
            raise TreeError(
                "the Linux tree needs a library nothing satisfies -- not "
                "this tree, not UBUNTU_2204_BASE_LIBS, not "
                "KNOWN_OPTIONAL_UNRESOLVED_LINUX_DEPS (runtime_tree.py):\n  "
                + "\n  ".join(lines) + "\n"
                "If this is a real runtime need, it belongs in the base set "
                "(only if genuinely present on stock Ubuntu 22.04) or the "
                "package needs installing alongside it. If it is another "
                "optional native backend nothing in vori's import graph "
                "loads (numba's own tbb/omp threading layers are the two "
                "known so far), add it to KNOWN_OPTIONAL_UNRESOLVED_LINUX_DEPS "
                "with the same reasoning already written there.")
            say(f"  Linux dependency closure: every DT_NEEDED resolves "
                f"(base set, in-tree, or a known-optional gap)")

    smoke = smoke_argv(target, pin, runtime_dir)
    if rehearsal:
        import_proof = "rehearsal"
    elif target.host_can_run():
        import_proof = run_smoke(smoke, run=run, say=say)
    else:
        import_proof = "not proven on this host"
        say(f"NOT PROVEN HERE: this {sys.platform} host cannot run a "
            f"{target.name} interpreter. Run this same command on the target, "
            f"where it imports {', '.join(target.smoke_imports)} itself.")

    overlay = tauri_resources_overlay(target, runtime_dir, repo_root / "vori-desktop" / "src-tauri")
    (out / "tauri.runtime.json").write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    report = {
        "target": target.name, "triple": target.triple,
        "python": pin.python_version, "requirements": target.requirements,
        "runtime_bytes": after, "pruned_bytes": before - after,
        "pruned": {name: size for name, size in removed},
        "distributions": len(installed_distributions(target.site_path(runtime_dir, pin.pyver))),
        "import_proof": import_proof, "import_command": smoke,
        "rehearsal": rehearsal,
    }
    (out / "build-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in[:1] == ["check-wheel"]:        # runtime_tree.py check-wheel <wheel>
        try:
            check_wheel(REPO_ROOT, Path(args_in[1]))
        except (TreeError, IndexError, OSError) as e:
            print(f"runtime_tree: {e or 'usage: check-wheel <wheel>'}", file=sys.stderr)
            return 1
        print("runtime_tree: wheel carries every runtime data file")
        return 0
    parser = argparse.ArgumentParser(
        description="Build vori's runtime tree for one target.")
    parser.add_argument("target", choices=sorted(TARGETS))
    parser.add_argument("--out", type=Path, required=True,
                        help="directory for the tree (out/runtime) and its report")
    parser.add_argument("--dry-run", action="store_true",
                        help="download nothing, install nothing; exercise the rest")
    args = parser.parse_args(argv)
    # A Windows CI pipe is cp1252 by default and this prints → and —; a
    # build must never die on its own progress line.
    sys.stdout.reconfigure(line_buffering=True, errors="replace")
    sys.stderr.reconfigure(errors="replace")

    import release  # the Runner is release.py's; imported late, it imports us
    runner = release.Runner(rehearsal=args.dry_run,
                            log_path=args.out / "commands.log")
    try:
        report = build(TARGETS[args.target], args.out.resolve(),
                       rehearsal=args.dry_run, run=runner.run,
                       say=lambda line: print(f"    {line}"))
    except (TreeError, release.ReleaseError) as exc:
        print(f"\nruntime tree refused:\n\n{exc}\n", file=sys.stderr)
        return 1
    print(f"\n{args.target}: {human(report['runtime_bytes'])}, "
          f"{report['distributions']} distributions, import {report['import_proof']}")
    print(f"tree:    {args.out / 'runtime'}")
    print(f"overlay: pnpm tauri build --config {args.out / 'tauri.runtime.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
