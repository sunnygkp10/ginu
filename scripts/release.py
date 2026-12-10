#!/usr/bin/env python3
"""One command that cuts a release (design §10, tasks.md §8).

    python3 scripts/release.py 0.2.0
    python3 scripts/release.py 0.2.0 --dry-run
    python3 scripts/release.py 0.2.0 --resume-from notarise

The requirements name "three hand steps that drift" as the thing to kill,
so everything from the version bump to the upload is one command with one
ordered list of steps, and every step records what it produced. Two
properties follow and both are load-bearing:

**Resumable.** Notarisation takes minutes to hours and the command will be
killed. `--resume-from <step>` picks up from a named step using the state
file, so a killed run does not rebuild the 1.5 GB runtime tree — because a
command that cannot be resumed gets run in pieces by hand, which is the
drift it exists to prevent.

**Rehearsable.** `--dry-run` runs the whole ordered list end to end without
executing a single external tool, without touching the network, without
tagging and without uploading anything anywhere. It writes stand-in
artefacts into the build directory so that the steps which are pure logic —
checksums, both manifests, retention, the hygiene gate, the upload
ordering — genuinely run against real files. That is what makes this
command testable on a machine with no Developer ID certificate.

## Where this deviates from design §10.1, and why

§10.1 lists the gate as step 11 and the manifests as step 12. That order
cannot work: four of the gate's ten checks (version agreement, the two
manifests agreeing, notes not empty, size budget) take the manifest as
input, so gating before building it would skip them and a gate that
silently skips is worse than no gate. The manifests are therefore built
first and the gate runs over the finished artefacts **and** the manifests
about to be published — which is also what task 8.14 says in its own words.
Everything the design cares about is preserved: nothing leaves the Mac
before the gate, and the tag is cut after it.

## Two dependencies that are not closed

- **D-SP-2** — `manifest.json` and `latest/tauri.json` need a cache
  exception on the CDN. Until server-platform lands it, `/releases/*` has a
  one-year immutable cache and a published release would be invisible for a
  year. This command invalidates both objects on publish, which is the
  belt; the short TTL is the braces and it is theirs.
- **D-SP-4** — the pipeline step that re-runs the gate against what was
  actually uploaded and only then flips the manifests. Absent it, this
  command uploads the manifests itself, last, and says so. The gate having
  run on the laptop is not the same as it having run on the CDN.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_tmux  # noqa: E402
import release_manifest as rm  # noqa: E402
import release_notes as notes  # noqa: E402
import release_preflight as preflight  # noqa: E402
import runtime_tree as rt  # noqa: E402
from release_gate import _is_macho  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE = Path(__file__).resolve().parent / "release_gate.py"
RUNBOOK = REPO_ROOT / "docs" / "release-runbook.md"

PLATFORM_KEY = "darwin-aarch64"
MIN_OS = "14.0"
ARCH = "aarch64"

#: The tree this command builds. Fetching, installing and pruning live in
#: `runtime_tree.py`, shared with the Windows and Linux jobs, so the Mac's
#: tree and theirs cannot drift apart — including the FR-17 prune of every
#: other target's `vori/platform/<t>/` (`runtime_tree.other_platform_dirs`).
TARGET = rt.TARGETS[PLATFORM_KEY.split("-", 1)[0]]

#: The entitlement the bundle ships with, and the three it does not.
#: Design §7.3 (D13): none of the three is added speculatively — each
#: weakens the hardened runtime, and `disable-library-validation` in
#: particular would let any validly-signed dylib from any team load in.
#: The first notarised launch from a clean account is what settles it.
EXPECTED_ENTITLEMENTS = {"com.apple.security.device.audio-input"}

#: The one exception, and it is not the bundle's: the bundled Python's own
#: signature carries these, because a child process's entitlements come from
#: its own signature and llvmlite's JIT is SIGKILLed without them
#: ("Entitlements"). Nothing else gets them.
RUNTIME_ENTITLEMENTS = {"com.apple.security.cs.allow-jit",
                        "com.apple.security.cs.allow-unsigned-executable-memory"}
RUNTIME_ENTITLEMENTS_FILE = ("vori-desktop", "src-tauri", "runtime.entitlements")
RUNTIME_PYTHON = ("Contents", "Resources", "runtime", "bin")


def _is_runtime_python(app: Path, f: Path) -> bool:
    rel = f.relative_to(app).parts
    return rel[:-1] == RUNTIME_PYTHON and rel[-1].startswith("python")
SPECULATIVE_ENTITLEMENTS = (
    "com.apple.security.cs.allow-jit",
    "com.apple.security.cs.allow-unsigned-executable-memory",
    "com.apple.security.cs.disable-library-validation",
)


class ReleaseError(RuntimeError):
    """A step refused or failed, in words."""


# ---------------------------------------------------------------------------
# Running things (or, in a rehearsal, conspicuously not running them)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Command:
    argv: list[str]
    cwd: str | None
    ran: bool
    why: str

    def render(self) -> str:
        return ("      " if self.ran else "SKIP  ") + " ".join(self.argv)


class Runner:
    """Every external process the release shells out to goes through here.

    In a rehearsal nothing is executed — the command is recorded and a
    zero-returncode stand-in comes back. The recording is what the test
    asserts against, which is how "--resume-from notarise does not rebuild
    the runtime tree" becomes an observable fact rather than a claim.
    """

    def __init__(self, rehearsal: bool, log_path: Path | None = None):
        self.rehearsal = rehearsal
        self.log_path = log_path
        self.commands: list[Command] = []

    def run(self, argv: list[str], *, cwd: Path | None = None,
            env: dict[str, str] | None = None, capture: bool = False,
            check: bool = True, why: str = "", stream: bool = False,
            even_in_rehearsal: bool = False,
            input: str | None = None) -> subprocess.CompletedProcess:
        """`stream=True` lets the child write straight to the terminal.

        Notarisation waits for minutes to hours and `uv pip install` moves
        1.3 GB; a command that swallows their output looks identical to one
        that has hung, and the usual response to a command that looks hung
        is to kill it. Those steps stream; short ones are captured so a
        failure can quote what went wrong.

        `input`, when given, is written to the child's stdin and then
        closed — how `minisign -S` takes an already-generated key's
        password, since the installed 0.12 release does not read
        `MINISIGN_PASSWORD` (verified against the real binary; task 6.4).
        It is never logged and never touches a file.
        """
        argv = [str(a) for a in argv]
        will_run = even_in_rehearsal or not self.rehearsal
        self.commands.append(Command(argv, str(cwd) if cwd else None, will_run, why))
        self._log(("$ " if will_run else "# (rehearsal, not run) ") + " ".join(argv))
        if not will_run:
            return subprocess.CompletedProcess(argv, 0, "", "")

        proc = subprocess.run(
            argv, cwd=cwd, env=env, text=True, input=input,
            capture_output=(capture or check) and not stream)
        if check and proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[-2000:]
            raise ReleaseError(
                f"`{' '.join(argv[:4])}…` failed with exit {proc.returncode}"
                + (f":\n{detail}" if detail else " — its output is above."))
        return proc

    def ran(self, needle: str) -> bool:
        return any(needle in " ".join(c.argv) for c in self.commands if c.ran)

    def mentioned(self, needle: str) -> bool:
        return any(needle in " ".join(c.argv) for c in self.commands)

    def _log(self, line: str) -> None:
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# ---------------------------------------------------------------------------
# Publishing (design §10.1 step 14, D12)
# ---------------------------------------------------------------------------


class Publisher:
    """Put an object at a key. Deliberately tiny — the whole publication
    model is "artefacts first, manifest last", and that is ordering, not
    transport, so the two backends share every interesting property."""

    def put(self, key: str, path: Path) -> None: raise NotImplementedError
    def invalidate(self, keys: list[str]) -> None: raise NotImplementedError
    def rollback_command(self, previous_manifest: Path) -> str: raise NotImplementedError
    def describe(self) -> str: raise NotImplementedError


class NoPublisher(Publisher):
    """No bucket was named. Refuses at the moment of use rather than at
    startup, so a build-only run (`--stop-after gate`) does not need an AWS
    account to produce and gate an artefact."""

    def _refuse(self):
        raise ReleaseError(
            "no releases bucket, so there is nowhere to publish. Pass "
            "--bucket, or set VORI_RELEASES_BUCKET from the stack output "
            "server-platform publishes (D-SP-5). Everything up to and "
            "including the gate has already run and is in the build "
            "directory; resume from `upload` once the bucket is named.")

    def put(self, key: str, path: Path) -> None: self._refuse()
    def invalidate(self, keys: list[str]) -> None: self._refuse()
    def rollback_command(self, previous_manifest: Path) -> str: self._refuse()
    def describe(self) -> str: return "nowhere (no bucket named)"


class LocalPublisher(Publisher):
    """A directory standing in for the bucket. Used by `--bucket file://…`,
    which is how the ordering property is tested without an AWS account."""

    def __init__(self, root: Path):
        self.root = root
        self.put_keys: list[str] = []
        self.invalidated: list[str] = []

    def put(self, key: str, path: Path) -> None:
        target = self.root / key.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        self.put_keys.append(key)

    def invalidate(self, keys: list[str]) -> None:
        self.invalidated.extend(keys)

    def rollback_command(self, previous_manifest: Path) -> str:
        return f"cp {previous_manifest} {self.root}/releases/manifest.json"

    def describe(self) -> str:
        return f"file://{self.root}"


class S3Publisher(Publisher):
    def __init__(self, bucket: str, distribution_id: str | None, runner: Runner):
        self.bucket = bucket
        self.distribution_id = distribution_id
        self.runner = runner
        self.put_keys: list[str] = []
        self.invalidated: list[str] = []

    def put(self, key: str, path: Path) -> None:
        self.runner.run(["aws", "s3", "cp", str(path), f"s3://{self.bucket}{key}"],
                        why=f"publish {key}")
        self.put_keys.append(key)

    def invalidate(self, keys: list[str]) -> None:
        if not self.distribution_id:
            raise ReleaseError(
                "no CloudFront distribution id, so the two mutable manifests "
                "cannot be invalidated. Pass --distribution-id, or resolve it "
                "from the stack outputs server-platform publishes (D-SP-5). "
                "Without the invalidation a new release is invisible until "
                "the cache expires — and until D-SP-2 lands that is a year.")
        self.runner.run(
            ["aws", "cloudfront", "create-invalidation",
             "--distribution-id", self.distribution_id, "--paths", *keys],
            why="flip the two mutable objects")
        self.invalidated.extend(keys)

    def rollback_command(self, previous_manifest: Path) -> str:
        inv = (f" && aws cloudfront create-invalidation --distribution-id "
               f"{self.distribution_id} --paths /releases/manifest.json "
               f"/releases/latest/tauri.json") if self.distribution_id else ""
        return (f"aws s3 cp {previous_manifest} "
                f"s3://{self.bucket}/releases/manifest.json{inv}")

    def describe(self) -> str:
        return f"s3://{self.bucket}"


# ---------------------------------------------------------------------------
# Context and state
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Ctx:
    version: str
    repo_root: Path
    build_dir: Path
    rehearsal: bool
    runner: Runner
    publisher: Publisher
    state: dict
    changelog: Path
    previous_manifest: dict | None = None
    #: Whether this invocation's --stop-after (if any) leaves `upload` in
    #: range. Preflight's publish-credential check reads this so a
    #: build-only run is never refused over a credential it will never use.
    reaches_upload: bool = True

    @property
    def work(self) -> Path:
        return self.build_dir / "release" / self.version

    @property
    def runtime_dir(self) -> Path:
        return self.work / "runtime"

    @property
    def app_path(self) -> Path:
        return self.work / "app" / "Ginu.app"

    @property
    def dist_dir(self) -> Path:
        """What gets uploaded, laid out exactly as `/releases/<version>/`."""
        return self.work / "dist"

    @property
    def state_path(self) -> Path:
        return self.work / "state.json"

    def artefact(self, suffix: str) -> Path:
        return self.dist_dir / f"Ginu-{self.version}-{ARCH}{suffix}"

    def remember(self, **facts) -> None:
        self.state.setdefault("facts", {}).update(facts)
        self.save()

    def fact(self, name: str):
        value = self.state.get("facts", {}).get(name)
        if value is None:
            raise ReleaseError(
                f"the release state has no {name!r} — the step that records "
                f"it has not run. Re-run without --resume-from, or resume "
                f"from an earlier step.")
        return value

    def save(self) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def say(self, line: str) -> None:
        print(f"    {line}")


sha256_file = rt.sha256_file


def show(path: Path) -> str:
    """A path relative to the repo when it is inside it, absolute when not —
    `--build-dir` is allowed to point anywhere, including a test's tmpdir."""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


