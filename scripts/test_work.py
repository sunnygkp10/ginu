#!/usr/bin/env python3
"""The Work section over a real scratch vault.

Guards the acceptance list of the work-section brief, runtime half:
  - a product made twice with the same words is the same bytes (O5)
  - identity is never a path (D8); a repo is matched to a clone by remote
  - "where are we" is never stored: the stage files ARE the state (D3),
    and deleting one moves the state back
  - the design carries an assumptions section (D12)
  - the active project persists per machine outside the vault (D10),
    resolves by name, and asks when two match
  - tasks.md is truth: a finish ticks its box (D5)
  - archive is a frontmatter flip (O3), the registry door answers with
    the same results as the direct calls (D9)

Run:  .venv/bin/python scripts/test_work.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

# Artifact verification is off here: it would fire real git ls-remote and
# HTTP at the fictional remotes below, and this suite is about the verbs
# and the vault, not the network. Verification has its own suite with an
# injected probe — scripts/test_verify.py.
os.environ["VORI_VERIFY"] = "0"

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class _FakeProbe:
    """The network, faked — the same shape `scripts/test_verify.py` uses.
    Verification is off for this suite (VORI_VERIFY=0 above); the R1 block
    turns it on for a handful of calls against this, and never a socket."""

    def __init__(self, *, http=None, git=None):
        self.http_map = dict(http or {})
        self.git_map = dict(git or {})

    def http(self, url):
        return self.http_map.get(url, (404, ""))

    def git(self, url):
        return self.git_map.get(url, (128, "fatal: repository not found"))

    def isdir(self, path):
        return os.path.isdir(os.path.expanduser(path))

    def isfile(self, path):
        return os.path.isfile(os.path.expanduser(path))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import streams as streams_mod
        from vori import work as work_mod
        from vori.config import CFG
        from vori.state.registry import HandlerError, Registry
        from vori.storage import bootstrap, paths, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        print("_derive_browse_url (Change 1: a link derived from a repo remote, never guessed)")
        d = work_mod._derive_browse_url
        check("scp-style remote → https browse url",
              d("git@github.com:owner/repo.git") == "https://github.com/owner/repo", d("git@github.com:owner/repo.git"))
        check("ssh:// remote", d("ssh://git@corp.example/org/repo") == "https://corp.example/org/repo",
              d("ssh://git@corp.example/org/repo"))
        check("https:// remote strips the .git suffix",
              d("https://github.com/owner/repo.git") == "https://github.com/owner/repo", d("https://github.com/owner/repo.git"))
        check("a bare name is not a remote shape — no link rather than a guess", d("billing-core") == "", d("billing-core"))
        check("bare host/org/repo (no scheme, no userinfo) isn't confident enough either",
              d("github.com/owner/repo") == "", d("github.com/owner/repo"))
        check("empty identity derives nothing", d("") == "")

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)

        # a clone to be matched by remote, one level under a scan root
        code = pathlib.Path(tmp) / "code"
        clone = code / "billing-core"
        clone.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(clone)], check=True)
        subprocess.run(["git", "-C", str(clone), "remote", "add", "origin",
                        "git@corp:payments/billing-core.git"], check=True)
        (clone / "README.md").write_text("# billing-core\n")

        board: dict[str, int] = {}
        changes = []
        work = work_mod.Work(vault=v, writer=w, index=idx, scan_roots=[str(code)],
                             board_open=lambda slug: board.get(slug, 0),
                             on_change=lambda: changes.append(1))

        print("products")
        ok, slug = work.product_create(
            name="billing-core", description="Everything the payments team owns.",
            artifacts=[{"kind": "repo", "identity": "https://corp/payments/billing-core"},
                       {"kind": "doc", "identity": "wiki/payments/capture-flow"}],
            build_test="make test-fast")
        check("product_create lands", ok and slug == "billing-core", str(slug))
        first = v.read(work_mod.product_path("billing-core"))
        # the same words again, in a second vault → the same bytes (O5)
        with tempfile.TemporaryDirectory() as tmp2:
            os.environ["VORI_HOME"] = tmp2
            v2 = bootstrap.start(skip_lock=True).vault
            idx2 = Index.load_or_rebuild(v2)
            w2 = VaultWriter(v2, index=idx2, content_lint=secrets.lint_content)
            work2 = work_mod.Work(vault=v2, writer=w2, index=idx2)
            work2.product_create(
                name="billing-core", description="Everything the payments team owns.",
                artifacts=[{"kind": "repo", "identity": "https://corp/payments/billing-core"},
                           {"kind": "doc", "identity": "wiki/payments/capture-flow"}],
                build_test="make test-fast")
            check("form and sentence: identical bytes through one verb",
                  v2.read(work_mod.product_path("billing-core")) == first)
        os.environ["VORI_HOME"] = tmp
        ok, why = work.product_create(name="bad", artifacts=[{"kind": "repo", "identity": "~/code/x"}])
        check("a path is refused as an identity (D8)", not ok and "never a path" in why, why)
        p = work.product("billing-core")
        repo = next(a for a in p["artifacts"] if a["kind"] == "repo")
        check("the repo is matched to its clone by remote, https vs ssh alike",
              repo["path"] == str(clone), repo["path"])
        check("kind is a promise", p["artifacts"][1]["promise"] == "fetched and diffed on change")
        ok, _ = work.artifact_add(product="billing-core", kind="pipeline",
                                  identity="deploy/payments-prod")
        check("artifact_add appends", ok and len(work.product("billing-core")["artifacts"]) == 3)
        ok, why = work.artifact_add(product="billing-core", kind="pipeline",
                                    identity="deploy/payments-prod")
        check("…and refuses a duplicate", not ok)
        got = work.artifact_readme("billing-core", "https://corp/payments/billing-core")
        check("the scratchpad gets the clone's readme", got is not None and "billing-core" in got["text"])

        print("artifact display fields (Change 1: name/url/description are presentation only)")
        ok, _ = work.artifact_add(product="billing-core", kind="repo",
                                  identity="git@github.com:vori/website.git",
                                  name="Website", description="the marketing site")
        check("add carries the new optional fields", ok)
        added = next(a for a in work.product("billing-core")["artifacts"]
                    if a["identity"] == "git@github.com:vori/website.git")
        check("name shown as given", added["name"] == "Website")
        check("no explicit url → derived from the repo remote",
              added["url"] == "https://github.com/vori/website", added["url"])
        check("identity is untouched by the new fields", added["identity"] == "git@github.com:vori/website.git")
        ok, _ = work.artifact_edit(product="billing-core", identity="git@github.com:vori/website.git",
                                   url="https://vori.dev", description="")
        edited = next(a for a in work.product("billing-core")["artifacts"]
                     if a["identity"] == "git@github.com:vori/website.git")
        check("edit sets an explicit url, overriding the derived one", ok and edited["url"] == "https://vori.dev", edited["url"])
        check("edit clears description with an empty string", edited["description"] == "")
        check("a field left out of the edit (None) stays as it was", edited["name"] == "Website")
        ok, _ = work.artifact_delete(product="billing-core", identity="git@github.com:vori/website.git")
        check("cleanup", ok)

        # a note written before name/url/description existed: no migration on
        # read, it just loads with them absent
        legacy_rel = work_mod.product_path("billing-core")
        legacy_meta, legacy_body = v.read_frontmatter(legacy_rel)
        legacy_meta["artifacts"].append({"kind": "repo", "identity": "git@github.com:vori/legacy.git"})
        from vori.storage.schema import render_frontmatter as _render_fm
        w.write_sync([(legacy_rel, _render_fm(legacy_meta, legacy_body))], actor="test", reason="test")
        legacy = next(a for a in work.product("billing-core")["artifacts"]
                     if a["identity"] == "git@github.com:vori/legacy.git")
        check("a legacy artifact with none of the new fields still loads cleanly",
              legacy["name"] == "" and legacy["description"] == "", str(legacy))
        check("…and still derives a url for a repo", legacy["url"] == "https://github.com/vori/legacy", legacy["url"])
        ok, _ = work.artifact_delete(product="billing-core", identity="git@github.com:vori/legacy.git")
        check("cleanup", ok)

        print("custom kinds: product-scoped, named by the screen's + card (prodcards)")
        ok, err = work.artifact_add(product="billing-core", kind="custom", identity="fraud-model-v3")
        check("a custom kind needs a name — no bare 'custom' card", not ok and "name" in err, err)
        ok, _ = work.artifact_add(product="billing-core", kind="custom", identity="fraud-model-v3",
                                  custom_type="ml models", name="Fraud model v3")
        check("named, it adds like any other kind", ok)
        added = next(a for a in work.product("billing-core")["artifacts"] if a["identity"] == "fraud-model-v3")
        check("custom_type carried through", added["custom_type"] == "ml models", added)
        ok, err = work.artifact_edit(product="billing-core", identity="fraud-model-v3", custom_type="")
        check("clearing the type on an edit that leaves it kind=custom is refused", not ok and "name" in err, err)
        ok, _ = work.artifact_edit(product="billing-core", identity="fraud-model-v3", custom_type="risk models")
        edited = next(a for a in work.product("billing-core")["artifacts"] if a["identity"] == "fraud-model-v3")
        check("…renaming the type is just another field edit", ok and edited["custom_type"] == "risk models", edited)
        ok, _ = work.artifact_delete(product="billing-core", identity="fraud-model-v3")
        check("cleanup", ok)

        print("artifact edit / delete, project edit, scope delete (10q)")
        ok, _ = work.artifact_edit(product="billing-core", identity="wiki/payments/capture-flow",
                                   new_identity="wiki/payments/capture-flow-v2")
        check("artifact_edit renames in place", ok and any(a["identity"] == "wiki/payments/capture-flow-v2"
                                                            for a in work.product("billing-core")["artifacts"]))
        ok, _ = work.artifact_edit(product="billing-core", identity="deploy/payments-prod", kind="dashboard")
        check("…and rekinds; dashboard is context-only", ok and next(
            a for a in work.product("billing-core")["artifacts"] if a["identity"] == "deploy/payments-prod")["promise"].startswith("context only"))
        ok, why = work.artifact_edit(product="billing-core", identity="deploy/payments-prod", new_identity="/tmp/x")
        check("…never to a path", not ok and "never a path" in why)
        n_before = len(work.product("billing-core")["artifacts"])
        ok, _ = work.artifact_delete(product="billing-core", identity="deploy/payments-prod")
        check("artifact_delete drops one row", ok and len(work.product("billing-core")["artifacts"]) == n_before - 1)
        ok, _ = work.artifact_add(product="billing-core", kind="pipeline", identity="deploy/payments-prod")
        check("…and the undo is the add verb again", ok and len(work.product("billing-core")["artifacts"]) == n_before)

        print("projects and stages")
        ok, pslug = work.project_create(name="payments retry migration",
                                        product="billing-core",
                                        problem="Retries double-charge on timeout.")
        check("project_create lands, product resolved", ok and pslug == "payments-retry-migration", str(pslug))
        ok, _ = work.project_create(name="oncall runbook rewrite", problem="Old rotation.")
        check("a standalone project is normal (D1)", ok)
        pr = work.project(pslug)
        check("no stage file → not started", pr["stage_label"] == "not started" and pr["stages"]["research"]["state"] == "not-started")
        work.section_write(scope=f"projects/{pslug}", file="research.md",
                           content="# Research\n\n- finding one https://x\n- finding two\n")
        pr = work.project(pslug)
        check("research drafted → research stage, fact computed",
              pr["stage_label"] == "research stage" and pr["stages"]["research"]["fact"].endswith("2 findings · 1 links"),
              pr["stages"]["research"]["fact"])
        work.section_write(scope=f"projects/{pslug}", file="requirements.md",
                           content="# Requirements\n\n1. one\n2. two\n3. three\n")
        pr = work.project(pslug)
        check("the next file accepts the previous (D11)",
              pr["stages"]["research"]["state"] == "accepted" and pr["stage_label"] == "requirements stage")
        work.section_write(scope=f"projects/{pslug}", file="design.md",
                           content="# Design\n\nOne idempotent queue.\n")
        design = v.read(work_mod.stage_path(pslug, "design"))
        check("a design without assumptions gains the section (D12)", "## Assumptions" in design)
        work.section_write(scope=f"projects/{pslug}", file="design.md",
                           content="# Design\n\n## Assumptions\n\n- gateway timeout ≤ 30s\n- Δ ledger writes are single-writer (challenged)\n")
        pr = work.project(pslug)
        check("assumptions counted, challenged flagged",
              "assumptions: 2, 1 challenged" in pr["stages"]["design"]["fact"], pr["stages"]["design"]["fact"])
        work.section_write(scope=f"projects/{pslug}", file="design.md",
                           content="# Design\n\n## Assumptions\n\n1. gateway timeout ≤ 30s\n2. Δ ledger writes are single-writer (challenged)\n3. no late bindings\n")
        pr = work.project(pslug)
        check("numbered assumptions counted the same way",
              "assumptions: 3, 1 challenged" in pr["stages"]["design"]["fact"], pr["stages"]["design"]["fact"])
        work.section_write(scope=f"projects/{pslug}", file="design.md",
                           content="# Design\n\n## Assumptions\n\n- bullet one\n- Δ bullet two (challenged)\n1. numbered one\n2. numbered Δ two (challenged)\n")
        pr = work.project(pslug)
        check("mixed bullets and numbered items both counted",
              "assumptions: 4, 2 challenged" in pr["stages"]["design"]["fact"], pr["stages"]["design"]["fact"])
        # delete a stage file: the state follows (nothing is stored)
        w.write_sync([(work_mod.stage_path(pslug, "design"), None)], actor="user", reason="test")
        pr = work.project(pslug)
        check("delete the design → back to the requirements stage (D3)",
              pr["stage_label"] == "requirements stage" and pr["stages"]["requirements"]["state"] == "drafted")

        print("tasks (D5)")
        work.section_write(scope=f"projects/{pslug}", file="design.md",
                           content="# Design\n\n## Assumptions\n\n- a\n")
        work.section_write(scope=f"projects/{pslug}", file="tasks.md",
                           content="# Tasks\n\n- [ ] Move retry ownership\n- [ ] Add the idempotency key\n- [x] Write the ADR\n")
        pr = work.project(pslug)
        check("open/done counted from the file", (pr["tasks"]["open"], pr["tasks"]["done"]) == (2, 1))
        check("tasks drafted until the board carries them", pr["stages"]["tasks"]["state"] == "drafted")
        board[pslug] = 2
        pr = work.project(pslug)
        check("board tasks flagged → tasks accepted → building (D18)",
              pr["stages"]["tasks"]["state"] == "accepted" and pr["stage_label"] == "building")
        check("open_tasks lists the unticked lines", work.open_tasks(pslug) == ["Move retry ownership", "Add the idempotency key"])
        check("a finish ticks its box", work.tick_task(pslug, "move retry ownership")
              and work.project(pslug)["tasks"]["open"] == 1)
        check("no match, no write", not work.tick_task(pslug, "never written"))

        print("active (D10)")
        ok, why = work.set_active("retry")
        check("resolved by a name fragment", ok and why == pslug, why)
        check("persisted outside the vault", json.load(open(paths.local_json()))["active_project"] == pslug)
        check("not in the vault", not (v.path / "local.json").exists())
        ok, why = work.set_active("nothing like this")
        check("unknown name refused", not ok)
        work.project_create(name="retry planner", problem="x")
        ok, why = work.set_active("retry")
        check("two matches → a question, not a guess", not ok and "which one" in why, why)
        ok, why = work.set_active("payments retry migration")
        check("the exact name wins", ok and why == pslug)
        check("the marker names it", "payments retry migration" in work.marker() and "building" in work.marker(), work.marker())
        check("the resume line is a sentence", work.resume_line().startswith("you were on payments retry migration in billing-core"), work.resume_line())
        ctx = work.context_block()
        check("declared context inlines the constitution + the problem",
              "declared, authoritative" in ctx and "make test-fast" in ctx and "double-charge" in ctx)
        check("recall scopes: project, product, then the globals",
              work.scopes_for_recall() == [f"projects/{pslug}", "products/billing-core", "conventions", "decisions"])

        print("project edit + scope delete")
        ok, _ = work.project_edit(slug=pslug, product="", problem="A sharper problem.")
        check("project_edit unlinks the product and rewrites the problem",
              ok and work.project(pslug)["product"] == "" and work.project(pslug)["problem"] == "A sharper problem.")
        ok, _ = work.project_edit(slug=pslug, product="billing-core")
        check("…and links it back by slug", ok and work.project(pslug)["product"] == "billing-core")
        ok, why = work.project_edit(slug=pslug, product="nope")
        check("…refusing an unknown product", not ok)
        ok, victim = work.project_create(name="throwaway", problem="x")
        work.section_write(scope=f"projects/{victim}", file="research.md", content="# r\n\n- a\n")
        work.section_write(scope=f"projects/{victim}", file="requirements.md", content="# q\n\n1. a\n")
        pv = work.delete_preview(f"projects/{victim}")
        check("delete_preview names what goes", pv["files"] == 3 and pv["stage_files"] == 2, str(pv))
        work.set_active(victim)
        ok, _ = work.delete(scope=f"projects/{victim}")
        check("delete is scope-deep", ok and work.project(victim) is None
              and not (v.path / "projects" / victim).exists())
        check("…and clears the active project it took", work.active() == "")
        check("…as ONE commit", subprocess.run(["git", "-C", str(v.path), "log", "-1", "--format=%s"],
                                              capture_output=True, text=True).stdout.startswith("user: delete projects/throwaway (3 files)"))
        ok, why = work.delete(scope="settings/whatever")
        check("delete refuses anything outside the two scopes", not ok)

        print("archive (O3) and the slice")
        ok, _ = work.archive(scope=f"projects/{pslug}")
        check("archive flips the frontmatter", ok and work.project(pslug)["status"] == "archived")
        check("archiving the active project clears it", work.active() == "")
        ok, _ = work.archive(scope=f"projects/{pslug}", archived=False)
        check("…and restores", ok and work.project(pslug)["status"] == "active")
        view = work.view()
        check("the slice carries both lists and the active slug",
              set(view) == {"products", "projects", "active", "streams"} and len(view["projects"]) == 3)
        check("the product counts its open projects", view["products"][0]["projects_open"] == 1)
        check("every write fired the change hook", len(changes) >= 12, str(len(changes)))

        print("streams slice (5c): every row derived fresh, nothing stored")
        streams_mod.write(streams_mod.Stream(
            name="Payments retry", slug="payments-retry", kind="project", project=pslug,
            state="owned", owned_at=time.time(), parked_at=0.0,
            body="tracks the retry migration"), w, actor="test", reason="test")
        streams_mod.write(streams_mod.Stream(
            name="Loose thing", slug="loose-thing", kind="loose", project="",
            state="owned", owned_at=time.time(), parked_at=0.0,
            body="no project behind it"), w, actor="test", reason="test")
        streams_mod.write(streams_mod.Stream(
            name="Ghost", slug="ghost-stream", kind="project", project="no-such-project",
            state="owned", owned_at=time.time(), parked_at=0.0,
            body="its project slug doesn't resolve"), w, actor="test", reason="test")
        rows = {r["slug"]: r for r in work.view()["streams"]}
        proj_tasks = work.project(pslug)["tasks"]
        check("a kind:project stream's counts match its tasks.md",
              (rows["payments-retry"]["done"], rows["payments-retry"]["remaining"])
              == (proj_tasks["done"], proj_tasks["open"]), rows["payments-retry"])
        check("a kind:loose stream's counts are blank, not zero — it has no tasks.md",
              rows["loose-thing"]["done"] is None and rows["loose-thing"]["remaining"] is None
              and rows["loose-thing"]["unresolved"] is False, rows["loose-thing"])
        check("an unresolvable project slug is surfaced, never dropped or guessed at (0035)",
              rows.get("ghost-stream") is not None and rows["ghost-stream"]["unresolved"] is True
              and rows["ghost-stream"]["done"] is None and rows["ghost-stream"]["remaining"] is None,
              rows.get("ghost-stream"))
        check("streams is never stored — it's absent from the file on disk",
              "streams" not in v.read_frontmatter(work_mod.project_path(pslug))[0])

        print("the registry door (D9)")
        reg = Registry()
        opened = []
        work_mod.register(reg, work, review_open=lambda sc, f: (opened.append((sc, f)) or (True, "rev_1")))
        r = reg.run_query("work.list", {})
        check("work.list = the slice", r == work.view())
        r = reg.run_query("work.read", {"scope": f"projects/{pslug}", "file": "tasks.md"})
        check("work.read returns the file with its hash", "content_hash" in r and "[x]" in r["content"])
        try:
            reg.run_query("work.read", {"scope": f"projects/{pslug}", "file": "../../settings/settings.yaml"})
            check("work.read stays inside the scope", False)
        except HandlerError as e:
            check("work.read stays inside the scope", e.code == "not_found")
        r = reg.run_command("set_active", {"project": "oncall"})
        check("set_active by name through the door", r["result"] == "oncall-runbook-rewrite")
        try:
            reg.run_command("artifact_add", {"product": "billing-core", "kind": "repo", "identity": "/abs/path"})
            check("the door refuses a path identity too", False)
        except HandlerError as e:
            check("the door refuses a path identity too", e.code == "invalid")
        r = reg.run_command("stage_review", {"project": pslug, "stage": "tasks"})
        check("stage_review opens the review on the stage file", opened == [(f"projects/{pslug}", "tasks.md")] and r["result"] == "rev_1")
        r = reg.run_command("note_edit", {"scope": "products/billing-core"})
        check("note_edit opens the review on the note itself", opened[-1] == ("products/billing-core", "product.md"))
        r = reg.run_command("artifact_delete", {"product": "billing-core", "identity": "wiki/payments/capture-flow-v2"})
        check("artifact_delete through the door", r["result"] == "billing-core")
        try:
            reg.run_command("stage_review", {"project": pslug, "stage": "nope"})
            check("…and refuses a made-up stage", False)
        except HandlerError as e:
            check("…and refuses a made-up stage", e.code == "invalid")
        check("the vault is clean after everything (one commit per verb)",
              subprocess.run(["git", "-C", str(v.path), "status", "--porcelain"],
                             capture_output=True, text=True).stdout.strip() == "")

        print("migrate_identity_keys_to_composite (R1 part 1: bare → composite keys, unwired)")
        work.product_create(name="shared svc", description="x",
                            artifacts=[{"kind": "repo", "identity": "shared-identity"}])
        work.product_create(name="other svc", description="x",
                            artifacts=[{"kind": "repo", "identity": "shared-identity"}])
        seeded = json.load(open(paths.local_json()))
        seeded["artifact_paths"] = {
            "https://corp/payments/billing-core": "/local/clone/billing-core",
            "shared-identity": "/local/clone/shared",
            "no-such-identity": "/local/clone/orphan",
        }
        seeded["artifact_checks"] = {
            "https://corp/payments/billing-core": {"state": "verified", "misses": 0},
            "shared-identity": {"state": "pending", "misses": 0},
            "no-such-identity": {"state": "missing", "misses": 3},
        }
        with open(paths.local_json(), "w") as f:
            json.dump(seeded, f)
        work.migrate_identity_keys_to_composite()
        after = json.load(open(paths.local_json()))
        p_after, c_after = after["artifact_paths"], after["artifact_checks"]
        check("a single match moves to its one composite key, the bare key gone",
              p_after.get("billing-core/https://corp/payments/billing-core") == "/local/clone/billing-core"
              and "https://corp/payments/billing-core" not in p_after, str(p_after))
        check("an identity shared by two products is copied to BOTH composite keys",
              p_after.get("shared-svc/shared-identity") == "/local/clone/shared"
              and p_after.get("other-svc/shared-identity") == "/local/clone/shared", str(p_after))
        check("an identity matching no product is dropped entirely, not carried under any key",
              "no-such-identity" not in p_after
              and not any(k.endswith("/no-such-identity") for k in p_after), str(p_after))
        check("artifact_checks migrates the same way, values intact",
              c_after.get("billing-core/https://corp/payments/billing-core", {}).get("state") == "verified"
              and c_after.get("shared-svc/shared-identity", {}).get("state") == "pending"
              and c_after.get("other-svc/shared-identity", {}).get("state") == "pending"
              and "no-such-identity" not in c_after, str(c_after))
        check("nothing else in local.json moved", after.get("active_project") == seeded.get("active_project"))
        counts = work.migrate_identity_keys_to_composite()
        again = json.load(open(paths.local_json()))
        check("…and a SECOND pass refuses to run rather than dropping the whole "
              "map — an identity is full of slashes, so nothing can tell a "
              "converted key from a bare one by looking",
              counts == {} and again["artifact_paths"] == p_after
              and again["artifact_checks"] == c_after, str(counts))
        check("the pre-migration maps are kept, so a bad rewrite is recoverable "
              "by hand rather than not at all",
              again["artifact_keys_pre_migration"]["artifact_paths"]
              == seeded["artifact_paths"], str(again.get("artifact_keys_pre_migration")))

        print("R1: two products verify the SAME identity independently")
        # this is the bug the composite key exists for: before it, both
        # products shared one `artifact_checks` row, so re-checking one
        # silently moved the other's mark on screen.
        shared = "git@corp:shared/thing"
        work.product_create(name="shared alpha", description="x",
                            artifacts=[{"kind": "repo", "identity": shared}])
        work.product_create(name="shared beta", description="x",
                            artifacts=[{"kind": "repo", "identity": shared}])

        def mark(product):
            """what the product page actually renders for that row"""
            a = next((x for x in work.product(product)["artifacts"]
                      if x["identity"] == shared), None)
            return a["verification"]["state"] if a else "?"

        def wait_for(pred, timeout=10.0):
            end = time.time() + timeout
            while time.time() < end and not pred():
                time.sleep(0.02)
            return pred()

        probe = _FakeProbe(git={shared: (0, "")})
        work.probe, CFG.VERIFY = probe, True
        try:
            work.verify_artifact(product="shared-alpha", identity=shared)
            work.verify_artifact(product="shared-beta", identity=shared)
            check("each product verifies the shared identity on its own",
                  wait_for(lambda: mark("shared-alpha") == "verified"
                           and mark("shared-beta") == "verified"),
                  f"alpha={mark('shared-alpha')} beta={mark('shared-beta')}")

            # now the remote is gone, and only ONE product re-checks
            probe.git_map[shared] = (128, "ERROR: Repository not found.")
            work.verify_artifact(product="shared-alpha", identity=shared)
            check("re-checking one product does not knock the other back to "
                  "pending on the way",
                  mark("shared-beta") == "verified", mark("shared-beta"))
            check("…and when it lands missing, it lands on that product only",
                  wait_for(lambda: mark("shared-alpha") == "missing"),
                  mark("shared-alpha"))
            check("the OTHER product is still verified — the whole point of R1",
                  mark("shared-beta") == "verified", mark("shared-beta"))

            # the path map is scoped the same way
            work.map_artifact("shared-alpha", shared, str(clone))
            check("a local path mapped for one product is not claimed by the other",
                  next(x for x in work.product("shared-alpha")["artifacts"]
                       if x["identity"] == shared)["path"] == str(clone)
                  and next(x for x in work.product("shared-beta")["artifacts"]
                           if x["identity"] == shared)["path"] == "")

            # and deleting one product's copy leaves the other's answer alone
            work.artifact_delete(product="shared-alpha", identity=shared)
            check("deleting one product's copy leaves the other's verification "
                  "standing", mark("shared-beta") == "verified", mark("shared-beta"))
        finally:
            work.probe, CFG.VERIFY = None, False

        print("task-queue doors refuse an unknown project (P1)")
        from vori import tasks as tasks_mod
        from vori import workers as workers_mod
        from vori.state import runtime as runtime_mod
        work_mod.set_current(work)

        runtime_mod.reset()
        pool = workers_mod.WorkerPool(
            on_event=lambda *a: None,
            store=tasks_mod.TaskStore(root=str(pathlib.Path(tmp) / "tasks-p1")))
        ok, why = pool.queue_task("t1", "do it", title="Do it", project="not-a-real-project")
        check("queue_task refuses an unknown project", not ok and "no project called" in why, why)
        # the title has to name an open line of that project's tasks.md now
        # (task-core-design.md §A) — "Do it" never was one
        ok, label = pool.queue_task("t2", "do it",
                                    title="Add the idempotency key",
                                    project="payments retry migration")
        check("queue_task resolves a known project name", ok, label if not ok else "")
        # `TaskRecord.project` is gone (Phase 6): the id is the identity,
        # the slug would only ever have been the name, and 0035 says a
        # binding stores the id. `Work.project_of_line` is what finds the
        # file again, and it is sound on the id ALONE because exactly one
        # tasks.md can carry it. `test_task_queue` asserts the same thing
        # at both its doors.
        check("…and the resolved line's id is what the record carries",
              bool(pool.store.load(label).task_line_id),
              pool.store.load(label).task_line_id)
        ok, why = pool.queue_task("t3", "do it", title="Do it", project="retry")
        check("an ambiguous project name is refused with a question",
              not ok and "which one" in why, why)

        ok, label4 = pool.queue_task("t4", "do it", title="Do it")
        ok2, why2 = pool.edit_queued(label4, project="not-a-real-project")
        check("edit_queued refuses an unknown project", not ok2 and "no project called" in why2, why2)
        # requirement A holds at this door too: moving a card ONTO a project
        # has to name one of its open lines, so "Do it" is refused here for
        # the same reason queue_task refuses it above.
        ok2, why2 = pool.edit_queued(label4, project="payments retry migration")
        check("edit_queued refuses a title that is not a line of that project",
              not ok2 and "Add the idempotency key" in why2, why2)
        ok2, _ = pool.edit_queued(label4, title="Add the idempotency key",
                                  project="payments retry migration")
        check("edit_queued resolves a known project name", ok2)
        check("…and the resolved line's id is what the record carries",
              bool(pool.store.load(label4).task_line_id),
              pool.store.load(label4).task_line_id)

        print("project_of_line: the id→project index, and what a miss does "
              "(unified-state §2.2/§3.1)")
        # Two projects, ids written by hand so the index has something
        # unambiguous to resolve AND something ambiguous to refuse.
        _, alpha = work.project_create(name="index alpha", problem="x")
        _, beta = work.project_create(name="index beta", problem="x")
        work.section_write(scope=f"projects/{alpha}", file="tasks.md",
                           content="# Tasks\n\n- [ ] Alpha only ^aaaaaaaaaaaa\n"
                                   "- [ ] Shared by two files ^cccccccccccc\n"
                                   "- [ ] Never stamped\n")
        work.section_write(scope=f"projects/{beta}", file="tasks.md",
                           content="# Tasks\n\n- [ ] Beta only ^bbbbbbbbbbbb\n"
                                   "- [ ] Shared by two files ^cccccccccccc\n")
        check("an id resolves to the project whose tasks.md carries it",
              work.project_of_line("aaaaaaaaaaaa") == alpha, work.project_of_line("aaaaaaaaaaaa"))
        check("…and the other file's id to the other project",
              work.project_of_line("bbbbbbbbbbbb") == beta, work.project_of_line("bbbbbbbbbbbb"))

        # Refusal 1 — no id at all. Not a failure: nothing was ever bound,
        # so there is nothing to look up and the index is never touched.
        work._line_idx = None
        check("an empty id resolves to nothing", work.project_of_line("") == "")
        check("…without building the index — there is nothing to look up",
              work._line_idx is None)
        check("…and an unstamped line puts no '' key in the index",
              "" not in work._line_index()["by_id"])

        # Refusal 2 — an id in two projects' files. A broken invariant is
        # not a tie to break: '' either way round, not first-walked-wins.
        check("an id in two projects' files resolves to NEITHER",
              work.project_of_line("cccccccccccc") == "", work.project_of_line("cccccccccccc"))
        check("…because it is held in dupes, so the answer cannot depend on walk order",
              "cccccccccccc" in work._line_index()["dupes"])

        # Refusal 3 — an id that was bound and now resolves to nothing.
        # This is the one 0035 is about: it must refuse, not widen.
        _, doomed = work.project_create(name="index doomed", problem="x")
        work.section_write(scope=f"projects/{doomed}", file="tasks.md",
                           content="# Tasks\n\n- [ ] Doomed line ^dddddddddddd\n")
        check("a freshly bound id resolves before its project is deleted",
              work.project_of_line("dddddddddddd") == doomed, work.project_of_line("dddddddddddd"))
        work.delete(scope=f"projects/{doomed}")
        check("an id whose project was deleted REFUSES rather than defaulting wider (0035)",
              work.project_of_line("dddddddddddd") == "", work.project_of_line("dddddddddddd"))
        check("an id that never existed anywhere refuses the same way",
              work.project_of_line("ffffffffffff") == "", work.project_of_line("ffffffffffff"))

        # Freshness, half one: a write vori itself makes goes through
        # `_changed()`, so it is seen at once — no 2s wait.
        work.section_write(scope=f"projects/{alpha}", file="tasks.md",
                           content="# Tasks\n\n- [ ] Alpha only, reworded ^aaaaaaaaaaaa\n")
        check("a write through Work drops the index immediately — the shared id is gone",
              work.project_of_line("cccccccccccc") == beta, work.project_of_line("cccccccccccc"))

        # Freshness, half two: an edit vori did NOT make (Obsidian, a git
        # checkout in the vault) never reaches `_changed()`, so the 2.0s
        # age cap is the only thing that picks it up. Aged by hand rather
        # than slept through: this pins the boundary at the cap (10s) exactly,
        # which a sleep only brackets — and it holds under parallel load,
        # where a sleep-free wall-clock assumption would not.
        # Built and pinned fresh BEFORE the edit, so "inside the cap" is a
        # fact about the index and not about how slow this machine is.
        work._line_index()["at"] = time.time()
        (v.path / "projects" / alpha / "tasks.md").write_text(
            "# Tasks\n\n- [ ] Alpha only ^aaaaaaaaaaaa\n- [ ] Hand-added ^eeeeeeeeeeee\n")
        check("a hand edit is NOT seen while the index is inside its age cap",
              work.project_of_line("eeeeeeeeeeee") == "", work.project_of_line("eeeeeeeeeeee"))
        work._line_idx["at"] = time.time() - 9.9
        check("…still not at 9.9s",
              work.project_of_line("eeeeeeeeeeee") == "", work.project_of_line("eeeeeeeeeeee"))
        work._line_idx["at"] = time.time() - 10.1
        check("…and picked up once the cap is past",
              work.project_of_line("eeeeeeeeeeee") == alpha, work.project_of_line("eeeeeeeeeeee"))

        # The index is a cache, never a source: a walk it cannot complete
        # answers '' for everything rather than answering from half a map,
        # and does not cache that blindness.
        work._line_idx = None
        work.project_slugs = lambda: (_ for _ in ()).throw(OSError("vault gone"))
        try:
            check("a walk that cannot complete refuses everything",
                  work.project_of_line("aaaaaaaaaaaa") == "")
            check("…and is not cached, so the next call retries",
                  work._line_idx is None)
        finally:
            del work.project_slugs
        check("…and it does retry, answering correctly again",
              work.project_of_line("aaaaaaaaaaaa") == alpha, work.project_of_line("aaaaaaaaaaaa"))

        print("dash-led names: refused, never created (2026-10-03: `work product --help` made product 'help')")
        import contextlib
        import io
        from vori import taskctl
        sent: list[dict] = []
        real_request = taskctl.request
        taskctl.request = lambda payload, *a, **k: (sent.append(payload), {"ok": True})[1]

        def run_cli(argv: list[str]) -> tuple[int, str]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = taskctl.main(argv)
            return rc, buf.getvalue()

        try:
            for argv in (["work", "product", "--help"], ["work", "product", "-h"],
                         ["work", "project", "--help"], ["work", "project", "-h"]):
                rc, out = run_cli(argv)
                check(f"`{' '.join(argv)}` prints usage and creates nothing",
                      rc == 0 and "usage" in out.lower() and not sent,
                      f"rc={rc} out={out!r} sent={len(sent)}")
            for argv in (["work", "product", "--desc", "x"], ["work", "product", "--bogus"],
                         ["work", "project", "-x"], ["work", "project", "--problem", "x", "--product"],
                         ["work", "project-edit", "billing-core", "--name", "--help"],
                         ["work", "stream", "own", "-h"]):
                rc, out = run_cli(argv)
                err = json.loads(out.strip() or "{}").get("error", "")
                check(f"`{' '.join(argv)}` is refused with a clear error",
                      rc == 2 and not sent and "'-'" in err,
                      f"rc={rc} out={out!r} sent={len(sent)}")
        finally:
            taskctl.request = real_request
        ok, why = work.product_create(name="--help")
        check("product_create refuses a dash-led name", not ok and "'-'" in why, why)
        check("…and no product 'help' was written", work.product("help") is None)
        ok, why = work.product_create(name="-h")
        check("product_create refuses '-h' too", not ok and work.product("h") is None, why)
        ok, why = work.project_create(name="--help")
        check("project_create refuses a dash-led name", not ok and "'-'" in why, why)
        check("…and no project 'help' was written", work.project("help") is None)
        ok, target = work.project_create(name="dash rename target", problem="x")
        ok, why = work.project_edit(slug=target, name="-h")
        check("project_edit refuses a dash-led rename", not ok and "'-'" in why, why)
        check("…and the project keeps its name",
              (work.project(target) or {}).get("name") == "dash rename target")

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
