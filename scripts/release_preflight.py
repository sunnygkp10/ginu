#!/usr/bin/env python3
"""Preflight for `scripts/release.py` (design §10.2, tasks.md 8.1).

Every refusal in this file exists to happen in the first five seconds,
because the alternative is finding out forty minutes into a notarisation
round. Each one names the problem *and* the fix — a refusal a person has to
go and research is only half a refusal.

**The world lives behind `Probes`.** Nothing here shells out directly; it
all goes through one object, so a test can hand the whole set of checks a
fake world and assert each refusal independently without a Developer ID
certificate, a keychain, an AWS account or a network. That is the only
reason these checks are testable at all on a machine that cannot do a real
release.

Secrets are probed for **existence, never read**. `security
find-generic-password` without `-w` says whether the item is there and
prints nothing sensitive; the release command reads the value itself, into
the environment, for exactly one step (design §8, tasks.md 6.3).
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_notes as notes  # noqa: E402
import sync_version  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The keychain items the release command reads, by service and account.
#: Named here rather than in the command so the runbook, preflight and the
#: signing step cannot disagree about where the key lives.
NOTARY_PROFILE = "vori-notary"
#: How long `notarytool history` gets before the probe gives up and reports
#: the profile as not working — seconds, not the app-specific-password grace
#: period notarytool itself has none of.
NOTARY_PROFILE_TIMEOUT = 30
#: The update signing key (task 6.1). One item per secret, addressed by
#: service alone: `security add-generic-password -s <service> -w` files the
#: item under the login user, so there is no account name to name here. The
#: two items were stored and read back by these names.
SIGNING_KEY_SERVICE = "vori-update-signing-key"
SIGNING_KEY_PASSWORD_SERVICE = "vori-update-signing-password"

#: D-SP-3. The ARN is never written into this repo — it is read from the
#: environment, which is also how the credential itself arrives.
PUBLISH_ROLE_ENV = "VORI_PUBLISH_ROLE_ARN"

#: task 6.1/6.2. Sits in `plugins.updater.pubkey` in
#: `vori-desktop/src-tauri/tauri.updater.conf.json` until the user generates the real
#: keypair (an operator action, never done by an agent) and drops the
#: public half in as one line. Unmistakable on sight — no valid minisign
#: public key contains a space or a colon — and checked for verbatim so a
#: release can never ship claiming to be signed when nothing real backs it.
UPDATER_PUBKEY_PLACEHOLDER = (
    "REPLACE-WITH-REAL-MINISIGN-PUBLIC-KEY: task 6.1 generates it "
    "(`pnpm tauri signer generate`), task 6.2 is putting the .pub file's "
    "base64 contents here instead of this sentence")

REQUIRED_TOOLS = ("git", "xcrun", "swiftc", "uv", "pnpm", "minisign", "shasum")

#: Design §10.2. The runtime tree alone is ~1.5 GB and the DMG is built
#: beside it; 10 GB is the number the design names.
MIN_FREE_BYTES = 10 * 1024 * 1024 * 1024


@dataclasses.dataclass(frozen=True)
class Refusal:
    check: str
    problem: str
    fix: str

    def render(self) -> str:
        return f"{self.check}: {self.problem}\n    fix: {self.fix}"


class Probes:
    """The real world. Every method is read-only."""

    def __init__(self, repo_root: Path = REPO_ROOT,
                 changelog: Path | None = None,
                 build_dir: Path | None = None):
        self.repo_root = repo_root
        self.changelog = changelog or (repo_root / "CHANGELOG.md")
        self.build_dir = build_dir or (repo_root / "build")

    # -- source ---------------------------------------------------------
    def operator_identity_hits(self) -> list[tuple[str, int | None, str]]:
        import leak_gate
        import operator_identity
        return (operator_identity.scan_source(self.repo_root)
                + leak_gate.scan(self.repo_root))

    # -- git ------------------------------------------------------------
    def git(self, *args: str) -> tuple[int, str]:
        proc = subprocess.run(
            ["git", *args], cwd=self.repo_root,
            capture_output=True, text=True)
        return proc.returncode, (proc.stdout + proc.stderr).strip()

    def working_tree_dirty(self) -> bool:
        code, out = self.git("status", "--porcelain")
        return code != 0 or bool(out)

    def current_branch(self) -> str:
        _, out = self.git("rev-parse", "--abbrev-ref", "HEAD")
        return out

    def tag_exists_locally(self, tag: str) -> bool:
        code, _ = self.git("rev-parse", "-q", "--verify", f"refs/tags/{tag}")
        return code == 0

    def tag_exists_on_origin(self, tag: str) -> bool | None:
        """True, False, or None when origin could not be reached."""
        code, out = self.git("ls-remote", "--tags", "origin", tag)
        if code != 0:
            return None
        return bool(out)

    # -- the toolchain --------------------------------------------------
    def which(self, tool: str) -> str | None:
        return shutil.which(tool)

    def codesigning_identities(self) -> list[str]:
        proc = subprocess.run(
            ["security", "find-identity", "-v", "-p", "codesigning"],
            capture_output=True, text=True)
        if proc.returncode != 0:
            return []
        return [m.group(1) for m in
                re.finditer(r'\d+\)\s+\w+\s+"([^"]+)"', proc.stdout)]

    def keychain_item_exists(self, service: str, account: str | None = None) -> bool:
        """`-a` only when an account is named — the update signing key was
        filed under the login user with no account name."""
        argv = ["security", "find-generic-password", "-s", service]
        if account is not None:
            argv += ["-a", account]
        proc = subprocess.run(argv, capture_output=True, text=True)
        return proc.returncode == 0

    def notary_profile_works(self, profile: str) -> bool:
        """Whether `xcrun notarytool` can actually use this profile.

        Not a keychain lookup: `xcrun notarytool
        history --keychain-profile vori-notary` succeeds on this machine
        while `security find-generic-password -s com.apple.gke.notary.tool
        -a vori-notary` reports MISSING — notarytool does not file the
        profile there, or not only there, so that probe was checking a
        location that says nothing about whether the profile works. This
        runs the same command notarisation itself runs, so a working
        profile passes and an expired app-specific password is caught here
        instead of forty minutes into a real submission.
        """
        try:
            proc = subprocess.run(
                ["xcrun", "notarytool", "history", "--keychain-profile", profile],
                capture_output=True, text=True, timeout=NOTARY_PROFILE_TIMEOUT)
        except (subprocess.TimeoutExpired, OSError):
            return False
        return proc.returncode == 0

    # -- the outside world ----------------------------------------------
    def publish_role_arn(self) -> str | None:
        import os
        return os.environ.get(PUBLISH_ROLE_ENV) or None

    def can_assume_publish_role(self, arn: str) -> str | None:
        """None if the role assumes cleanly, else the error to show."""
        if shutil.which("aws") is None:
            return "`aws` is not on PATH"
        proc = subprocess.run(
            ["aws", "sts", "assume-role", "--role-arn", arn,
             "--role-session-name", "vori-release-preflight",
             "--duration-seconds", "900", "--output", "text",
             "--query", "AssumedRoleUser.Arn"],
            capture_output=True, text=True)
        if proc.returncode != 0:
            return proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "assume-role failed"
        return None

    def free_bytes(self, path: Path) -> int:
        target = path
        while not target.exists():
            target = target.parent
        return shutil.disk_usage(target).free

    # -- the repo -------------------------------------------------------
    def version_of_record(self) -> str:
        return sync_version.version_of_record()

    def updater_pubkey(self) -> str | None:
        conf_path = (self.repo_root / "vori-desktop" / "src-tauri"
                    / "tauri.updater.conf.json")
        if not conf_path.exists():
            return None
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
        return conf.get("plugins", {}).get("updater", {}).get("pubkey")

    def updater_endpoints(self) -> list[str] | None:
        conf_path = (self.repo_root / "vori-desktop" / "src-tauri"
                    / "tauri.updater.conf.json")
        if not conf_path.exists():
            return None
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
        return conf.get("plugins", {}).get("updater", {}).get("endpoints")


# ---------------------------------------------------------------------------
# The checks. Each returns a Refusal or None; none of them has side effects.
# ---------------------------------------------------------------------------


def check_clean_tree(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    if p.working_tree_dirty():
        return Refusal(
            "clean tree",
            "the working tree has uncommitted changes",
            "commit or discard them — a release must be reproducible from "
            "the tag, and a tag over a dirty tree is not")
    return None


def check_on_main(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    branch = p.current_branch()
    if branch != "main":
        return Refusal(
            "on main",
            f"HEAD is on {branch!r}, not main",
            "`git checkout main` — releases are cut from main so the tag and "
            "the history a user can read agree")
    return None


def check_version_is_semver(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    if not notes.is_semver(version):
        return Refusal(
            "version is SemVer",
            f"{version!r} is not a valid SemVer version",
            "pass a version like 0.2.0 — no `v` prefix, three components, "
            "no leading zeroes")
    return None


def check_version_moves_forward(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    if not notes.is_semver(version):
        return None  # already refused above; do not report the same fault twice
    current = p.version_of_record()
    if not notes.is_semver(current):
        return Refusal(
            "version moves forward",
            f"vori/__init__.py carries {current!r}, which is not SemVer",
            "fix vori/__init__.py's __version__ before releasing")
    if notes.semver_key(version) <= notes.semver_key(current):
        return Refusal(
            "version moves forward",
            f"{version} is not greater than the current {current}",
            f"pick a version above {current}, or check you meant to release "
            f"at all — vori/__init__.py is the version of record")
    return None


def check_tag_is_free(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    tag = f"v{version}"
    if p.tag_exists_locally(tag):
        return Refusal(
            "tag is free",
            f"the tag {tag} already exists locally",
            f"a released version is never re-cut. Pick the next version, or "
            f"if this tag is a mistake, `git tag -d {tag}` first")
    on_origin = p.tag_exists_on_origin(tag)
    if on_origin is None:
        if rehearsal:
            return None
        return Refusal(
            "tag is free",
            "could not reach origin to check whether the tag is already published",
            "check the network, or `git fetch --tags` and look — releasing "
            "over a tag that exists on origin is how two builds end up "
            "claiming the same version")
    if on_origin:
        return Refusal(
            "tag is free",
            f"the tag {tag} already exists on origin",
            f"that version has been released. Pick the next one")
    return None


def check_release_notes(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    """FR-13's first of two enforcement points (design §6)."""
    if not notes.is_semver(version):
        # "no `## [v0.2.0]` section" is a true statement and a misleading
        # one — the fault is the `v`, and check_version_is_semver has it.
        return None
    try:
        notes.lift(version, p.changelog)
    except notes.NotesRefused as exc:
        first, _, rest = str(exc).partition(". ")
        return Refusal("release notes", first, rest.strip() or "see CHANGELOG.md")
    return None