human = rt.human


# ---------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------


def step_preflight(ctx: Ctx) -> None:
    """8.1 — refuse in the first five seconds, not forty minutes in."""
    refusals = preflight.run(
        ctx.version,
        preflight.Probes(repo_root=ctx.repo_root, changelog=ctx.changelog,
                         build_dir=ctx.build_dir),
        rehearsal=ctx.rehearsal, reaches_upload=ctx.reaches_upload)
    if refusals:
        raise ReleaseError(
            f"preflight refuses this release ({len(refusals)} reason"
            f"{'' if len(refusals) == 1 else 's'}):\n\n"
            + "\n\n".join(r.render() for r in refusals))
    ctx.say(f"{len(preflight.CHECKS)} checks, nothing to refuse")


def step_version(ctx: Ctx) -> None:
    """§10.1 step 1 — one version of record, the rest derived, then commit."""
    source = ctx.repo_root / "vori" / "__init__.py"
    text = source.read_text(encoding="utf-8")
    new = re.sub(r'(__version__\s*=\s*["\'])([^"\']+)(["\'])',
                 lambda m: m.group(1) + ctx.version + m.group(3), text, count=1)
    if new == text and f'"{ctx.version}"' not in text:
        raise ReleaseError(f"could not find __version__ in {source}")

    if ctx.rehearsal:
        ctx.say(f"would write {ctx.version} to vori/__init__.py and derive the rest")
    else:
        source.write_text(new, encoding="utf-8")
        ctx.runner.run([sys.executable, "scripts/sync_version.py"], cwd=ctx.repo_root,
                       why="derive Cargo.toml and vori-web/package.json")
        ctx.runner.run([sys.executable, "scripts/sync_version.py", "--check"],
                       cwd=ctx.repo_root, why="prove the three agree")
        # Named paths only. Never `git add -A` — this repo carries other
        # people's uncommitted work and a release must not sweep it up.
        ctx.runner.run(["git", "add", "vori/__init__.py",
                        "vori-desktop/src-tauri/Cargo.toml",
                        "vori-web/package.json"], cwd=ctx.repo_root)
        ctx.runner.run(["git", "commit", "-m", f"Ginu {ctx.version}"],
                       cwd=ctx.repo_root)
    ctx.remember(version_committed=ctx.version)


def step_web(ctx: Ctx) -> None:
    """§10.1 step 2 — `pnpm lint` is the info-panel, colour, type and
    fixture gate; `pnpm build` runs generate:check first."""
    if ctx.rehearsal:
        ctx.runner.run(["pnpm", "lint"], cwd=ctx.repo_root, why="info-panel/type/colour gate")
        ctx.runner.run(["pnpm", "build"], cwd=ctx.repo_root, why="the web bundle")
        ctx.say("rehearsal: the web bundle is stood in for at the app step")
        return
    ctx.runner.run(["pnpm", "lint"], cwd=ctx.repo_root, stream=True,
                   why="info-panel/type/colour gate")
    ctx.runner.run(["pnpm", "build"], cwd=ctx.repo_root, stream=True,
                   why="the web bundle")


