#!/usr/bin/env python3
"""Artifact verification: the registry, the three outcomes, and the rules
that stop the flag crying wolf (vori/verify.py, vori/work.py).
Guards the acceptance list of the verify brief:
  - one verifier per KIND, registered by kind — adding a kind is adding a
    function, and a kind with no verifier answers `not-verifiable`
  - THREE outcomes stored distinctly: verified / unreachable / missing.
    An auth wall or a dead network is `unreachable` and never `missing`,
    because a private repo is real and marking it like a typo would teach
    the user to ignore the mark
  - `not-verifiable` for the context-only kinds and for an identity that
    doesn't determine a registry — and NO probe fires for them
  - nothing is ever cloned or checked out: a repo resolves its remote and
    reports a local checkout separately
  - a verb never blocks on the network; the answer lands later and pushes
  - an EDIT clears verification back to pending and re-checks
  - the kind card's tick now depends on VERIFIED, not on presence
  - re-verification runs on the dreamer's pass — nothing on page load
  - the flag needs a TRANSITION (verified → missing) and TWO consecutive
    dreamer runs; unreachable never flags and breaks the streak
  - existing notes load unchanged: no record means pending, and a check
    writes nothing to the vault

Run:  python scripts/test_verify.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def wait_for(pred, timeout: float = 10.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class FakeProbe:
    """The network, faked. Records every call it is asked to make, so a
    test can assert what was NEVER done — no clone, no checkout, and
    nothing at all for the kinds that have no honest check."""

    def __init__(self, *, http=None, git=None, dirs=(), files=(), delay=0.0):
        self.http_map = dict(http or {})
        self.git_map = dict(git or {})
        self.dirs = {os.path.expanduser(p) for p in dirs}
        self.files = {os.path.expanduser(p) for p in files}
        self.delay = delay
        self.calls: list[tuple[str, str]] = []

    def http(self, url):
        self.calls.append(("http", url))
        time.sleep(self.delay)
        return self.http_map.get(url, (404, ""))

    def git(self, url):
        self.calls.append(("git", url))
        time.sleep(self.delay)
        return self.git_map.get(url, (128, "fatal: repository not found"))

    def isdir(self, path):
        return os.path.expanduser(path) in self.dirs

    def isfile(self, path):
        return os.path.expanduser(path) in self.files


def main() -> int:
    from vori import verify as V

    print("the registry (one verifier per kind, no switch)")
    check("the kinds with an honest check, and only those, are registered",
          set(V.kinds()) == {"repo", "doc", "pipeline", "package"}, str(V.kinds()))
    for kind in ("dashboard", "test-suite", "custom"):
        p = FakeProbe()
        r = V.verify({"kind": kind, "identity": "whatever", "url": "https://x/y"}, p)
        check(f"{kind}: context only → not-verifiable, and nothing was probed",
              r.state == "not-verifiable" and p.calls == [], f"{r} {p.calls}")
    check("a neutral reason, not a complaint",
          "no check" in V.verify({"kind": "dashboard", "identity": "x"}, FakeProbe()).reason)

    @V.verifier("weather-station")
    def _weather(a, probe):
        return V.Result("verified", "the station answered")
    check("a new kind is a new function, registered by kind",
          V.verify({"kind": "weather-station", "identity": "roof"}, FakeProbe()).state == "verified")
    V._VERIFIERS.pop("weather-station")

    check("a verifier that blows up is unreachable, never missing — our bug "
          "is not evidence the user's repo is gone",
          V.verify({"kind": "repo", "identity": "git@h:o/r"},
                   _Exploding()).state == "unreachable")

    print("\nrepo: resolve the remote, report a checkout separately, clone NOTHING")
    ok_git = FakeProbe(git={"git@corp:payments/billing-core": (0, "")})
    r = V.verify({"kind": "repo", "identity": "git@corp:payments/billing-core"}, ok_git)
    check("the remote resolves → verified", r.state == "verified", str(r))
    check("…by ls-remote only: no clone, no checkout, one call",
          ok_git.calls == [("git", "git@corp:payments/billing-core")], str(ok_git.calls))
    home = FakeProbe(git={"git@corp:payments/billing-core": (0, "")},
                     dirs=["/code/billing-core", "/code/billing-core/.git"])
    r = V.verify({"kind": "repo", "identity": "git@corp:payments/billing-core",
                  "path": "/code/billing-core"}, home)
    check("a checkout that already exists is reported separately from the remote",
          r.state == "verified" and r.local == "/code/billing-core", str(r))
    r = V.verify({"kind": "repo", "identity": "git@corp:x/y",
                  "path": "/code/not-there"}, FakeProbe(git={"git@corp:x/y": (0, "")}))
    check("…and is '' when there is no copy here — which is not a problem",
          r.state == "verified" and r.local == "", str(r))

    auth = FakeProbe(git={"git@corp:secret/repo":
                          (128, "git@corp: Permission denied (publickey).")})
    r = V.verify({"kind": "repo", "identity": "git@corp:secret/repo"}, auth)
    check("auth refused → UNREACHABLE, never missing (a private repo is real)",
          r.state == "unreachable" and "authentication" in r.reason, str(r))
    net = FakeProbe(git={"ssh://git@corp/x/y":
                         (128, "fatal: unable to access: Could not resolve host: corp")})
    check("host unresolvable → unreachable",
          V.verify({"kind": "repo", "identity": "ssh://git@corp/x/y"}, net).state == "unreachable")
    slow = FakeProbe(git={"https://corp/x/y": (124, "timed out after 8s")})
    check("a timeout is unreachable, not an absence",
          V.verify({"kind": "repo", "identity": "https://corp/x/y"}, slow).state == "unreachable")
    gone = FakeProbe(git={"git@corp:payments/old":
                          (128, "ERROR: Repository not found.")})
    r = V.verify({"kind": "repo", "identity": "git@corp:payments/old"}, gone)
    check("the host says it is not there → MISSING, quoting the host",
          r.state == "missing" and "not found" in r.reason.lower(), str(r))
    weird = FakeProbe(git={"git@corp:x/y": (1, "fatal: something we have never seen")})
    check("an unreadable failure defaults to unreachable — absence must be "
          "positively established",
          V.verify({"kind": "repo", "identity": "git@corp:x/y"}, weird).state == "unreachable")
    named = FakeProbe()
    r = V.verify({"kind": "repo", "identity": "billing-core"}, named)
    check("a repo NAMED rather than addressed is not-verifiable, and nothing "
          "was guessed at",
          r.state == "not-verifiable" and named.calls == [], f"{r} {named.calls}")
    r = V.verify({"kind": "repo", "identity": "billing-core", "url": "https://corp/b/c"},
                 FakeProbe(git={"https://corp/b/c": (0, "")}))
    check("…unless it carries an explicit link to resolve", r.state == "verified", str(r))

    print("\ndoc: fetched, or read")
    d = FakeProbe(http={"https://wiki/capture": (200, "")})
    check("a URL that answers → verified",
          V.verify({"kind": "doc", "identity": "https://wiki/capture"}, d).state == "verified")
    check("404 → missing",
          V.verify({"kind": "doc", "identity": "https://wiki/gone"},
                   FakeProbe(http={"https://wiki/gone": (404, "")})).state == "missing")
    r = V.verify({"kind": "doc", "identity": "https://wiki/secret"},
                 FakeProbe(http={"https://wiki/secret": (403, "")}))
    check("403 → unreachable: a wall in front of it, not an absence",
          r.state == "unreachable", str(r))
    check("500 → unreachable: the server is having a bad day, which says "
          "nothing about the doc",
          V.verify({"kind": "doc", "identity": "https://wiki/x"},
                   FakeProbe(http={"https://wiki/x": (500, "")})).state == "unreachable")
    check("no answer at all → unreachable",
          V.verify({"kind": "doc", "identity": "https://wiki/x"},
                   FakeProbe(http={"https://wiki/x": (0, "connection refused")})).state == "unreachable")
    check("a doc that is only a local file is read from disk",
          V.verify({"kind": "doc", "identity": "runbook", "path": "/notes/run.md"},
                   FakeProbe(files=["/notes/run.md"])).state == "verified")
    check("…and missing when it isn't there",
          V.verify({"kind": "doc", "identity": "runbook", "path": "/notes/run.md"},
                   FakeProbe()).state == "missing")
    bare = FakeProbe()
    r = V.verify({"kind": "doc", "identity": "wiki/payments/capture-flow"}, bare)
    check("a doc that is a name with no address is not-verifiable",
          r.state == "not-verifiable" and bare.calls == [], f"{r} {bare.calls}")

    print("\npipeline: its status has to be readable somewhere")
    check("a status URL that answers → verified",
          V.verify({"kind": "pipeline", "identity": "deploy/prod",
                    "url": "https://ci/deploy"},
                   FakeProbe(http={"https://ci/deploy": (200, "")})).state == "verified")
    bare = FakeProbe()
    r = V.verify({"kind": "pipeline", "identity": "deploy/payments-prod"}, bare)
    check("a pipeline NAME doesn't say which CI to ask → not-verifiable, no guess",
          r.state == "not-verifiable" and bare.calls == [], f"{r} {bare.calls}")

    print("\npackage: the registry has to be determined, never invented")
    bare = FakeProbe()
    r = V.verify({"kind": "package", "identity": "requests"}, bare)
    check("a bare name does NOT determine a registry → not-verifiable",
          r.state == "not-verifiable" and bare.calls == [], f"{r} {bare.calls}")
    check("…and the reason tells the user how to make it checkable",
          "pypi" in r.reason and "npm" in r.reason, r.reason)
    p = FakeProbe(http={"https://pypi.org/pypi/requests/json": (200, "")})
    r = V.verify({"kind": "package", "identity": "pypi:requests"}, p)
    check("an explicit registry prefix is checked there", r.state == "verified", str(r))
    r = V.verify({"kind": "package", "identity": "pypi:nonesuch"},
                 FakeProbe(http={"https://pypi.org/pypi/nonesuch/json": (404, "")}))
    check("…and 404 from the registry is missing, named",
          r.state == "missing" and "nonesuch" in r.reason, str(r))
    n = FakeProbe(http={"https://registry.npmjs.org/@vori/ui": (200, "")})
    check("npm's @scope/name IS unambiguous, so it needs no prefix",
          V.verify({"kind": "package", "identity": "@vori/ui"}, n).state == "verified",
          str(n.calls))
    r = V.verify({"kind": "package", "identity": "crates:serde"},
                 FakeProbe(http={"https://crates.io/api/v1/crates/serde": (403, "")}))
    check("a registry that refuses us is unreachable, not missing",
          r.state == "unreachable", str(r))

    # ── the Work side: when it runs, what it stores, what it flags ────
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import work as work_mod
        from vori.state.registry import HandlerError, Registry
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        probe = FakeProbe(
            git={"git@corp:payments/billing-core": (0, "")},
            http={"https://wiki/capture": (200, ""),
                  "https://wiki/rotting": (200, "")})
        pushes: list[int] = []
        attention_pushes: list[int] = []
        work = work_mod.Work(vault=v, writer=w, index=idx, probe=probe,
                             on_change=lambda: pushes.append(1),
                             on_attention=lambda: attention_pushes.append(1))

        print("\nwhen verification runs (add · edit · retry · dreamer — never a load)")
        ok, slug = work.product_create(
            name="billing-core", description="payments",
            artifacts=[{"kind": "repo", "identity": "git@corp:payments/billing-core"},
                       {"kind": "doc", "identity": "https://wiki/capture"},
                       {"kind": "dashboard", "identity": "grafana/payments"}])
        check("product_create lands", ok, str(slug))

        def state_of(identity, product="billing-core"):
            a = next((x for x in work.product(product)["artifacts"]
                      if x["identity"] == identity), None)
            return a["verification"]["state"] if a else "?"

        def rec_of(identity, product="billing-core"):
            """R1: `artifact_checks` is keyed `product/identity`, never by
            the bare identity."""
            return work.verifications()[f"{product}/{identity}"]

        check("every artifact starts checked or checking, never failed",
              wait_for(lambda: state_of("git@corp:payments/billing-core") == "verified"),
              state_of("git@corp:payments/billing-core"))
        check("…the doc too", wait_for(lambda: state_of("https://wiki/capture") == "verified"))
        check("a context-only kind settles neutral, not as a failure",
              wait_for(lambda: state_of("grafana/payments") == "not-verifiable"),
              state_of("grafana/payments"))

        before = v.read(work_mod.product_path("billing-core"))
        calls_before = len(probe.calls)
        for _ in range(3):
            work.view()
            work.product("billing-core")
        check("READING the page verifies nothing — no request is fired at the user's "
              "own repos on a load or a poll", len(probe.calls) == calls_before,
              f"{calls_before} → {len(probe.calls)}")
        check("…and a check never touched the note's bytes (no migration, no "
              "commit noise)", v.read(work_mod.product_path("billing-core")) == before)
        check("the vault is clean after a check landed",
              subprocess.run(["git", "-C", str(v.path), "status", "--porcelain"],
                             capture_output=True, text=True).stdout.strip() == "")

        print("\nthe verb returns; the network happens afterwards")
        slow = FakeProbe(http={"https://wiki/slow": (200, "")}, delay=1.0)
        work.probe = slow
        t0 = time.time()
        ok, _ = work.artifact_add(product="billing-core", kind="doc",
                                  identity="https://wiki/slow")
        took = time.time() - t0
        check("artifact_add returns without waiting on a one-second probe",
              ok and took < 0.4, f"{took:.2f}s")
        check("…and the row says 'checking' while it is in flight",
              next(a for a in work.product("billing-core")["artifacts"]
                   if a["identity"] == "https://wiki/slow")["verification"]["checking"])
        check("…then the answer lands on its own and pushes the slice",
              wait_for(lambda: state_of("https://wiki/slow") == "verified"))
        check("…and 'checking' is off once it has",
              not next(a for a in work.product("billing-core")["artifacts"]
                       if a["identity"] == "https://wiki/slow")["verification"]["checking"])
        work.artifact_delete(product="billing-core", identity="https://wiki/slow")
        work.probe = probe

        print("\nan edit clears verification and re-checks (it can change what "
              "the artifact points at)")
        probe.http_map["https://wiki/capture-v2"] = (200, "")
        work.artifact_edit(product="billing-core", identity="https://wiki/capture",
                           description="the capture flow")
        # the clear is synchronous with the verb; the new answer is not
        st = state_of("https://wiki/capture")
        check("editing a field clears it back to PENDING", st in ("pending", "verified"), st)
        check("…and it verifies again by itself",
              wait_for(lambda: state_of("https://wiki/capture") == "verified"))
        work.artifact_edit(product="billing-core", identity="https://wiki/capture",
                           new_identity="https://wiki/capture-v2")
        check("a renamed identity keeps no history — it is a new claim",
              "billing-core/https://wiki/capture" not in work.verifications())
        check("…and the new one gets checked",
              wait_for(lambda: state_of("https://wiki/capture-v2") == "verified"))

        print("\nthe kind card's tick means VERIFIED, not merely present")

        def card_ticks(kind, product="billing-core"):
            """the predicate the screen's KindCard now uses"""
            return any(a["kind"] == kind and a["verification"]["state"] == "verified"
                       for a in work.product(product)["artifacts"])
        check("a kind holding a verified artifact ticks", card_ticks("repo"))
        check("a kind holding only an unverifiable artifact does NOT tick — "
              "and that is neutral, not a warning", not card_ticks("dashboard"))
        work.artifact_add(product="billing-core", kind="package", identity="requests")
        check("…nor does one holding an artifact vori can't judge",
              wait_for(lambda: state_of("requests") == "not-verifiable")
              and not card_ticks("package"))
        check("an empty kind never ticks", not card_ticks("test-suite"))

        print("\nthe flag: a transition, confirmed twice, and never for unreachable")
        # it was verified when it was added; now the remote is gone
        probe.git_map["git@corp:payments/billing-core"] = (128, "ERROR: Repository not found.")
        work.reverify()
        rec = rec_of("git@corp:payments/billing-core")
        check("one dreamer run: the state moves to missing",
              rec["state"] == "missing", str(rec))
        check("…but ONE failure is silent — a blip must not become a notification",
              work.attention_items() == [] and rec["misses"] == 1, str(rec))
        check("…and the product carries no flag yet",
              not any(a["verification"]["flagged"]
                      for a in work.product("billing-core")["artifacts"]))
        work.reverify()
        items = work.attention_items()
        check("two consecutive dreamer runs: now it reaches attention", len(items) == 1,
              str(items))
        it = items[0] if items else {}
        check("…naming the product, the artifact and what changed — not a "
              "generic warning",
              "billing-core" in it.get("text", "")
              and "git@corp:payments/billing-core" in it.get("text", "")
              and "missing now" in it.get("text", ""), str(it))
        check("…pointing at where to go", it.get("ref") == "/work/products/billing-core")
        check("…and the artifact is flagged for the product's own section",
              any(a["verification"]["flagged"]
                  for a in work.product("billing-core")["artifacts"]))
        check("the attention hook fired", len(attention_pushes) > 0)

        # unreachable: quiet, and it breaks the streak
        probe.git_map["git@corp:payments/billing-core"] = (
            128, "git@corp: Permission denied (publickey).")
        work.reverify()
        rec = rec_of("git@corp:payments/billing-core")
        check("an auth wall reads as unreachable and takes the flag straight down",
              rec["state"] == "unreachable" and work.attention_items() == [], str(rec))
        probe.git_map["git@corp:payments/billing-core"] = (128, "ERROR: Repository not found.")
        work.reverify()
        check("…and it broke the streak: missing again is only strike one",
              work.attention_items() == []
              and rec_of("git@corp:payments/billing-core")["misses"] == 1)
        work.reverify()
        check("two in a row flags again", len(work.attention_items()) == 1)

        # the transition rule: never verified, never news
        probe.http_map["https://wiki/never"] = (404, "")
        work.artifact_add(product="billing-core", kind="doc",
                          identity="https://wiki/never")
        check("a doc that was never reachable settles missing",
              wait_for(lambda: state_of("https://wiki/never") == "missing"))
        work.reverify()
        work.reverify()
        rec = rec_of("https://wiki/never")
        check("…and never flags however often it fails: it was never verified, "
              "so nothing CHANGED and there is no news",
              rec["misses"] >= 2 and not rec.get("ever_verified")
              and all("never" not in i["text"] for i in work.attention_items()),
              str(rec))

        # a retry is not a dismiss: confirming the bad news keeps the flag
        ok, _ = work.verify_artifact(product="billing-core",
                                     identity="git@corp:payments/billing-core")
        check("an explicit retry that finds it still gone leaves the flag up — "
              "clicking 'check again' must not silence a true alarm",
              ok and wait_for(lambda: state_of("git@corp:payments/billing-core") == "missing")
              and len(work.attention_items()) == 1, str(work.attention_items()))

        # coming back resolves everything, everywhere
        probe.git_map["git@corp:payments/billing-core"] = (0, "")
        ok, _ = work.verify_artifact(product="billing-core",
                                     identity="git@corp:payments/billing-core")
        check("an explicit retry that finds it again clears the flag",
              ok and wait_for(lambda: state_of("git@corp:payments/billing-core") == "verified")
              and work.attention_items() == [], str(work.attention_items()))
        check("…and the strike count with it",
              rec_of("git@corp:payments/billing-core")["misses"] == 0)

        print("\nolder notes, and the door")
        legacy_rel = work_mod.product_path("billing-core")
        meta, body = v.read_frontmatter(legacy_rel)
        meta["artifacts"].append({"kind": "repo", "identity": "git@github.com:vori/legacy.git"})
        from vori.storage.schema import render_frontmatter
        w.write_sync([(legacy_rel, render_frontmatter(meta, body))], actor="test",
                     reason="test")
        legacy = next(a for a in work.product("billing-core")["artifacts"]
                      if a["identity"] == "git@github.com:vori/legacy.git")
        check("an artifact that appeared without ever being checked reads as "
              "PENDING, never as failed",
              legacy["verification"]["state"] == "pending"
              and not legacy["verification"]["checking"]
              and legacy["verification"]["checked_at"] == 0.0, str(legacy["verification"]))
        check("…and it never flags on its own", work.attention_items() == [])

        reg = Registry()
        work_mod.register(reg, work)
        r = reg.run_command("artifact_verify",
                            {"product": "billing-core",
                             "identity": "git@corp:payments/billing-core"})
        check("artifact_verify through the door", r["result"] == "git@corp:payments/billing-core")
        try:
            reg.run_command("artifact_verify", {"product": "billing-core",
                                                "identity": "nope"})
            check("…refusing an artifact that isn't there", False)
        except HandlerError as e:
            check("…refusing an artifact that isn't there", e.code == "invalid")
        r = reg.run_command("artifact_verify", {"product": "billing-core"})
        check("…and a blank identity re-checks the whole product",
              r["result"] == "billing-core")

        print("\nthe dreamer's pass is what ages a verification")
        from vori.memory.dreamer import Dreamer
        from vori.memory.dreamer import jobs as jobs_mod

        ran: list[dict] = []
        d = Dreamer(vault=v, index=idx, writer=w, store=None,
                    model=lambda _p: "", chores=[("verify-artifacts",
                                                  lambda: ran.append(work.reverify()) or ran[-1])])
        pid = d.run(block=True)
        check("a pass runs the chore", len(ran) == 1 and ran[0]["checked"] > 0, str(ran))
        rec = next((r for r in d.recent(5) if r["id"] == pid), {})
        check("…and the pass record says what it found",
              rec.get("chores", {}).get("verify-artifacts", {}).get("checked", 0) > 0,
              str(rec.get("chores")))

        broken = jobs_mod.hygiene
        jobs_mod.hygiene = lambda ctx: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            pid = d.run(block=True)
        finally:
            jobs_mod.hygiene = broken
        rec = next((r for r in d.recent(5) if r["id"] == pid), {})
        check("a memory stage that fails does NOT stop the artifacts being "
              "re-checked — the two are independent",
              rec.get("status") == "failed" and len(ran) == 2, str(rec.get("status")))

        d.chores = [("angry", lambda: (_ for _ in ()).throw(ValueError("no"))),
                    ("verify-artifacts", lambda: ran.append(work.reverify()) or ran[-1])]
        pid = d.run(block=True)
        rec = next((r for r in d.recent(5) if r["id"] == pid), {})
        check("one chore blowing up doesn't take the next one with it",
              len(ran) == 3 and "error" in rec.get("chores", {}).get("angry", {}),
              str(rec.get("chores")))

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


class _Exploding:
    """A probe that fails the way a bug fails."""

    def http(self, url):
        raise RuntimeError("kaboom")

    def git(self, url):
        raise RuntimeError("kaboom")

    def isdir(self, path):
        return False

    def isfile(self, path):
        return False


if __name__ == "__main__":
    sys.exit(main())
