#!/usr/bin/env python3
"""extensions/51 — the source-check trigger (`vori/extensions/update_check.py`
plus `vori/triggers.py:register_system_trigger`, implementation task 51
`updatecheck`).

Guards, the spec's own list first:
  - a moved remote revision sets `update_available` in the local cache,
    not the vault
  - a failed check backs off and caps (TR-12, via the engine — this module
    does not reimplement it)
  - the startup catch-up fires once for a missed daily window

and the rest the design and the decisions doc spend words on:
  - the interval comes from `settings.extensions.check_interval_s`,
    default daily
  - one `git ls-remote` (repo) or one HTTP `HEAD` (file) — no clone, no
    body fetch, proven against a real local repo for the git half
  - an unreachable source keeps its last-known verdict rather than being
    cleared or flagged
  - a mix of good and bad answers in one pass is not a failure; every
    attempted source failing is
  - `register_system_trigger` writes a real, `system: true` definition
    that `ext show`/`delete_trigger`'s lock both see

Run:  python scripts/test_extensions_update_check.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import triggers as engine_mod
        from vori.extensions import envelope
        from vori.extensions import index as ext_index
        from vori.extensions import trigger_state
        from vori.extensions import triggers as trigger_defs
        from vori.extensions import update_check as uc
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths

        bootstrap.start(skip_lock=True)
        vault = storage_paths.vault()

        class FakeRunner(uc.Runner):
            def __init__(self, *, repo_rev: str | None = None, file_rev: str | None = None,
                        fail: bool = False, fail_msg: str = "could not reach it"):
                self.repo_rev = repo_rev
                self.file_rev = file_rev
                self.fail = fail
                self.fail_msg = fail_msg
                self.calls: list[str] = []

            def ls_remote(self, url, timeout_s):
                self.calls.append(f"ls_remote:{url}")
                if self.fail:
                    raise uc.CheckFailed(self.fail_msg)
                return self.repo_rev or "unset"

            def head(self, url, timeout_s):
                self.calls.append(f"head:{url}")
                if self.fail:
                    raise uc.CheckFailed(self.fail_msg)
                return self.file_rev or "unset"

        # ── the real Runner against a real local repo — no network ───────
        print("Runner.ls_remote against a real (local) repo")
        repo_dir = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", repo_dir], check=True)
        subprocess.run(["git", "-C", repo_dir, "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", repo_dir, "config", "user.name", "t"], check=True)
        (Path(repo_dir) / "f.txt").write_text("1")
        subprocess.run(["git", "-C", repo_dir, "add", "."], check=True)
        subprocess.run(["git", "-C", repo_dir, "commit", "-q", "-m", "x"], check=True)
        head_sha = subprocess.run(["git", "-C", repo_dir, "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        real = uc.Runner()
        got = real.ls_remote(repo_dir, 10)
        check("reads the real HEAD sha, no clone", got == head_sha, (got, head_sha))
        try:
            real.ls_remote("/definitely/not/a/repo/at/all", 5)
            check("a bad path raises CheckFailed", False)
        except uc.CheckFailed:
            check("a bad path raises CheckFailed", True)

        # ── the interval: settings, else daily ────────────────────────────
        print("\ncheck_interval_s: daily by default, settings.yaml when set")
        check("no settings.yaml section: daily", uc.check_interval_s() == 86400)
        settings_path = vault / "settings" / "settings.yaml"
        settings_path.write_text("extensions:\n  check_interval_s: 3600\n")
        check("settings.yaml value wins", uc.check_interval_s() == 3600)
        settings_path.write_text("extensions:\n  check_interval_s: -5\n")
        check("a nonsense value falls back to daily", uc.check_interval_s() == 86400)
        settings_path.write_text("{}\n")

        # ── one item, moved: update_available in local.json, never the vault ──
        print("\na moved revision sets update_available in the local cache, not the vault")
        item_path = vault / "extensions" / "skills" / "demo-skill.md"
        env = {
            "kind": "skill", "slug": "demo-skill", "name": "Demo Skill",
            "use_when": "", "enabled": True, "system": False, "products": [],
            "auto_update": "inherit",
            "source": {"kind": "repo", "url": repo_dir, "revision": "not-the-real-sha"},
        }
        envelope.write(item_path, env, "")
        before_bytes = item_path.read_bytes()
        before_mtime = item_path.stat().st_mtime

        row = {"kind": "skill", "slug": "demo-skill", "source": env["source"]}
        result = uc.check_item(row, runner=real)
        check("checked against the real local repo", result["checked"])
        check("flagged: the recorded revision isn't the real HEAD",
              result["update_available"] is True, result)
        check("remote_revision is the real HEAD", result["remote_revision"] == head_sha)

        after_bytes = item_path.read_bytes()
        after_mtime = item_path.stat().st_mtime
        check("the vault file's bytes are untouched", after_bytes == before_bytes)
        check("the vault file's mtime is untouched", after_mtime == before_mtime)

        local = uc._local()
        check("the verdict landed in local.json under update_check",
              "skill:demo-skill" in local.get(uc.LOCAL_KEY, {}), local)
        check("status_of agrees", uc.status_of("skill", "demo-skill")["update_available"] is True)
        check("is_update_available agrees", uc.is_update_available("skill", "demo-skill") is True)

        # ── unmoved: no flag ───────────────────────────────────────────────
        print("\nan unmoved revision does not flag")
        row2 = {"kind": "skill", "slug": "same", "source":
               {"kind": "repo", "url": repo_dir, "revision": head_sha}}
        r2 = uc.check_item(row2, runner=real)
        check("the real HEAD matches the recorded revision: not flagged",
              r2["update_available"] is False, r2)

        # ── no revision recorded: nothing to compare against ────────────────
        print("\nno source.revision recorded: never flagged, still checked")
        row3 = {"kind": "skill", "slug": "never-installed", "source":
               {"kind": "repo", "url": repo_dir}}
        r3 = uc.check_item(row3, runner=real)
        check("ok, but nothing to compare against", r3["status"] == "ok" and not r3["update_available"], r3)

        # ── a file source, via HEAD's ETag ──────────────────────────────────
        print("\na file source moves by ETag")
        fake_moved = FakeRunner(file_rev="etag-2")
        row4 = {"kind": "surface", "slug": "run-summary", "source":
               {"kind": "file", "url": "https://example.invalid/t.html", "revision": "etag-1"}}
        r4 = uc.check_item(row4, runner=fake_moved)
        check("flagged on a moved ETag", r4["update_available"] is True, r4)
        check("exactly one HEAD, no more", fake_moved.calls == ["head:https://example.invalid/t.html"],
              fake_moved.calls)

        # ── items with nothing to check are left alone ──────────────────────
        print("\nno source, no url, or a non-url source kind: not checked")
        for slug, source in (("no-source", None), ("no-url", {"kind": "repo"}),
                             ("pasted", {"kind": "paste"})):
            r = uc.check_item({"kind": "agent", "slug": slug, "source": source})
            check(f"{slug}: not checked", r["checked"] is False, r)

        # ── check_all reads ext_index, mixed outcomes never raise ──────────
        print("\ncheck_all over the shared index; a mix of good and bad is not a failure")
        ext_index.reset()
        ext_index.register_kind("agent", lambda: [
            {"slug": "good", "source": {"kind": "repo", "url": repo_dir, "revision": head_sha}},
            {"slug": "bad", "source": {"kind": "repo", "url": "/nowhere/at/all"}},
            {"slug": "untracked", "source": None},
        ])
        results = uc.check_all(runner=real)
        check("two attempted (the untracked item is left out)", len(results) == 2, results)
        outcome_by_slug = {r["slug"]: r for r in results}
        check("good: ok, unmoved", outcome_by_slug["good"]["status"] == "ok")
        check("bad: unreachable, not a crash", outcome_by_slug["bad"]["status"] == "unreachable")
        try:
            out = uc.run_check(runner=real)
            check("run_check does not raise when something worked", True)
            check("its detail is a plain sentence", "update" in out["detail"], out)
        except uc.CheckFailed as e:
            check("run_check does not raise when something worked", False, e)

        print("\nrun_check raises when every attempted source failed")
        ext_index.reset()
        ext_index.register_kind("agent", lambda: [
            {"slug": "bad-one", "source": {"kind": "repo", "url": "/nowhere/at/all"}},
            {"slug": "bad-two", "source": {"kind": "repo", "url": "/also/nowhere"}},
        ])
        try:
            uc.run_check(runner=real)
            check("raises when nothing was reachable", False)
        except uc.CheckFailed:
            check("raises when nothing was reachable", True)

        print("\nan unreachable source keeps its last-known verdict")
        ext_index.reset()
        flaky_url = repo_dir
        good_runner = uc.Runner()
        row5 = {"kind": "agent", "slug": "flaky-item", "source":
               {"kind": "repo", "url": flaky_url, "revision": "old-rev"}}
        first = uc.check_item(row5, runner=good_runner)
        check("first look: flagged", first["update_available"] is True, first)
        failing_runner = FakeRunner(fail=True)
        second = uc.check_item(row5, runner=failing_runner)
        check("a blip does not clear the flag", second["update_available"] is True, second)
        check("but it does say unreachable", second["status"] == "unreachable", second)

        print("\nforget drops a deleted item's verdict")
        uc.forget("agent", "flaky-item")
        check("gone from the cache", uc.status_of("agent", "flaky-item")["status"] == "pending")

        # ── register_system_trigger: a real, system, undeletable item ──────
        print("\nregister_system_trigger writes a real system trigger definition")
        engine_mod.register_system_trigger(
            "update-check", schedule=uc.check_interval_s(), callback=uc.run_check,
            owner=uc.OWNER)
        row = trigger_defs.get_trigger("update-check")
        check("it exists", row is not None)
        check("system: true", row["system"] is True, row)
        check("a schedule source at the configured interval",
              row["trigger_source"] == {"kind": "schedule", "interval_s": 86400,
                                        "catch_up": True}, row["trigger_source"])
        # It shows up under [standing watches] once triggers.register() runs.
        trigger_defs.register()
        check("visible via the shared index", ext_index.get("trigger", "update-check") is not None)

        msg = refused(lambda: trigger_defs.delete_trigger(
            "update-check", writer=None, actor="test"), "invalid")
        check("system: true is undeletable, even here", "cannot be deleted" in msg, msg)

        print("\na second registration under a different owner is refused")
        try:
            engine_mod.register_system_trigger(
                "update-check", schedule=60, callback=lambda: None, owner="somebody-else")
            check("refuses a slug already owned by someone else", False)
        except RuntimeError as e:
            check("refuses a slug already owned by someone else", "somebody-else" in str(e), e)

        # ── the engine: catch-up on startup, and TR-12 on failure ───────────
        print("\nthe engine fires the catch-up once for a missed daily window")
        from vori.config import CFG

        class FakeClock:
            def __init__(self, t: float = 1_700_000_000.0) -> None:
                self.t = t

            def __call__(self) -> float:
                return self.t

        calls: list[int] = []
        orig_run_check = uc.run_check

        def counting_run_check(*, runner=None):
            calls.append(1)
            return orig_run_check(runner=runner)

        uc.run_check = counting_run_check
        engine_mod.unregister_system_trigger("update-check")
        engine_mod.register_system_trigger(
            "update-check", schedule=86400, callback=uc.run_check, owner=uc.OWNER)

        ext_index.reset()
        ext_index.register_kind("agent", lambda: [
            {"slug": "good", "source": {"kind": "repo", "url": repo_dir, "revision": head_sha}}])

        trigger_state.clear("update-check")
        clk = FakeClock()
        trigger_state.update("update-check", next_due_at=clk.t - 90)
        row_for_engine = trigger_defs.get_trigger("update-check")
        eng = engine_mod.TriggerEngine(now=clk, tick_s=20,
                                       list_triggers=lambda: [row_for_engine])
        eng.startup_pass()
        check("the catch-up fired exactly once", len(calls) == 1, calls)
        check("local.json now has the checked item",
              "agent:good" in uc._records(), uc._records())
        eng.startup_pass()
        check("startup is once per process, not once per call", len(calls) == 1, calls)
        uc.run_check = orig_run_check

        print("\na failing update-check backs off, doubling to the one-hour cap")

        class AlwaysFails(uc.Runner):
            def ls_remote(self, url, timeout_s):
                raise uc.CheckFailed("the network is down")

        ext_index.reset()
        ext_index.register_kind("agent", lambda: [
            {"slug": "unreachable-thing", "source": {"kind": "repo", "url": "/nowhere"}}])
        uc._runner = AlwaysFails()

        class FakeOutbound:
            def __init__(self) -> None:
                self.pushed: list[tuple[str, str]] = []

            def push(self, text, source="banked", tag="", **kw):
                self.pushed.append((text, tag))

        engine_mod.unregister_system_trigger("update-check-fail")
        trigger_state.clear("update-check-fail")
        engine_mod.register_system_trigger(
            "update-check-fail", schedule=300, callback=uc.run_check, owner=uc.OWNER)
        fail_row = trigger_defs.get_trigger("update-check-fail")
        said = FakeOutbound()
        clk2 = FakeClock()
        eng2 = engine_mod.TriggerEngine(now=clk2, sleeper=None, tick_s=20, outbound=said,
                                        list_triggers=lambda: [fail_row])
        eng2.startup_pass()
        backoffs: list[float] = []
        for _ in range(30):
            st = trigger_state.get("update-check-fail")
            if st.get("paused_reason"):
                break
            clk2.t = float(st["next_due_at"])
            for fire in eng2.tick():
                if fire.outcome == "error":
                    backoffs.append(fire.backoff_s)
        check("the interval doubles from 300s", backoffs[:4] == [600, 1200, 2400, 3600], backoffs[:4])
        check("capped at one hour", all(b <= CFG.TRIGGER_BACKOFF_MAX_S for b in backoffs), backoffs)
        st = trigger_state.get("update-check-fail")
        check("auto-paused after the configured streak",
              int(st["consecutive_errors"]) == CFG.TRIGGER_ERROR_PAUSE, st)
        check("marked red — the pause carries a reason",
              "in a row" in str(st.get("paused_reason")), st)
        check("said exactly once when it opened, once when it paused",
              len(said.pushed) == 2, said.pushed)
        uc._runner = uc.Runner()

        print()
        if FAILED:
            print(f"{FAILED} check(s) FAILED")
            return 1
        print("ALL PASS")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