def step_runtime(ctx: Ctx) -> None:
    """8.2 + 8.3 — the pinned interpreter, verified, then populated.

    There is no analysis step here to get wrong: what `uv pip install`
    puts in the tree is what ships, and that is the whole reason
    python-build-standalone won over PyInstaller (design §7.1). But it
    only holds if the tree is **uv.lock's** resolution rather than a
    fresh one. `requirements-macos.txt` is that resolution for this
    target (T5.1), and the Windows and Linux trees install exactly that
    (`rt.install`'s default `requirements` — no override, unlike before).
    **The Mac used to install the whole lock instead**, because dropping
    `espeakng-loader`/`phonemizer-fork` (both GPL-3.0, both `[refused.*]`
    in `build/licence-exceptions.toml`) broke `import kokoro` outright:
    `kokoro/pipeline.py` does `from misaki import en, espeak` at module
    level and `espeak.py` imports `phonemizer`.
    `vori/inference/backends/tts_kokoro_torch.py`'s
    `_stub_espeak_if_absent` (task/noespeak, proven 12/12 by
    `scripts/test_tts_kokoro_no_espeak.py`) removes that reason: it stands
    in for the two module-scope calls misaki's import makes, so `import
    kokoro` — and synthesis itself — works on a tree that honours the
    refusal, with out-of-dictionary words silently skipped rather than
    mispronounced, the same degrade Linux already had. So the Mac now
    installs exactly what ships, like every other target; `step_prune`'s
    `rt.verify()` call is the backstop if either package turns up anyway.
    """
    try:
        pin = rt.load_pin(TARGET)
        tarball = rt.fetch(pin, ctx.work, rehearsal=ctx.rehearsal, say=ctx.say)
        if ctx.rehearsal:
            if ctx.runtime_dir.exists():
                shutil.rmtree(ctx.runtime_dir)
            stand_in = TARGET.site_path(ctx.runtime_dir, pin.pyver) / "vori"
            stand_in.mkdir(parents=True, exist_ok=True)
            (stand_in / "__init__.py").write_text(
                f'__version__ = "{ctx.version}"\n', encoding="utf-8")
            python = TARGET.python_path(ctx.runtime_dir, pin.pyver)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_bytes(b"#!/bin/sh\n")
            ctx.say("rehearsal: stand-in runtime tree, not a real interpreter")
        else:
            ctx.say("unpacking")
            rt.unpack(pin, tarball, ctx.runtime_dir)
        rt.install(TARGET, pin, ctx.runtime_dir, ctx.runner.run, ctx.repo_root)
    except rt.TreeError as exc:
        raise ReleaseError(str(exc)) from None
    ctx.remember(runtime_built=True)


def step_prune(ctx: Ctx) -> None:
    """8.4 — named pruning, in payoff order, reporting what it reclaimed.
    Also where vori goes sourceless: the shared
    `runtime_tree.harden_vori_sources` / `compile_vori_sourceless` run here,
    between the prune and the import proof, so the proof below is an import
    of the *sourceless* tree — the same interpreter this releases, not a
    stand-in for it.
    """
    pin = rt.load_pin(TARGET)
    try:
        before, after, removed = rt.prune(
            TARGET, ctx.runtime_dir, TARGET.site_path(ctx.runtime_dir, pin.pyver))
    except rt.TreeError as exc:
        raise ReleaseError(str(exc)) from None
    for name, size in removed:
        ctx.say(f"  {name}: {human(size)}")
    ctx.say(f"{human(before)} → {human(after)}, {human(before - after)} reclaimed")

    # The backstop for the switch in step_runtime's docstring: a refused
    # package left in the tree — by a resolver drift, not by a deliberate
    # choice this time — fails the release here rather than shipping.
    problems = rt.verify(TARGET, pin, ctx.runtime_dir)
    if problems:
        raise ReleaseError(
            "the runtime tree is not shippable:\n  " + "\n  ".join(problems))

    if not ctx.rehearsal:
        site = TARGET.site_path(ctx.runtime_dir, pin.pyver)
        try:
            web_bytes = rt.populate_web_bundle(ctx.repo_root, site)
            hardening = rt.harden_vori_sources(site)
            sourceless = rt.compile_vori_sourceless(pin.pyver, site, ctx.runner.run, ctx.say)
        except rt.TreeError as exc:
            raise ReleaseError(str(exc)) from None
        ctx.say(f"  vori-web/dist: {human(web_bytes)} placed at {site.name}/vori-web/dist")
        ctx.say(f"  redacted {hardening['files_redacted']} internal citation(s), "
                f"stripped docstrings from {hardening['files_docstring_stripped']} file(s)")
        ctx.say(f"  vori: {sourceless['py_files_removed']} .py removed "
                f"({human(sourceless['py_bytes_removed'])}), "
                f"{human(sourceless['pyc_bytes'])} of sourceless .pyc shipped")

    # Pruning that breaks the interpreter is worse than no pruning, so the
    # proof is an import from the pruned tree, not the byte count.
    if not ctx.rehearsal:
        ctx.runner.run([str(TARGET.python_path(ctx.runtime_dir, pin.pyver)), "-c",
                        "import vori; print(vori.__version__)"],
                       why="the pruned, sourceless interpreter still imports vori")
    ctx.remember(runtime_bytes=after, pruned_bytes=before - after)


def step_helper(ctx: Ctx) -> None:
    """8.5 — the AEC helper, built at release time rather than first use.

    The invocation is `scripts/build_helper.py`'s, unchanged: the
    `-sectcreate __TEXT
    __info_plist` line is what makes the microphone dialog appear at all.
    Building it here is half of what stops a shipped vori shelling out to
    `swiftc` on a user's Mac; the other half is 4.1's packaged branch,
    which is another lane's and is not assumed by this step.
    """
    src = ctx.repo_root / "native" / "aec_io.swift"
    plist = ctx.repo_root / "native" / "Info.plist"
    out = ctx.work / "aec_io"
    if not src.exists() or not plist.exists():
        raise ReleaseError(f"the AEC helper's source is missing: {src} / {plist}")

    ctx.runner.run(
        ["swiftc", "-O", str(src), "-o", str(out),
         "-Xlinker", "-sectcreate",
         "-Xlinker", "__TEXT", "-Xlinker", "__info_plist", "-Xlinker", str(plist)],
        why="the AEC helper, unsigned; the release signs it inside-out later")
    if ctx.rehearsal:
        out.write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in aec_io\n")
    ctx.remember(helper=str(out))


def step_tmux(ctx: Ctx) -> None:
    """8.5b — the bundled tmux (macprereq), built at release time.

    A clean Mac with no tmux on `PATH` used to fail the Prerequisites
    screen's tmux row for good — `brew install tmux` was the only fix, and
    it is one more thing standing between "downloaded vori" and "vori
    works". `scripts/build_tmux.py` owns the actual fetch/verify/configure/
    make recipe (long enough that duplicating it inline, the way
    `step_helper` duplicates its one-line `swiftc` call, would only invite
    drift); this step imports it, same as any other release dependency.
    `vori/shell/tmux.py`'s `_select_binary` only ever reaches for this copy
    when the system has no tmux of its own — see `THIRD_PARTY_NOTICES.md`
    for what ships and under what licence.
    """
    if ctx.rehearsal:
        out = ctx.work / "tmux"
        out.write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in tmux\n")
        ctx.remember(tmux=str(out))
        return

    try:
        built = build_tmux.build(ctx.work / "tmux-build", say=ctx.say)
    except build_tmux.BuildError as e:
        raise ReleaseError(f"could not build tmux: {e}") from None
    out = ctx.work / "tmux"
    shutil.copy2(built, out)
    ctx.remember(tmux=str(out))


