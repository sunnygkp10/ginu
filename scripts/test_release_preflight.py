#!/usr/bin/env python3
"""release_preflight.py — every refusal, proven one at a time (tasks.md 8.1).

The point of preflight is that it refuses. So each check gets a world in
which everything is fine except the one thing it guards, and the test
asserts two properties every time: **exactly that one refusal fires**, and
**the refusal names the fix**. A preflight that refuses for the wrong
reason costs as much as one that does not refuse at all.

The whole outside world is a `FakeProbes` — no Developer ID certificate, no
keychain, no AWS account and no network is touched by this file.

Run:  python3 scripts/test_release_preflight.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_preflight as pre  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "changelog"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeProbes(pre.Probes):
    """A world in which a release would succeed, until a test breaks one thing."""

    def __init__(self, tmp: Path, **overrides):
        super().__init__(repo_root=tmp, changelog=FIXTURES / "good.md", build_dir=tmp)
        self.dirty = False
        self.branch = "main"
        self.local_tags: set[str] = set()
        self.origin_tags: set[str] | None = {"v0.1.0"}
        self.identities = ["Developer ID Application: the user (TEAMID)"]
        self.notary_ok = True
        self.keychain = {
            (pre.SIGNING_KEY_SERVICE, None),
            (pre.SIGNING_KEY_PASSWORD_SERVICE, None),
        }
        self.tools = set(pre.REQUIRED_TOOLS)
        self.role_arn = "arn:aws:iam::fake:role/publish"
        self.role_error: str | None = None
        self.free = 50 * 1024**3
        self.current_version = "0.1.0"
        self.pubkey = "RWQfakepublickeyfakepublickeyfakepublickeyfakepublickeyfake="
        self.endpoints = ["https://ginu.ai/releases/latest/tauri.json"]
        self.identity_hits: list = []
        for k, v in overrides.items():
            setattr(self, k, v)

    def working_tree_dirty(self): return self.dirty
    def current_branch(self): return self.branch
    def tag_exists_locally(self, tag): return tag in self.local_tags
    def tag_exists_on_origin(self, tag):
        return None if self.origin_tags is None else tag in self.origin_tags
    def which(self, tool): return f"/usr/bin/{tool}" if tool in self.tools else None
    def codesigning_identities(self): return list(self.identities)
    def keychain_item_exists(self, service, account=None): return (service, account) in self.keychain
    def notary_profile_works(self, profile): return self.notary_ok
    def publish_role_arn(self): return self.role_arn
    def can_assume_publish_role(self, arn): return self.role_error
    def free_bytes(self, path): return self.free
    def version_of_record(self): return self.current_version
    def updater_pubkey(self): return self.pubkey
    def updater_endpoints(self): return self.endpoints
    def operator_identity_hits(self): return list(self.identity_hits)


def only(refusals: list[pre.Refusal], name: str) -> pre.Refusal | None:
    matched = [r for r in refusals if r.check == name]
    return matched[0] if len(matched) == 1 else None


def expect_one(tmp: Path, version: str, name: str, needle: str,
               alongside: int = 0, **world) -> None:
    """One broken thing produces one refusal — `alongside` names how many
    other refusals are genuinely true of the same world, so a cascade can
    never hide inside a loose assertion."""
    refusals = pre.run(version, FakeProbes(tmp, **world))
    r = only(refusals, name)
    rendered = " | ".join(x.check for x in refusals)
    check(f"{name}: refuses, and nothing unexpected does",
          r is not None and len(refusals) == 1 + alongside, rendered)
    if r is None:
        return
    check(f"{name}: names the fix", needle in r.fix or needle in r.problem, r.render())


# ---------------------------------------------------------------------------


def test_clean_run():
    print("a world where everything is fine")
    with tempfile.TemporaryDirectory() as td:
        refusals = pre.run("0.2.0", FakeProbes(Path(td)))
        check("nothing refuses", refusals == [], " | ".join(r.render() for r in refusals))


def test_each_refusal():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        print("the repo's own state")
        expect_one(tmp, "0.2.0", "clean tree", "commit or discard", dirty=True)
        expect_one(tmp, "0.2.0", "on main", "git checkout main", branch="task/whatever")
        expect_one(tmp, "0.2.0", "tag is free", "git tag -d", local_tags={"v0.2.0"})
        expect_one(tmp, "0.2.0", "tag is free", "Pick the next one", origin_tags={"v0.2.0"})

        print("the operator's identity in shipped source")
        expect_one(tmp, "0.2.0", "operator identity", "operator-identity-allow",
                   identity_hits=[("vori/x.py", 3, "operator identity 'Robin'")])

        print("the version itself")
        # An invalid version string is one fault. It must not also produce
        # "no `## [v0.2.0]` section" — a true statement about a misleading
        # thing, when the fault is the `v`.
        expect_one(tmp, "v0.2.0", "version is SemVer", "no `v` prefix")
        expect_one(tmp, "0.2", "version is SemVer", "three components")
        # 0.1.0 is the current version and was released, so its tag is on
        # origin: two refusals, both true, both named.
        expect_one(tmp, "0.1.0", "version moves forward", "0.1.0",
                   alongside=1, origin_tags={"v0.1.0"})
        # 0.0.9 is valid SemVer that goes backwards and has no changelog
        # section — again two true faults, not a cascade from one.
        expect_one(tmp, "0.0.9", "version moves forward", "greater", alongside=1)
        refusals = pre.run("0.0.9", FakeProbes(tmp))
        check("...the second being the missing notes",
              only(refusals, "release notes") is not None,
              " | ".join(r.check for r in refusals))

        print("the release notes (FR-13, first of two enforcement points)")
        refusals = pre.run("0.2.0", FakeProbes(tmp, changelog=FIXTURES / "empty-notes.md"))
        r = only(refusals, "release notes")
        check("an empty section refuses in preflight", r is not None, " | ".join(x.check for x in refusals))
        check("...naming the version", r is not None and "0.2.0" in r.render(), r.render() if r else "")
        refusals = pre.run("0.3.0", FakeProbes(tmp, changelog=FIXTURES / "good.md", current_version="0.2.0"))
        r = only(refusals, "release notes")
        check("a missing section refuses too", r is not None)

        print("what's-new tour tags (guided-tours design §5)")
        cl = tmp / "untagged.md"
        cl.write_text(
            "## [0.2.0] — 2026-09-22\n\n### Added\n\n"
            "- A thing you can see now.\n"
            "- A thing tagged. <!-- tour: profile -->\n"
            "- A thing not worth showing. <!-- tour: none -->\n\n"
            "### Fixed\n\n- A fix, never tagged.\n", encoding="utf-8")
        refusals = pre.run("0.2.0", FakeProbes(tmp, changelog=cl))
        r = only(refusals, "tour tags")
        check("an untagged Added bullet refuses the release",
              r is not None and len(refusals) == 1, " | ".join(x.check for x in refusals))
        check("...naming the bullet and the fix",
              r is not None and "A thing you can see now" in r.problem and "tour: none" in r.fix,
              r.render() if r else "")
        check("...counting only the untagged one",
              r is not None and r.problem.startswith("1 "), r.render() if r else "")
        cl.write_text(
            "## [0.2.0] — 2026-09-22\n\n### Fixed\n\n- A fix, untagged.\n\n"
            "### Security\n\n- Closed a hole, untagged.\n", encoding="utf-8")
        check("Fixed and Security bullets are exempt",
              pre.run("0.2.0", FakeProbes(tmp, changelog=cl)) == [])

        print("signing, notarisation and the update key")
        expect_one(tmp, "0.2.0", "Developer ID", "Apple Developer Program", identities=[])
        expect_one(tmp, "0.2.0", "Developer ID", "Apple Developer Program",
                   identities=["Apple Development: the user (TEAMID)"])
        expect_one(tmp, "0.2.0", "notary profile", "notarytool store-credentials",
                   notary_ok=False)
        expect_one(tmp, "0.2.0", "update signing key", "second copy off this machine",
                   keychain=set())
        refusals = pre.run("0.2.0", FakeProbes(tmp, keychain={
            (pre.SIGNING_KEY_SERVICE, None)}))
        r = only(refusals, "update signing key")
        check("a key present but its password missing still refuses",
              r is not None and pre.SIGNING_KEY_PASSWORD_SERVICE in r.problem,
              r.render() if r else "")

        print("the updater public key (task 6.2)")
        expect_one(tmp, "0.2.0", "updater public key", "task 6.1", pubkey=None)
        expect_one(tmp, "0.2.0", "updater public key", "task 6.1", pubkey="")
        expect_one(tmp, "0.2.0", "updater public key", "placeholder",
                   pubkey=pre.UPDATER_PUBKEY_PLACEHOLDER)

        print("the updater endpoints — without them every installed build's updater fails")
        expect_one(tmp, "0.2.0", "updater endpoints", "plugins.updater.endpoints", endpoints=None)
        expect_one(tmp, "0.2.0", "updater endpoints", "plugins.updater.endpoints", endpoints=[])

        print("the toolchain")
        expect_one(tmp, "0.2.0", "toolchain", "swiftc", tools=set(pre.REQUIRED_TOOLS) - {"swiftc"})
        expect_one(tmp, "0.2.0", "toolchain", "minisign", tools=set(pre.REQUIRED_TOOLS) - {"minisign"})
        refusals = pre.run("0.2.0", FakeProbes(tmp, tools=set()))
        r = only(refusals, "toolchain")
        check("all missing tools are named in one refusal, not one refusal each",
              r is not None and all(t in r.problem for t in pre.REQUIRED_TOOLS),
              r.render() if r else "")

        print("the publish credential (D-SP-3) and the disk")
        expect_one(tmp, "0.2.0", "publish credential", pre.PUBLISH_ROLE_ENV, role_arn=None)
        expect_one(tmp, "0.2.0", "publish credential", "trust policy",
                   role_error="AccessDenied: not authorized to perform sts:AssumeRole")
        expect_one(tmp, "0.2.0", "disk space", "free some space", free=3 * 1024**3)


def test_publish_credential_only_refuses_when_reaching_upload():
    print("--stop-after before `upload` never needs the publish credential")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        refusals = pre.run("0.2.0", FakeProbes(tmp, role_arn=None), reaches_upload=False)
        check("no publish credential is fine when the run stops before upload",
              refusals == [], " | ".join(r.check for r in refusals))
        refusals = pre.run("0.2.0", FakeProbes(tmp, role_arn=None,
                                                role_error="AccessDenied"),
                           reaches_upload=False)
        check("...even a broken one — the run will never try to assume it",
              refusals == [], " | ".join(r.check for r in refusals))
        refusals = pre.run("0.2.0", FakeProbes(tmp, role_arn=None), reaches_upload=True)
        check("...and refuses once the run does reach upload (the default)",
              only(refusals, "publish credential") is not None,
              " | ".join(r.check for r in refusals))


def test_everything_wrong_at_once():
    print("every refusal in one pass")
    with tempfile.TemporaryDirectory() as td:
        refusals = pre.run("0.2.0", FakeProbes(
            Path(td), dirty=True, branch="wip", local_tags={"v0.2.0"},
            identities=[], keychain=set(), tools=set(), role_arn=None, free=0))
        names = {r.check for r in refusals}
        check("preflight reports everything it knows, not just the first fault",
              len(refusals) >= 8, str(sorted(names)))
        check("every refusal carries a fix", all(r.fix for r in refusals))
        check("every refusal renders on two lines",
              all(r.render().count("\n") == 1 for r in refusals))


def test_rehearsal_waives_only_the_outside_world():
    print("--dry-run waives the outside world and nothing else")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        refusals = pre.run("0.2.0", FakeProbes(tmp, role_arn=None), rehearsal=True)
        check("no publish credential is fine in a rehearsal", refusals == [],
              " | ".join(r.check for r in refusals))
        refusals = pre.run("0.2.0", FakeProbes(tmp, origin_tags=None), rehearsal=True)
        check("an unreachable origin is fine in a rehearsal", refusals == [],
              " | ".join(r.check for r in refusals))
        refusals = pre.run("0.2.0", FakeProbes(tmp, origin_tags=None))
        check("...and refuses in a real run", only(refusals, "tag is free") is not None)

        for world, name in (({"dirty": True}, "clean tree"),
                            ({"identities": []}, "Developer ID"),
                            ({"keychain": set()}, "update signing key"),
                            ({"changelog": FIXTURES / "empty-notes.md"}, "release notes")):
            refusals = pre.run("0.2.0", FakeProbes(tmp, **world), rehearsal=True)
            check(f"a rehearsal still refuses on {name}",
                  any(r.check == name for r in refusals),
                  " | ".join(r.check for r in refusals))


def main() -> int:
    test_clean_run()
    test_each_refusal()
    test_publish_credential_only_refuses_when_reaching_upload()
    test_everything_wrong_at_once()
    test_rehearsal_waives_only_the_outside_world()
    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
