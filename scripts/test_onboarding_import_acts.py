"""onboarding 3.7 — the scan/import/revert acts, over the slice.

    python scripts/test_onboarding_import_acts.py

The acts answer immediately and report through `session.onboarding`,
because a scan reads files and an import opens a git repository, and
neither may happen on the connection's reader thread. So the assertions
here are about what lands in the slice, not what the act returned.
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import acts, import_acts  # noqa: E402
from vori.storage import bootstrap, secrets  # noqa: E402
from vori.storage.index import Index  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, fn) -> None:
        self.acts[name] = fn


class FakePen:
    def __init__(self) -> None:
        self.data: dict = {}
        self.kinds: list = []

    def update(self, fn, kind=None) -> None:
        fn(self.data)
        self.kinds.append(kind)


class FakeSystem:
    def __init__(self, vault, writer, index) -> None:
        self.vault, self.writer, self.index = vault, writer, index


class FakeSession:
    def __init__(self, system) -> None:
        self._memory = system
        self._work = None
        self._prereqs: list = []
        self._state_session = FakePen()


def wait_for(fn, what: str, timeout: float = 10.0):
    end = time.time() + timeout
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.02)
    return None


def slice_of(session) -> dict:
    return session._state_session.data.get("onboarding") or {}


def main() -> int:
    print("\n\033[1mthe import acts (onboarding 3.7)\033[0m\n")

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp).resolve()
        home = root / "home"
        claude = home / ".claude"
        write(claude / "CLAUDE.md", "# Global\n\nStraight talk.\n")
        write(claude / "rules" / "writing.md", "# Writing\n\nShort.\n")
        os.environ["CLAUDE_CONFIG_DIR"] = str(claude)
        os.environ["CODEX_HOME"] = str(home / ".codex")
        os.environ["KIRO_HOME"] = str(home / ".kiro")
        os.environ["VORI_HOME"] = str(root / "vori")

        vault = bootstrap.start(skip_lock=True).vault
        index = Index.load_or_rebuild(vault)
        writer = VaultWriter(vault, index=index,
                             content_lint=secrets.lint_content)
        session = FakeSession(FakeSystem(vault, writer, index))

        server = FakeServer()
        acts.register(server, session)
        for name in ("onboarding_scan", "onboarding_import",
                     "onboarding_import_revert"):
            check(name in server.acts, f"{name} is registered")

        # ── scan ────────────────────────────────────────────────────────
        ok, why = server.acts["onboarding_scan"]({"roots": [str(root / "nope")]})
        check(ok, f"the scan act answers at once ({why})")
        done = wait_for(lambda: slice_of(session).get("scan", {}).get("state")
                        == "done" and slice_of(session), "scan done")
        check(bool(done), "the scan reports done through the slice")
        groups = (done or {}).get("scan", {}).get("groups", [])
        check(sum(g["count"] for g in groups) == 2,
              "both fixture files are in the scanned groups", str(groups))
        check((done or {}).get("scan", {}).get("missing"),
              "a folder that is not a folder is named, not silently dropped")
        check(session._state_session.kinds
              and session._state_session.kinds[-1] == "onboarding_changed",
              "every publish is flushed as onboarding_changed")

        item_ids = [i["id"] for g in groups for i in g["items"]]

        # ── import nothing ──────────────────────────────────────────────
        ok, why = server.acts["onboarding_import"]({"items": []})
        check(ok and slice_of(session)["import"]["state"] == "done",
              f"Import nothing is an answer, not a refusal ({why})")

        # ── import ──────────────────────────────────────────────────────
        ok, why = server.acts["onboarding_import"]({"items": item_ids})
        check(ok, f"the import act answers at once ({why})")
        got = wait_for(lambda: slice_of(session).get("import", {}).get("state")
                       in ("done", "error") and slice_of(session), "import")
        imp = (got or {}).get("import", {})
        check(imp.get("state") == "done" and imp.get("done") == 2
              and not imp.get("errors"),
              "the import reports done/total/errors through the slice", str(imp))
        ref = imp.get("ref") or ""
        check(ref.startswith("import:"), "and the ref it can be reverted by", ref)
        check(len(index.list(source_ref=ref)) == 2,
              "two notes in the vault carry that ref")
        check(ref in (slice_of(session).get("imports") or []),
              "the record remembers the import for Settings › Data",
              str(slice_of(session).get("imports")))

        after = {i["id"]: i for g in slice_of(session)["scan"]["groups"]
                 for i in g["items"]}
        check(all(i["status"] == "imported" for i in after.values()),
              "the item list refreshes to imported without a second Scan",
              str([i["status"] for i in after.values()]))

        # ── revert ──────────────────────────────────────────────────────
        ok, why = server.acts["onboarding_import_revert"]({"ref": ref})
        check(ok, f"the revert act answers ({why})")
        check(not index.list(source_ref=ref),
              "every note from that import is gone")
        check(ref not in (slice_of(session).get("imports") or []),
              "and the record no longer offers it")
        back = {i["id"]: i for g in slice_of(session)["scan"]["groups"]
                for i in g["items"]}
        check(all(i["status"] == "new" for i in back.values()),
              "the files are offered again — a revert is not a forget",
              str([i["status"] for i in back.values()]))

        ok, why = server.acts["onboarding_import_revert"]({"ref": ""})
        check(not ok, f"a revert with no ref refuses in words ({why})")

        for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "KIRO_HOME", "VORI_HOME"):
            os.environ.pop(var, None)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