def rust_path_remap_env(repo_root: Path, base: dict | None = None) -> dict:
    """The environment for `pnpm tauri build`, with rustc told to rewrite the
    build machine's paths. Without this, every panic location in the binary
    is a literal `/Users/<name>/.cargo/registry/...` or `/Users/<name>/.rustup/...`
    path, and the repo checkout's own path rides along too. Hygiene check 20
    fails the build on them. Cargo and rustup live under $HOME whatever the
    checkout path is, so moving the checkout does not help; remapping does.
    """
    env = dict(os.environ if base is None else base)
    home = str(Path.home())
    cargo = env.get("CARGO_HOME") or f"{home}/.cargo"
    rustup = env.get("RUSTUP_HOME") or f"{home}/.rustup"
    flags = [
        f"--remap-path-prefix={cargo}/registry/src=/cargo/registry/src",
        f"--remap-path-prefix={cargo}/git/checkouts=/cargo/git",
        f"--remap-path-prefix={rustup}=/rustup",
        f"--remap-path-prefix={repo_root}=/ginu",
    ]
    env["RUSTFLAGS"] = " ".join(filter(None, [env.get("RUSTFLAGS", ""), *flags]))
    return env


def step_app(ctx: Ctx) -> None:
    """8.6 — `pnpm tauri build`, with the runtime and the helper bundled.

    The resources map is passed with `--config` rather than written into
    `tauri.conf.json`, because a permanent `resources` entry pointing at
    `build/runtime/` would break every developer build on a tree that has
    not run a release. Tauri merges the overlay; the checked-in config
    stays the one a developer uses.

    The helper is copied in afterwards rather than declared as a resource:
    resources land under `Contents/Resources/`, and the helper has to be at
    `Contents/MacOS/aec_io` (design §7.2). It is copied before signing, so
    the inside-out walk still seals it.
    """
    app_dir = ctx.app_path.parent
    if app_dir.exists():
        shutil.rmtree(app_dir)
    app_dir.mkdir(parents=True, exist_ok=True)

    src_tauri = ctx.repo_root / "vori-desktop" / "src-tauri"
    overlay = rt.tauri_resources_overlay(rt.TARGETS["darwin"], ctx.runtime_dir, src_tauri)
    ctx.runner.run(["pnpm", "tauri", "build", "--config", json.dumps(overlay),
                    # The update feed and key are only ever in a release;
                    # tauri.conf.json leaves them empty.
                    "--config", "src-tauri/tauri.updater.conf.json"],
                   cwd=ctx.repo_root / "vori-desktop", stream=True,
                   env=rust_path_remap_env(ctx.repo_root),
                   why="the .app, with the runtime tree inside it")

    if ctx.rehearsal:
        _stand_in_app(ctx)
    else:
        built = next((src_tauri / "target" / "release" / "bundle" / "macos").glob("*.app"), None)
        if built is None:
            raise ReleaseError(
                "`pnpm tauri build` produced no .app under "
                "src-tauri/target/release/bundle/macos. Read its output "
                "above — a Rust compile failure looks like success here "
                "otherwise.")
        shutil.copytree(built, ctx.app_path, symlinks=True)
        shutil.copy2(Path(ctx.fact("helper")), ctx.app_path / "Contents" / "MacOS" / "aec_io")
        bin_dir = ctx.app_path / "Contents" / "Resources" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(ctx.fact("tmux")), bin_dir / "tmux")
        os.chmod(bin_dir / "tmux", 0o755)
        shutil.copy2(ctx.repo_root / "THIRD_PARTY_NOTICES.md",
                     bin_dir / "THIRD_PARTY_NOTICES.md")
        shutil.copy2(ctx.repo_root / "vori" / "NOTICE-FOR-AI-ASSISTANTS.md",
                     bin_dir / "NOTICE-FOR-AI-ASSISTANTS.md")

    _assert_layout(ctx)
    ctx.remember(app=str(ctx.app_path))


def _assert_layout(ctx: Ctx) -> None:
    """§7.2's layout table, asserted rather than assumed."""
    required = [
        ctx.app_path / "Contents" / "Info.plist",
        ctx.app_path / "Contents" / "MacOS" / "aec_io",
        ctx.app_path / "Contents" / "Resources" / "runtime" / "bin" / "python3",
        ctx.app_path / "Contents" / "Resources" / "bin" / "tmux",
        ctx.app_path / "Contents" / "Resources" / "bin" / "THIRD_PARTY_NOTICES.md",
        ctx.app_path / "Contents" / "Resources" / "bin" / "NOTICE-FOR-AI-ASSISTANTS.md",
    ]
    missing = [rel for rel in required if not rel.exists()]
    if missing:
        raise ReleaseError(
            "the built bundle does not match design §7.2's layout; missing:\n  "
            + "\n  ".join(str(m.relative_to(ctx.app_path)) for m in missing))
    swift = ctx.app_path / "Contents" / "Resources" / "native" / "aec_io.swift"
    if swift.exists():
        raise ReleaseError(
            f"{swift} is in the bundle. The compiled helper ships; its source "
            f"does not (gate check 1). Something added native/ to resources.")


def _stand_in_app(ctx: Ctx) -> None:
    """A rehearsal's stand-in bundle.

    Deliberately not a fake that passes everything: the web bundle is
    synthesised from the **real** `infopanel/content.ts`, so the gate's
    check 2 exercises its real comparison against real product copy rather
    than against something written to satisfy it.
    """
    import release_gate as gate

    contents = ctx.app_path / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources" / "dist" / "assets").mkdir(parents=True, exist_ok=True)

    import plistlib
    with (contents / "Info.plist").open("wb") as fh:
        plistlib.dump({
            "CFBundleName": "Ginu",
            "CFBundleIdentifier": "ai.ginu.app",
            "CFBundleShortVersionString": ctx.version,
            "NSMicrophoneUsageDescription": "Ginu listens when you talk to it.",
        }, fh)
    (contents / "MacOS" / "ginu-desktop").write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in shell\n")
    (contents / "MacOS" / "aec_io").write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in aec_io\n")
    bin_dir = contents / "Resources" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "tmux").write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in tmux\n")
    shutil.copy2(REPO_ROOT / "THIRD_PARTY_NOTICES.md", bin_dir / "THIRD_PARTY_NOTICES.md")
    shutil.copy2(REPO_ROOT / "vori" / "NOTICE-FOR-AI-ASSISTANTS.md", bin_dir / "NOTICE-FOR-AI-ASSISTANTS.md")

    source = REPO_ROOT / "vori-web" / "src" / "infopanel" / "content.ts"
    copy = ""
    if source.exists():
        markers = gate._extract_info_panel_markers(source.read_text(encoding="utf-8"))
        copy = "".join(f'"{m}",' for m in markers)
    (contents / "Resources" / "dist" / "assets" / "index.js").write_text(
        "/*! @license MIT — third-party licence comments are retained (FR-26) */\n"
        f"const INFO_PANEL=[{copy}];export default INFO_PANEL;\n", encoding="utf-8")
    (contents / "Resources" / "dist" / "index.html").write_text(
        '<!doctype html><html><body><script type="module" '
        'src="/assets/index.js"></script></body></html>\n', encoding="utf-8")

    shutil.copytree(ctx.runtime_dir, contents / "Resources" / "runtime", dirs_exist_ok=True)


def _machos(app: Path) -> list[Path]:
    """Every Mach-O in the bundle, deepest first.

    Depth then length, descending, because re-signing anything nested after
    the outer bundle is sealed breaks the seal (design §7.3).
    """
    found = [f for f in app.rglob("*") if f.is_file() and not f.is_symlink() and _is_macho(f)]
    return sorted(found, key=lambda p: (len(p.parts), len(str(p))), reverse=True)