def check_tour_tags(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    """Every Added or Changed bullet says what a what's-new tour points at,
    or says `none` (guided-tours design §5). Fixed and Security are exempt.
    Runs again in the hygiene gate (check 9), on the manifest's notes."""
    if not notes.is_semver(version):
        return None
    try:
        body = notes.lift(version, p.changelog)
    except notes.NotesRefused:
        return None     # check_release_notes already names that fault
    missing = notes.untagged_bullets(body)
    if not missing:
        return None
    first = missing[0].text
    first = first if len(first) <= 70 else first[:67] + "…"
    return Refusal(
        "tour tags",
        f"{len(missing)} Added/Changed bullet(s) in {version} carry no tour "
        f"tag — first: \"{first}\"",
        "end each with <!-- tour: <surface> -->, <!-- tour: anchor=<name> -->, "
        "or <!-- tour: none --> if it is not worth pointing at")


def check_operator_identity(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    """The source layer of the operator-identity gate: no string constant
    or data file under vori/ names the operator. Runs on the plain source,
    so it sees the prompt constants the build later veils."""
    hits = p.operator_identity_hits()
    if not hits:
        return None
    path, line, msg = hits[0]
    where = f"{path}:{line}" if line else path
    return Refusal(
        "operator identity",
        f"{len(hits)} place(s) in shipped source name the operator — first: {where}: {msg}",
        "remove it (python3 scripts/operator_identity.py --source and "
        "python3 scripts/leak_gate.py list them all); "
        "a deliberate exception goes in build/operator-identity-allow.txt")


def check_developer_id(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    identities = p.codesigning_identities()
    if not any("Developer ID Application" in i for i in identities):
        return Refusal(
            "Developer ID",
            "no `Developer ID Application` identity in the keychain"
            + (f" (found: {', '.join(identities)})" if identities else ""),
            "enrol in the Apple Developer Program and install the "
            "certificate — nothing in this release can be signed or "
            "notarised without it (tasks.md 0.1)")
    return None


def check_notary_profile(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    if not p.notary_profile_works(NOTARY_PROFILE):
        return Refusal(
            "notary profile",
            f"`xcrun notarytool history --keychain-profile {NOTARY_PROFILE}` "
            f"did not succeed",
            f"`xcrun notarytool store-credentials {NOTARY_PROFILE} "
            f"--apple-id <id> --team-id <team> --password <app-specific>`. "
            f"This runs the same command notarisation itself runs, so an "
            f"expired app-specific password is caught here rather than forty "
            f"minutes into a real submission")
    return None


def check_signing_key(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    missing = [
        service for service in (SIGNING_KEY_SERVICE, SIGNING_KEY_PASSWORD_SERVICE)
        if not p.keychain_item_exists(service)]
    if missing:
        return Refusal(
            "update signing key",
            f"not in the keychain: {', '.join(missing)}",
            f"`security add-generic-password -s <service> -w` for each. "
            f"Generate the keypair first with `pnpm tauri signer generate` "
            f"(tasks.md 6.1). Losing this key permanently ends in-app updates "
            f"for every existing install — keep the second copy off this "
            f"machine")
    return None


def check_updater_pubkey(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    """Task 6.2. An unsigned-but-claimed-signed build is refused here,
    never shipped and discovered on a user's Mac."""
    pubkey = p.updater_pubkey()
    if not pubkey:
        return Refusal(
            "updater public key",
            "vori-desktop/src-tauri/tauri.updater.conf.json has no "
            "plugins.updater.pubkey",
            "generate the keypair (task 6.1: `pnpm tauri signer generate`) "
            "and embed the public half (task 6.2) — without it the shipped "
            "app has nothing to verify an update against")
    if pubkey == UPDATER_PUBKEY_PLACEHOLDER:
        return Refusal(
            "updater public key",
            "plugins.updater.pubkey is still the placeholder text",
            "task 6.1 has not happened yet, or its output was never "
            "dropped in: generate the keypair, keep the private half in "
            "the keychain, and replace the placeholder with the public "
            "half's base64")
    return None


def check_updater_endpoints(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    """Without this, `app.updater()` returns `Err(EmptyEndpoints)` on every
    installed build and no in-app update ever downloads
    (tauri-plugin-updater's `UpdaterBuilder::build()`). Checked here so a
    build with nothing to update itself from is never the first thing to
    find that out."""
    endpoints = p.updater_endpoints()
    if not endpoints:
        return Refusal(
            "updater endpoints",
            "vori-desktop/src-tauri/tauri.updater.conf.json has no "
            "plugins.updater.endpoints",
            'add plugins.updater.endpoints, e.g. '
            '["https://ginu.ai/releases/latest/tauri.json"] — without it '
            "every shipped build's updater has nothing to check against and "
            "every in-app update fails")
    return None


def check_tools(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    missing = [t for t in REQUIRED_TOOLS if p.which(t) is None]
    if missing:
        return Refusal(
            "toolchain",
            f"missing from PATH: {', '.join(missing)}",
            "install them before starting — `swiftc` in particular goes "
            "missing after an Xcode update and would otherwise fail three "
            "steps in")
    return None


def check_publish_credential(version: str, p: Probes, *, rehearsal: bool,
                              reaches_upload: bool = True) -> Refusal | None:
    """D-SP-3. Not provided in a laptop-assumable form at design time.

    Only relevant when this run will actually reach `upload` — a
    `--stop-after` before it (building the .app for a local look, say)
    never touches the credential, so refusing over it here would stop a
    run for a reason that step will never hit.
    """
    if not reaches_upload:
        return None
    arn = p.publish_role_arn()
    if arn is None:
        if rehearsal:
            return None
        return Refusal(
            "publish credential",
            f"{PUBLISH_ROLE_ENV} is not set, so there is no scoped publish "
            f"role to assume",
            f"export {PUBLISH_ROLE_ENV} to the role server-platform "
            f"publishes for this (dependency D-SP-3). Until that role exists "
            f"in a form a laptop can assume, run with --dry-run and publish "
            f"by hand")
    error = p.can_assume_publish_role(arn)
    if error:
        return Refusal(
            "publish credential",
            f"cannot assume {arn}: {error}",
            "check the credentials in the keychain and the role's trust "
            "policy — the upload step cannot recover from this later")
    return None


def check_disk_space(version: str, p: Probes, *, rehearsal: bool) -> Refusal | None:
    free = p.free_bytes(p.build_dir)
    if free < MIN_FREE_BYTES:
        return Refusal(
            "disk space",
            f"{free / 1024**3:.1f} GB free on the build volume, under the "
            f"{MIN_FREE_BYTES / 1024**3:.0f} GB a release needs",
            "free some space — the runtime tree is ~1.5 GB, and the app, "
            "the DMG and the update tarball are each about that again")
    return None


CHECKS = (
    check_version_is_semver,
    check_version_moves_forward,
    check_clean_tree,
    check_on_main,
    check_tag_is_free,
    check_release_notes,
    check_tour_tags,
    check_operator_identity,
    check_developer_id,
    check_notary_profile,
    check_signing_key,
    check_updater_pubkey,
    check_updater_endpoints,
    check_tools,
    check_publish_credential,
    check_disk_space,
)

#: Checks that only matter if the run will actually reach the `upload`
#: step — a `--stop-after` before it must not refuse over them. Named here,
#: not inferred from a signature, so a future publish-only check has one
#: obvious place to be added.
PUBLISH_ONLY_CHECKS = frozenset({check_publish_credential})


def run(version: str, probes: Probes | None = None, *,
        rehearsal: bool = False, reaches_upload: bool = True) -> list[Refusal]:
    """Every refusal, not just the first.

    Reporting one at a time would mean a person fixes one thing, re-runs,
    and waits again — so preflight says everything it knows in one pass.
    `rehearsal` (the command's --dry-run) waives only the two checks about
    reaching the outside world, and waives nothing about the repo.
    `reaches_upload` is the same idea for `--stop-after`: a run that stops
    before `upload` never needs the publish credential, so it is not
    refused over one it will never use.
    """
    p = probes or Probes()
    found = []
    for check in CHECKS:
        kwargs = {"rehearsal": rehearsal}
        if check in PUBLISH_ONLY_CHECKS:
            kwargs["reaches_upload"] = reaches_upload
        refusal = check(version, p, **kwargs)
        if refusal is not None:
            found.append(refusal)
    return found