def step_sign(ctx: Ctx) -> None:
    """8.7 + 8.8 — the inside-out walk, then verify. Never `--deep` to sign."""
    _assert_entitlements(ctx)

    identity = _developer_id(ctx)
    helper = ctx.app_path / "Contents" / "MacOS" / "aec_io"
    entitlements = ctx.repo_root / "vori-desktop" / "src-tauri" / "vori.entitlements"

    runtime_ents = ctx.repo_root.joinpath(*RUNTIME_ENTITLEMENTS_FILE)
    nested = [f for f in _machos(ctx.app_path) if f != helper]
    ctx.say(f"{len(nested)} nested Mach-O files, plus the helper and the bundle")
    for f in nested:
        try:
            with_ents = (["--entitlements", str(runtime_ents)]
                         if _is_runtime_python(ctx.app_path, f) else [])
            ctx.runner.run(
                ["codesign", "--force", "--timestamp", "--options", "runtime",
                 *with_ents, "--sign", identity, str(f)], capture=True,
                why="deepest first")
        except ReleaseError as exc:
            raise ReleaseError(
                f"codesign failed on {f.relative_to(ctx.app_path)} — signing "
                f"stops here rather than sealing a bundle with an unsigned "
                f"binary inside it, which notarisation would reject forty "
                f"minutes from now.\n{exc}") from None

    ctx.runner.run(["codesign", "--force", "--timestamp", "--options", "runtime",
                    "--sign", identity, str(helper)], why="the helper")
    ctx.runner.run(["codesign", "--force", "--timestamp", "--options", "runtime",
                    "--entitlements", str(entitlements),
                    "--sign", identity, str(ctx.app_path)],
                   why="the outer bundle, last, with entitlements")
    # `--deep` is wrong for signing and right for verifying. This is the
    # only place it appears.
    ctx.runner.run(["codesign", "--verify", "--deep", "--strict", "--verbose=4",
                    str(ctx.app_path)], why="verify")
    ctx.remember(macho_count=len(nested) + 2, identity=identity)


def _assert_entitlements(ctx: Ctx) -> None:
    """8.8 — no speculative entitlements, checked rather than remembered."""
    path = ctx.repo_root / "vori-desktop" / "src-tauri" / "vori.entitlements"
    with path.open("rb") as fh:
        declared = set(plistlib.load(fh))
    speculative = declared & set(SPECULATIVE_ENTITLEMENTS)
    if speculative:
        raise ReleaseError(
            f"{path.name} declares {', '.join(sorted(speculative))}. Each of "
            f"these weakens the hardened runtime and none is added until a "
            f"notarised launch from a clean account has failed without it "
            f"(design §7.3 D13). If that test has now happened, record the "
            f"result and the reason in docs/release-runbook.md in the same "
            f"change that adds the entitlement.")
    if declared != EXPECTED_ENTITLEMENTS:
        ctx.say(f"note: entitlements are {sorted(declared)}")
    runtime_path = ctx.repo_root.joinpath(*RUNTIME_ENTITLEMENTS_FILE)
    with runtime_path.open("rb") as fh:
        runtime_declared = set(plistlib.load(fh))
    if runtime_declared != RUNTIME_ENTITLEMENTS:
        raise ReleaseError(
            f"{runtime_path.name} declares {sorted(runtime_declared)}; the "
            f"bundled Python takes exactly {sorted(RUNTIME_ENTITLEMENTS)} and "
            f"nothing wider (disable-library-validation stays out).")


def _developer_id(ctx: Ctx) -> str:
    if ctx.rehearsal:
        return "Developer ID Application: (rehearsal, nothing is signed)"
    identities = preflight.Probes(ctx.repo_root).codesigning_identities()
    matches = [i for i in identities if "Developer ID Application" in i]
    if not matches:
        raise ReleaseError("no Developer ID Application identity — preflight "
                           "should have caught this; did you --resume-from?")
    if len(matches) > 1:
        raise ReleaseError(
            "more than one Developer ID Application identity in the keychain:\n  "
            + "\n  ".join(matches)
            + "\nA release must not guess which team it ships under — the "
              "Team ID is pinned to the microphone grant (FR-17). Remove the "
              "one that is not Ginu's.")
    return matches[0]


def step_notarise(ctx: Ctx) -> None:
    """8.9 — submit, wait, staple. The app carries its ticket offline after."""
    zip_path = ctx.work / f"Ginu-{ctx.version}.zip"
    ctx.runner.run(["ditto", "-c", "-k", "--keepParent", str(ctx.app_path), str(zip_path)],
                   why="notarytool takes an archive, not a bundle")
    started = time.time()
    ctx.runner.run(["xcrun", "notarytool", "submit", str(zip_path),
                    "--keychain-profile", preflight.NOTARY_PROFILE, "--wait"],
                   stream=True,
                   why="minutes to hours; --resume-from notarise if this is killed")
    ctx.say(f"notarisation round: {time.time() - started:.0f}s")
    ctx.runner.run(["xcrun", "stapler", "staple", str(ctx.app_path)], why="staple the app")
    ctx.runner.run(["xcrun", "stapler", "validate", str(ctx.app_path)],
                   why="the silent failure this guards: a stapled DMG around an unstapled app")
    ctx.remember(app_stapled=True)


def step_dmg(ctx: Ctx) -> None:
    """8.10 — built from the stapled app, then signed, notarised, stapled."""
    ctx.dist_dir.mkdir(parents=True, exist_ok=True)
    dmg = ctx.artefact(".dmg")
    if dmg.exists():
        dmg.unlink()

    ctx.runner.run(["hdiutil", "create", "-volname", f"Ginu {ctx.version}",
                    "-srcfolder", str(ctx.app_path), "-ov", "-format", "UDZO",
                    "-fs", "HFS+", str(dmg)],
                   stream=True,
                   why="UDZO over an already-compressed tree; §7.5's size budget")
    ctx.runner.run(["codesign", "--force", "--timestamp",
                    "--sign", ctx.fact("identity"), str(dmg)])
    ctx.runner.run(["xcrun", "notarytool", "submit", str(dmg),
                    "--keychain-profile", preflight.NOTARY_PROFILE, "--wait"],
                   stream=True,
                   why="the image is notarised separately from the app it contains")
    ctx.runner.run(["xcrun", "stapler", "staple", str(dmg)])
    ctx.runner.run(["xcrun", "stapler", "validate", str(dmg)])
    ctx.runner.run(["spctl", "--assess", "--type", "open",
                    "--context", "context:primary-signature", str(dmg)],
                   why="evidence, not proof — acceptance 1 is a fresh account")

    if ctx.rehearsal:
        dmg.write_bytes(b"rehearsal DMG\n" + b"\0" * 4096)
    ctx.remember(dmg=str(dmg), dmg_size=dmg.stat().st_size)
    ctx.say(f"{dmg.name}: {human(dmg.stat().st_size)}")


def pack_update_tarball(app: Path, tarball: Path) -> None:
    """Tar `app` for the updater with Python's tarfile, never macOS `tar`.

    bsdtar on a Mac writes an AppleDouble `._<name>` sibling for every file
    that carries an xattr, and the plugin drops the first path component of
    each entry — so a leading `._Ginu.app` becomes an empty path and the
    install dies before the bundle is swapped (0.3.3 shipped that way).
    tarfile writes the tree as-is: symlinks kept, no xattr pax headers.
    """
    def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    with tarfile.open(tarball, "w:gz") as tf:
        tf.add(app, arcname=app.name, filter=plain)


def step_update_artefact(ctx: Ctx) -> None:
    """8.11 + 8.12 — tar the **stapled** app, sign it, verify our own output.

    An `.app.tar.gz` made before stapling delivers an update that needs a
    network round trip to Apple before it will launch. That is exactly the
    surprise an update must not contain, so this step depends on the
    stapling having happened and says so if it has not.
    """
    if not ctx.state.get("facts", {}).get("app_stapled"):
        raise ReleaseError(
            "the update artefact is made from the stapled app, and this app "
            "has not been stapled. Resume from `notarise`.")
    ctx.dist_dir.mkdir(parents=True, exist_ok=True)
    tarball = ctx.artefact(".app.tar.gz")

    pack_update_tarball(ctx.app_path, tarball)

    sig_path = sign_update(ctx, tarball)
    signature = sig_path.read_text(encoding="utf-8").strip()
    _verify_own_signature(ctx, tarball, sig_path)
    ctx.remember(update_tarball=str(tarball), update_signature=signature,
                 update_size=tarball.stat().st_size)


def sign_update(ctx, artefact: Path) -> Path:
    """`tauri signer sign` over one update artefact; returns the `.sig`.

    Shared with `release_platform.py`, so the Windows installer is signed
    on this Mac by the same key in the same way as the Mac tarball — the
    key never leaves the login keychain for a build machine. `ctx` needs
    only `rehearsal`, `runner` and `repo_root`.
    """
    # The key reaches `tauri signer sign` and nothing else (design §8,
    # task 6.3): one child process, one call, and the dict carrying it is
    # dropped on the way out whether or not the signing succeeded.
    # A copy of the environment, for this one child process. It never
    # becomes this process's own environment and it is never written to a
    # file — design §8, and pyproject.toml:46-47's house rule.
    env = dict(os.environ)
    if not ctx.rehearsal:
        env["TAURI_SIGNING_PRIVATE_KEY"] = _keychain_secret(
            preflight.SIGNING_KEY_SERVICE)
        env["TAURI_SIGNING_PRIVATE_KEY_PASSWORD"] = _keychain_secret(
            preflight.SIGNING_KEY_PASSWORD_SERVICE)
    try:
        ctx.runner.run(["pnpm", "tauri", "signer", "sign", str(artefact)],
                       cwd=ctx.repo_root / "vori-desktop", env=env,
                       why="minisign over the update artefact (FR-19)")
    finally:
        env.pop("TAURI_SIGNING_PRIVATE_KEY", None)
        env.pop("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", None)
        del env

    sig_path = Path(str(artefact) + ".sig")
    if ctx.rehearsal:
        sig_path.write_text("untrusted comment: signature from tauri secret key\n"
                            "RWQrehearsal-not-a-real-signature\n", encoding="utf-8")
    if not sig_path.exists():
        raise ReleaseError(
            f"`tauri signer sign` produced no {sig_path.name}. Nothing "
            f"unsigned is published — FR-19 is the app's only defence "
            f"against a forged update.")
    return sig_path


def _updater_pubkey(ctx: Ctx) -> str | None:
    """The decoded contents of the `.pub` file `tauri.updater.conf.json` embeds
    (task 6.2) — one source of truth, read here and nowhere else.

    `None` only in a rehearsal: a missing or still-placeholder key says so
    and lets every step after this one keep exercising. A real release
    raises instead, because the entire point of task 6.2 is that a build
    is never published claiming to be signed when nothing real backs it.
    """
    conf = json.loads((ctx.repo_root / "vori-desktop" / "src-tauri"
                       / "tauri.updater.conf.json").read_text(encoding="utf-8"))
    pubkey = conf.get("plugins", {}).get("updater", {}).get("pubkey")
    if not pubkey or pubkey == preflight.UPDATER_PUBKEY_PLACEHOLDER:
        reason = ("has no plugins.updater.pubkey" if not pubkey else
                  "still carries the placeholder in plugins.updater.pubkey")
        message = (
            f"tauri.updater.conf.json {reason}, so the shipped app has nothing real "
            f"to verify an update against. Generate the keypair (task 6.1) "
            f"and embed the public half (task 6.2) before releasing.")
        if not ctx.rehearsal:
            raise ReleaseError(message)
        # A rehearsal says it and carries on, so the steps after this one
        # are still exercised. A real release stops here.
        ctx.say(f"NOT DONE YET: {message}")
        return None
    return pubkey if "\n" in pubkey else __import__("base64").b64decode(pubkey).decode()


def _verify_own_signature(ctx: Ctx, tarball: Path, sig_path: Path) -> None:
    """Catch a key/pubkey mismatch here, not on a user's Mac.

    The public half is embedded in `tauri.conf.json`, so this compares what
    was signed with what the shipped app will check against — the one
    failure mode a release cannot recover from after publication.
    """
    pubkey_text = _updater_pubkey(ctx)
    if pubkey_text is None:
        return  # rehearsal only; a real release already raised above
    if ctx.rehearsal:
        ctx.say("rehearsal: would verify the signature against the embedded pubkey")
        return
    pub_file = ctx.work / "embedded.pub"
    pub_file.write_text(pubkey_text, encoding="utf-8")
    # `tauri signer sign` writes the minisign signature base64-encoded;
    # minisign itself only reads the decoded form.
    raw_sig = sig_path.read_text(encoding="utf-8").strip()
    if not raw_sig.startswith("untrusted comment:"):
        sig_path = ctx.work / "embedded.sig"
        sig_path.write_bytes(__import__("base64").b64decode(raw_sig))
    ctx.runner.run(["minisign", "-Vm", str(tarball), "-x", str(sig_path),
                    "-p", str(pub_file)],
                   why="the key that signed it is the key the app trusts")


def _publish_updater_pubkey(ctx: Ctx) -> None:
    """6.2 — the public half, republished every release so the copy a
    third party can fetch never drifts from the key actually embedded in
    the bundle that was just built.

    Written outside `dist_dir` so `step_upload`'s per-version loop never
    also uploads it under the version-scoped prefix — this is the one
    artefact that is not version-scoped.
    """
    pubkey_text = _updater_pubkey(ctx)
    if pubkey_text is None:
        return
    pub_file = ctx.work / "vori-update.pub"
    pub_file.write_text(pubkey_text, encoding="utf-8")
    ctx.publisher.put("/releases/vori-update.pub", pub_file)
    ctx.say("published /releases/vori-update.pub")


def _keychain_secret(service: str, account: str | None = None) -> str:
    """`-a` only when an account is named — the update signing key's two
    items were filed under the login user, so the service alone addresses
    them (`release_preflight.SIGNING_KEY_SERVICE`)."""
    argv = ["security", "find-generic-password", "-s", service]
    if account is not None:
        argv += ["-a", account]
    argv.append("-w")
    proc = subprocess.run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        where = f"{service!r}" if account is None else f"{account!r} under {service!r}"
        raise ReleaseError(
            f"no keychain item {where}. "
            f"Preflight checks this exists; if you are resuming, it has been "
            f"removed since.")
    return proc.stdout.strip()


def step_checksums(ctx: Ctx) -> None:
    """8.13 — SHA256SUMS over every artefact, and a detached signature.

    The digests are computed in-process and written in `shasum -a 256`'s
    format, then handed back to `shasum -a 256 -c` to verify. Generating
    and verifying with the same tool would prove nothing; this way the file
    a third party will check is checked by the tool they will check it with
    (FR-20, acceptance 7).
    """
    ctx.dist_dir.mkdir(parents=True, exist_ok=True)
    notes_md = ctx.dist_dir / "notes.md"
    notes_md.write_text(notes.lift(ctx.version, ctx.changelog), encoding="utf-8")

    sums = ctx.dist_dir / "SHA256SUMS"
    artefacts = sorted(f for f in ctx.dist_dir.iterdir()
                       if f.is_file() and f.name not in ("SHA256SUMS", "SHA256SUMS.minisig"))
    sums.write_text("".join(f"{sha256_file(f)}  {f.name}\n" for f in artefacts),
                    encoding="utf-8")
    ctx.say(f"{len(artefacts)} artefacts checksummed")

    ctx.runner.run(["shasum", "-a", "256", "-c", "SHA256SUMS"], cwd=ctx.dist_dir,
                   why="the list is checked by the tool a verifier will use",
                   even_in_rehearsal=shutil.which("shasum") is not None)

    sig = ctx.dist_dir / "SHA256SUMS.minisig"
    sign_sums(ctx, sums, sig)

    checksums = {line.split("  ")[1]: line.split("  ")[0]
                 for line in sums.read_text(encoding="utf-8").splitlines() if line}
    ctx.remember(checksums=checksums, sums=str(sums), sums_sig=str(sig))


def sign_sums(ctx, sums: Path, sig: Path) -> None:
    """FR-20's detached signature over a checksum list, with the update key.

    Shared with `release_platform.py`, whose per-platform
    `SHA256SUMS-<key>` is signed exactly the same way. `ctx` needs only
    `rehearsal`, `runner` and `work`.
    """
    if ctx.rehearsal:
        ctx.runner.run(["minisign", "-Sm", str(sums)], why="FR-20's detached signature")
        sig.write_text("untrusted comment: rehearsal\nRWQrehearsal\n", encoding="utf-8")
    else:
        key_file = ctx.work / "minisign.key"
        try:
            secret = _keychain_secret(preflight.SIGNING_KEY_SERVICE).strip()
            # Stored in tauri's base64 form; minisign reads the decoded key file.
            if not secret.startswith("untrusted comment:"):
                secret = __import__("base64").b64decode(secret).decode()
            key_file.write_text(secret, encoding="utf-8")
            del secret
            os.chmod(key_file, 0o600)
            # `minisign -S` has no non-interactive password flag and does
            # not read `MINISIGN_PASSWORD` (checked against the real 0.12
            # binary) — it reads one line from stdin instead, so the
            # password goes there and nowhere else: never an argv (visible
            # to `ps`), never an env var (visible to the child's own
            # children), never a file.
            ctx.runner.run(
                ["minisign", "-Sm", str(sums), "-s", str(key_file)],
                input=_keychain_secret(
                    preflight.SIGNING_KEY_PASSWORD_SERVICE) + "\n",
                why="one key, one published public half, two uses")
        finally:
            # The private half exists as a file for the length of one
            # command and is removed even if that command failed.
            key_file.unlink(missing_ok=True)


def step_manifests(ctx: Ctx) -> None:
    """8.15 — both manifests from one structure, and retention.

    Runs before the gate, not after: four of the gate's checks take the
    manifest as input. See the module docstring.
    """
    version = ctx.version
    checksums = ctx.fact("checksums")
    dmg = Path(ctx.fact("dmg"))
    tarball = Path(ctx.fact("update_tarball"))

    platforms = {PLATFORM_KEY: rm.Platform(
        min_os=MIN_OS,
        installer=rm.Installer(
            url=f"{rm.release_prefix(version)}/{dmg.name}",
            sha256=checksums[dmg.name], size=dmg.stat().st_size, format="dmg"),
        update=rm.Update(
            url=f"{rm.release_prefix(version)}/{tarball.name}",
            sha256=checksums[tarball.name], size=tarball.stat().st_size,
            signature=ctx.fact("update_signature")),
    )}

    manifest, tauri, pruned = rm.build(
        version, notes.lift(version, ctx.changelog), platforms,
        previous=ctx.previous_manifest)

    (ctx.work / "latest").mkdir(parents=True, exist_ok=True)
    (ctx.work / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                            encoding="utf-8")
    (ctx.work / "latest" / "tauri.json").write_text(json.dumps(tauri, indent=2) + "\n",
                                                    encoding="utf-8")
    if ctx.previous_manifest is not None:
        (ctx.work / "previous-manifest.json").write_text(
            json.dumps(ctx.previous_manifest, indent=2) + "\n", encoding="utf-8")

    live = [r["version"] for r in manifest["releases"] if r["retained"]]
    ctx.say(f"{len(manifest['releases'])} releases in history, {len(live)} with live binaries")
    if pruned:
        ctx.say(f"binaries to delete (retention is {rm.RETAIN}): {', '.join(pruned)}")
    ctx.remember(manifest=str(ctx.work / "manifest.json"),
                 tauri_manifest=str(ctx.work / "latest" / "tauri.json"),
                 pruned_versions=pruned)


def step_gate(ctx: Ctx) -> None:
    """8.14 — nothing leaves the Mac until this passes."""
    # A rehearsal's artefacts are stand-ins and are genuinely not signed,
    # so check 6 would fail for a reason that says nothing about the
    # release. Same story for check 16: a rehearsal's runtime tree is
    # step_runtime's stand-in `vori/__init__.py`, never run through
    # step_prune's harden/compile (that step is itself skipped in
    # rehearsal — see its own docstring), so it is never sourceless. Both
    # are skipped by name, the gate prints the skip, and a real run passes
    # this to nobody.
    rehearsal_skips = ["--skip-check", "6", "--skip-check", "16", "--skip-check", "18",
                       "--skip-check", "19"] if ctx.rehearsal else []
    proc = ctx.runner.run(
        [sys.executable, str(GATE), str(ctx.app_path),
         "--manifest", ctx.fact("manifest"),
         "--tauri-manifest", ctx.fact("tauri_manifest"),
         "--dmg", ctx.fact("dmg"), "--platform", PLATFORM_KEY,
         "--update-tarball", ctx.fact("update_tarball"), *rehearsal_skips],
        capture=True, check=False, even_in_rehearsal=True,
        why="the hygiene gate, on the finished artefact")
    print(proc.stdout or "", end="")
    if proc.returncode != 0:
        raise ReleaseError(
            "the hygiene gate refused this release (above). Nothing has been "
            "tagged and nothing has been uploaded. The gate runs on the "
            "finished artefact by design, so a failure here does discard the "
            "build — preflight catches everything that can be caught early, "
            "and this catches the rest.\n"
            + (proc.stderr or "").strip())
    ctx.remember(gate_passed=True)


def step_tag(ctx: Ctx) -> None:
    """8.16 — only after the gate. A failed release leaves no tag."""
    if not ctx.state.get("facts", {}).get("gate_passed"):
        raise ReleaseError(
            "refusing to tag: the gate has not passed in this run. A tag is a "
            "claim that a version was released, and it must not exist for a "
            "build that was refused. Resume from `gate`.")
    ctx.runner.run(["git", "tag", "-a", f"v{ctx.version}",
                    "-m", f"Ginu {ctx.version}"], cwd=ctx.repo_root,
                   why="FR-2: one tag per release, after the gate")
    ctx.remember(tagged=f"v{ctx.version}")


def step_upload(ctx: Ctx) -> None:
    """8.17 — artefacts first, the two mutable manifests last.

    Manifest last is the whole publication model. Artefacts are immutable
    objects at version-scoped paths, so uploading them changes nothing a
    user can see; the release becomes real at exactly one moment, when
    `manifest.json` is replaced. A half-completed upload is therefore
    invisible rather than broken, and the rollback is re-publishing one
    object.
    """
    prefix = rm.release_prefix(ctx.version)
    for path in sorted(ctx.dist_dir.iterdir()):
        if path.is_file():
            ctx.publisher.put(f"{prefix}/{path.name}", path)
    ctx.say(f"{len(list(ctx.dist_dir.iterdir()))} immutable objects under {prefix}/")

    _publish_updater_pubkey(ctx)

    if os.environ.get("VORI_RELEASE_PIPELINE"):
        # D-SP-4, once it exists: the pipeline re-runs the gate against
        # what was actually uploaded and only then flips the manifests.
        ctx.say("handing the flip to the release pipeline (D-SP-4)")
        ctx.runner.run(["aws", "codepipeline", "start-pipeline-execution",
                        "--name", os.environ["VORI_RELEASE_PIPELINE"]],
                       why="re-gate from the bucket, then flip")
    else:
        ctx.say("D-SP-4 is not wired, so this command flips the manifests "
                "itself — the gate has run here and not against the CDN")
        ctx.publisher.put("/releases/manifest.json", Path(ctx.fact("manifest")))
        ctx.publisher.put("/releases/latest/tauri.json", Path(ctx.fact("tauri_manifest")))
        ctx.publisher.invalidate(["/releases/manifest.json", "/releases/latest/tauri.json"])

    previous = ctx.work / "previous-manifest.json"
    if previous.exists():
        print()
        print("  to roll this release back, re-publish the previous manifest:")
        print(f"    {ctx.publisher.rollback_command(previous)}")
    else:
        print()
        print("  this is the first release — there is no previous manifest to "
              "roll back to.")
    ctx.remember(published_to=ctx.publisher.describe())


def step_record(ctx: Ctx) -> None:
    """8.19 — one dated entry, with the sizes and costs actually incurred.

    Never a placeholder. Anything this command cannot measure it does not
    write: egress is what actually costs money and it is measured by the
    CloudFront alarm (D-SP-7) days later, not here, so the entry says where
    to read it rather than guessing a number.
    """
    dmg_size = ctx.fact("dmg_size")
    update_size = ctx.fact("update_size")
    retained = rm.RETAIN
    # S3 Standard, eu-west-2, $0.023/GB-month (R§8). Measured quantity ×
    # published unit price is a real number, not a placeholder.
    stored_gb = (dmg_size + update_size) / 1024**3
    storage_month = stored_gb * 0.023

    entry = (
        f"\n### {ctx.version} — {dt.date.today().isoformat()}\n\n"
        f"- installer (DMG, compressed): **{human(dmg_size)}** ({dmg_size} bytes)\n"
        f"- update artefact (`.app.tar.gz`): {human(update_size)} ({update_size} bytes)\n"
        f"- unpacked runtime tree: {human(ctx.state.get('facts', {}).get('runtime_bytes', 0))}"
        f" after pruning "
        f"{human(ctx.state.get('facts', {}).get('pruned_bytes', 0))}\n"
        f"- Mach-O files signed: {ctx.state.get('facts', {}).get('macho_count', 0)}\n"
        f"- storage cost of this release: ${storage_month:.3f}/month "
        f"(${storage_month * retained:.2f}/month once {retained} are retained)\n"
        f"- notarisation: two submissions, no per-submission charge\n"
        f"- egress: not measurable here. Read it from the CloudFront egress "
        f"alarm and metrics (D-SP-7) once the release has been live a week.\n")

    if ctx.rehearsal:
        (ctx.work / "runbook-entry.md").write_text(entry, encoding="utf-8")
        ctx.say("rehearsal: the runbook entry was written to "
                + show(ctx.work / "runbook-entry.md"))
        print(entry)
        return

    if not RUNBOOK.exists():
        raise ReleaseError(
            f"{RUNBOOK} does not exist; the per-release record has nowhere "
            f"to go (task 8.19, NFR Cost).")
    with RUNBOOK.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    ctx.say(f"appended one dated entry to {RUNBOOK.relative_to(ctx.repo_root)}")


# ---------------------------------------------------------------------------
# The ordered list
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Step:
    name: str
    title: str
    fn: Callable[[Ctx], None]


STEPS: list[Step] = [
    Step("preflight", "Preflight", step_preflight),
    Step("version", "Version of record", step_version),
    Step("web", "Build the web bundle", step_web),
    Step("runtime", "Vendor and populate the interpreter", step_runtime),
    Step("prune", "Prune the runtime tree", step_prune),
    Step("helper", "Build the AEC helper", step_helper),
    Step("tmux", "Build the bundled tmux", step_tmux),
    Step("app", "Build the app bundle", step_app),
    Step("sign", "Sign, inside-out", step_sign),
    Step("notarise", "Notarise and staple the app", step_notarise),
    Step("dmg", "Build, sign, notarise and staple the DMG", step_dmg),
    Step("update-artefact", "Build and sign the update artefact", step_update_artefact),
    Step("checksums", "Checksums and their signature", step_checksums),
    Step("manifests", "Build both manifests", step_manifests),
    Step("gate", "The hygiene gate", step_gate),
    Step("tag", "Tag the release", step_tag),
    Step("upload", "Publish, manifest last", step_upload),
    Step("record", "Record size and cost", step_record),
]

STEP_NAMES = [s.name for s in STEPS]


def make_publisher(args, ctx_work: Path, runner: Runner) -> Publisher:
    bucket = args.bucket or os.environ.get("VORI_RELEASES_BUCKET")
    if bucket is None:
        if not args.dry_run:
            return NoPublisher()
        bucket = f"file://{ctx_work / 'rehearsal-bucket'}"
    if bucket.startswith("file://"):
        root = Path(bucket[len("file://"):])
        root.mkdir(parents=True, exist_ok=True)
        return LocalPublisher(root)
    return S3Publisher(bucket.replace("s3://", ""), args.distribution_id, runner)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cut a Ginu release: build, sign, notarise, gate, publish.")
    parser.add_argument("version", help="the version to release, e.g. 0.2.0")
    parser.add_argument("--dry-run", action="store_true",
                        help="rehearse every step; run no external tool, touch "
                             "no network, tag nothing, publish nothing")
    parser.add_argument("--resume-from", choices=STEP_NAMES, default=None,
                        help="start at this step, reusing the recorded state")
    parser.add_argument("--stop-after", choices=STEP_NAMES, default=None,
                        help="stop cleanly after this step")
    parser.add_argument("--bucket", default=None,
                        help="s3://… or file://… (a directory standing in for one)")
    parser.add_argument("--distribution-id", default=None,
                        help="CloudFront distribution to invalidate on publish")
    parser.add_argument("--previous-manifest", type=Path, default=None,
                        help="the manifest currently live; omit on the first release")
    parser.add_argument("--changelog", type=Path, default=REPO_ROOT / "CHANGELOG.md")
    parser.add_argument("--build-dir", type=Path, default=REPO_ROOT / "build")
    args = parser.parse_args(argv)
    # Steps print as they go and a failure prints to stderr; unbuffered so
    # the two interleave in the order they actually happened.
    sys.stdout.reconfigure(line_buffering=True)

    work = args.build_dir / "release" / args.version
    work.mkdir(parents=True, exist_ok=True)
    runner = Runner(rehearsal=args.dry_run, log_path=work / "commands.log")

    state_path = work / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    if state.get("version") not in (None, args.version):
        print(f"error: {state_path} is a run of {state['version']}, not "
              f"{args.version}. Remove it or pick the other version.",
              file=sys.stderr)
        return 2
    state["version"] = args.version
    state.setdefault("completed", [])
    state.setdefault("facts", {})

    try:
        publisher = make_publisher(args, work, runner)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    previous = None
    if args.previous_manifest is not None:
        previous = json.loads(args.previous_manifest.read_text(encoding="utf-8"))

    reaches_upload = (args.stop_after is None
                      or STEP_NAMES.index(args.stop_after) >= STEP_NAMES.index("upload"))
    ctx = Ctx(version=args.version, repo_root=REPO_ROOT, build_dir=args.build_dir,
              rehearsal=args.dry_run, runner=runner, publisher=publisher,
              state=state, changelog=args.changelog, previous_manifest=previous,
              reaches_upload=reaches_upload)

    start = STEP_NAMES.index(args.resume_from) if args.resume_from else 0
    end = STEP_NAMES.index(args.stop_after) + 1 if args.stop_after else len(STEPS)

    banner = f"Ginu {args.version}" + ("  —  REHEARSAL, nothing leaves this Mac" if args.dry_run else "")
    print(f"\n{banner}\n{'=' * len(banner)}")
    if start:
        print(f"resuming from `{args.resume_from}`; steps before it are not re-run")
    print()

    for index, step in enumerate(STEPS):
        label = f"[{index + 1:>2}/{len(STEPS)}] {step.title}"
        if index < start:
            print(f"{label} ... skipped (resumed past)")
            continue
        if index >= end:
            print(f"{label} ... not reached (--stop-after {args.stop_after})")
            continue
        print(f"{label}")
        try:
            step.fn(ctx)
        except ReleaseError as exc:
            print(f"\nrelease refused at step `{step.name}`:\n\n{exc}\n", file=sys.stderr)
            print(f"nothing after this step has run. Fix it and re-run with "
                  f"--resume-from {step.name}.", file=sys.stderr)
            ctx.save()
            return 1
        except Exception as exc:  # noqa: BLE001 — the state must still be saved
            print(f"\nrelease failed at step `{step.name}`: {exc!r}\n", file=sys.stderr)
            ctx.save()
            raise
        if step.name not in state["completed"]:
            state["completed"].append(step.name)
        ctx.save()

    print(f"\ndone. State in {show(state_path)}"
          + ("  (rehearsal: nothing was published)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
