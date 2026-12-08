#!/usr/bin/env python3
"""extensions/1.4 `engineauto` — the engine table's auto-mapping fallback
(`vori/engine_automap.py`, design.md §7).

A fake CLI is injected through `CFG.CLAUDE_BIN` — a script that answers
`--version`, `--help` and one `-p … --output-format json` classification,
and records every invocation in a log file so a "pass" is countable rather
than inferred. What is pinned here is user-visible behaviour:

  - a version change triggers exactly ONE mapping pass — asking twice at
    the same version asks the CLI's model nothing
  - a plain restart triggers NONE: booting a session and registering its
    acts never invokes the CLI at all, and the tree itself is walked so
    that wiring a pass into boot later FAILS this test rather than
    silently shipping
  - a pinned row survives a pass, alias and pin both
  - an unreachable CLI leaves the previous mapping intact — rows *and*
    `cli_version`, so the trigger it failed on is not eaten — and puts a
    line on the engine page
  - auto-mapping stays the fallback: a pass writes a row only where vori's
    own declared aliases cannot name the winner, and clears one it wrote
    earlier once they can again
  - a tier the CLI grew that vori has never heard of is folded into the
    nearest of the three and reported, never dropped

Run:  python scripts/test_engine_automap.py
"""
from __future__ import annotations

import ast
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _var in ("VORI_MODEL", "VORI_WORKER_MODEL", "VORI_WORKER_SUMMARY_MODEL"):
    os.environ.pop(_var, None)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# -- the fake CLI -------------------------------------------------------------

FAKE = r'''#!/usr/bin/env python3
"""A stand-in for `claude`, driven by two files beside it: `version.txt`
(what --version reports) and `answer.json` (what a classification returns).
Every call appends its kind to `calls.log`."""
import json, os, sys

here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]


def log(kind):
    with open(os.path.join(here, "calls.log"), "a") as fh:
        fh.write(kind + "\n")


if "--version" in args:
    log("version")
    print(open(os.path.join(here, "version.txt")).read().strip() + " (Fake Code)")
    sys.exit(0)
if "--help" in args:
    log("help")
    print("  --model <model>  Provide an alias for the latest model")
    print("                   model names: sonnet-next, opus-next, ultra-x")
    sys.exit(0)
if "-p" in args:
    log("classify")
    answer = open(os.path.join(here, "answer.json")).read()
    if answer.strip() == "BROKEN":
        print("I'd rather talk about it in prose.")
        sys.exit(0)
    print(json.dumps({"type": "result", "result": answer}))
    sys.exit(0)
log("other")
sys.exit(2)
'''


class FakeCLI:
    """The injected CLI, plus the levers a test needs on it."""

    def __init__(self, root: pathlib.Path):
        self.root = root
        self.path = root / "fake-claude"
        self.path.write_text(FAKE)
        self.path.chmod(0o755)
        self.log = root / "calls.log"
        self.version("1.0.0")
        self.answers(light="haiku", standard="sonnet", deep="opus")

    def version(self, value: str) -> None:
        (self.root / "version.txt").write_text(value)

    def answers(self, **tiers: str) -> None:
        """The familiar three, named by rank in the order given."""
        rows = [{"name": name, "rank": i + 1, "model": model}
                for i, (name, model) in enumerate(tiers.items())]
        self.raw({"tiers": rows})

    def raw(self, body) -> None:
        (self.root / "answer.json").write_text(
            body if isinstance(body, str) else json.dumps(body))

    def counts(self) -> dict[str, int]:
        if not self.log.exists():
            return {}
        out: dict[str, int] = {}
        for line in self.log.read_text().split():
            out[line] = out.get(line, 0) + 1
        return out

    def forget(self) -> None:
        self.log.unlink(missing_ok=True)


# -- the structural half: nothing may call this from boot ---------------------

ALLOWED_CALLERS = {
    # `vori/session.py`, and only these two act handlers: the platform act
    # and the engine page's own refresh / version check. Both are a person
    # doing something. If a pass is ever wired into a startup path, the
    # enclosing function's name lands here and this check fails — which is
    # the point (tasks.md §1.4: "never on a plain restart").
    "_set_engine_platform",
    "_engine_remap",
}

ENTRY_POINTS = {"remap", "remap_async"}


def call_sites(root: pathlib.Path) -> list[tuple[str, str, int]]:
    """Every `engine_automap.remap*(…)` call in the shipped tree, with the
    function that encloses it."""
    found: list[tuple[str, str, int]] = []
    for path in sorted(root.glob("vori/**/*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        stack: list[str] = []

        def walk(node, stack=stack, path=path):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    stack.append(child.name)
                    walk(child)
                    stack.pop()
                    continue
                if (isinstance(child, ast.Call)
                        and isinstance(child.func, ast.Attribute)
                        and child.func.attr in ENTRY_POINTS
                        and isinstance(child.func.value, ast.Name)
                        and child.func.value.id == "engine_automap"):
                    found.append((str(path.relative_to(root)),
                                  stack[-1] if stack else "<module>",
                                  child.lineno))
                walk(child)
        walk(tree)
    return found


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent.parent

    print("\n  structural: a pass is reachable only from the two act handlers\n")
    sites = call_sites(root)
    check("there are call sites at all (the feature is wired)", bool(sites), True)
    callers = {caller for _f, caller, _l in sites}
    check("every caller is an allowlisted act handler — a pass wired into "
          "boot fails here", sorted(callers - ALLOWED_CALLERS), [])
    check("and every call site is in the one door module",
          sorted({f for f, _c, _l in sites}), ["vori/session.py"])

    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        os.environ["VORI_HOME"] = str(tmp / "home")

        from vori import engine_automap as auto
        from vori import models
        from vori.config import CFG
        from vori.storage import bootstrap

        bootstrap.start(skip_lock=True)          # a vault to write into

        cli_dir = tmp / "cli"
        cli_dir.mkdir()
        cli = FakeCLI(cli_dir)
        CFG.CLAUDE_BIN = str(cli.path)

        print("\n  a reason that is not one of the three cannot even be asked\n")
        for bad in ("boot", "restart", "", "startup"):
            try:
                auto.remap(bad)
                raised = False
            except ValueError:
                raised = True
            check(f"remap({bad!r}) raises rather than mapping", raised, True)

        print("\n  a version change triggers exactly one mapping pass\n")
        cli.version("2.0.0")
        cli.forget()
        auto.remap(auto.VERSION)
        check("the CLI's model was asked once", cli.counts().get("classify"), 1)
        check("the pass is recorded ok", auto.last_attempt()["state"], "ok")
        check("the version it was made against is stored",
              models.read_engine_settings()["cli_version"], "2.0.0")
        check("mapped_at is set", bool(models.read_engine_settings()["mapped_at"]), True)

        auto.remap(auto.VERSION)
        check("asking again at the same version asks the model nothing — "
              "this is the branch a restart would land in",
              cli.counts().get("classify"), 1)
        check("...and the CLI was still only asked its version",
              cli.counts().get("version"), 2)

        print("\n  the fallback stays the fallback: familiar aliases write nothing\n")
        rows = models.read_engine_settings()["rows"]
        check("every row is still empty — vori's own aliases already say this",
              rows, {"conversation": {"alias": None, "pinned": False, "effort": None},
                     "light": {"alias": None, "pinned": False, "effort": None},
                     "standard": {"alias": None, "pinned": False, "effort": None},
                     "deep": {"alias": None, "pinned": False, "effort": None}})
        check("so the page still reads `default`, not `auto-mapped`",
              models.engine_slice_view()["rows"]["standard"]["source"], "default")
        check("resolution is untouched", models.for_worker("standard"), "sonnet")
        check("the line says so rather than claiming work",
              "nothing to change" in (auto.last_attempt()["note"] or ""), True)

        print("\n  a model vori cannot name IS written — that is the whole job\n")
        cli.version("3.0.0")
        cli.answers(light="haiku", standard="sonnet-next", deep="opus")
        auto.remap(auto.VERSION)
        check("the unfamiliar winner landed on its row",
              models.read_engine_settings()["rows"]["standard"],
              {"alias": "sonnet-next", "pinned": False, "effort": None})
        check("the page calls it auto-mapped, not yours",
              models.engine_slice_view()["rows"]["standard"]["source"], "auto")
        check("resolution follows it", models.for_worker("standard"), "sonnet-next")
        check("the familiar tiers were left alone",
              models.read_engine_settings()["rows"]["light"],
              {"alias": None, "pinned": False, "effort": None})

        print("\n  a model the classifier made up is never written\n")
        cli.version("3.5.0")
        cli.answers(light="haiku", standard="sonnet-imagined", deep="opus")
        auto.remap(auto.VERSION)
        check("a name neither declared nor in --help is dropped — the row "
              "keeps what the last good pass wrote",
              models.read_engine_settings()["rows"]["standard"]["alias"], "sonnet-next")
        cli.answers(light="haiku-imagined", standard="sonnet-imagined", deep="opus-imagined")
        cli.version("3.6.0")
        before_invented = models.read_engine_settings()
        auto.remap(auto.VERSION)
        check("an answer made only of invented names is a failed pass",
              auto.last_attempt()["state"], "failed")
        check("...that writes nothing", models.read_engine_settings(), before_invented)

        print("\n  ...and is cleared again once vori's own vocabulary covers it\n")
        cli.version("4.0.0")
        cli.answers(light="haiku", standard="sonnet", deep="opus")
        auto.remap(auto.VERSION)
        check("the stale auto row went back to default",
              models.read_engine_settings()["rows"]["standard"],
              {"alias": None, "pinned": False, "effort": None})
        check("resolution is back to the declared alias",
              models.for_worker("standard"), "sonnet")

        print("\n  a pinned row is never touched by a pass\n")
        models.write_engine_settings(
            rows={"deep": {"alias": "my-own-deep", "pinned": True}})
        cli.version("5.0.0")
        cli.answers(light="haiku", standard="sonnet", deep="opus-next")
        auto.remap(auto.VERSION)
        check("alias and pin both survive",
              models.read_engine_settings()["rows"]["deep"],
              {"alias": "my-own-deep", "pinned": True, "effort": None})
        check("the page still calls it yours",
              models.engine_slice_view()["rows"]["deep"]["source"], "user")
        check("resolution still honours the pin",
              models.for_worker("deep"), "my-own-deep")

        print("\n  a tier the CLI grew is folded into the nearest of the three\n")
        models.write_engine_settings(
            rows={"deep": {"alias": None, "pinned": False}}, overwrite_pinned=True)
        cli.version("6.0.0")
        cli.raw({"tiers": [
            {"name": "light", "rank": 1, "model": "haiku"},
            {"name": "standard", "rank": 2, "model": "sonnet"},
            {"name": "deep", "rank": 3, "model": "opus"},
            {"name": "ultrathink", "rank": 4, "model": "ultra-x"},
        ]})
        auto.remap(auto.VERSION)
        note = auto.last_attempt()["note"] or ""
        check("the extra tier is named on the page, not dropped silently",
              "ultrathink" in note and "deep" in note, True)
        check("but it did not displace deep's cheaper, familiar model",
              models.read_engine_settings()["rows"]["deep"],
              {"alias": None, "pinned": False, "effort": None})
        check("a new tier needs no vori update to be understood: folded by "
              "rank into the nearest of the three",
              auto.fold([{"name": "light", "rank": 1, "model": "haiku"},
                         {"name": "standard", "rank": 2, "model": "sonnet"},
                         {"name": "deep", "rank": 3, "model": "opus"},
                         {"name": "ultrathink", "rank": 4, "model": "ultra-x"}])[1],
              [{"name": "ultrathink", "model": "ultra-x", "tier": "deep"}])

        print("\n  ...and a new tier that is the only claimant does become the row\n")
        cli.version("7.0.0")
        cli.raw({"tiers": [
            {"name": "light", "rank": 1, "model": "haiku"},
            {"name": "standard", "rank": 2, "model": "sonnet"},
            {"name": "ultrathink", "rank": 3, "model": "ultra-x"},
        ]})
        auto.remap(auto.VERSION)
        check("deep resolves through the CLI's own new tier",
              models.for_worker("deep"), "ultra-x")

        print("\n  an unreachable CLI is a no-op with a line, never a broken map\n")
        before = models.read_engine_settings()
        CFG.CLAUDE_BIN = str(cli_dir / "not-installed")
        auto.remap(auto.MANUAL, force=True)
        check("nothing was written — rows, version and timestamp alike",
              models.read_engine_settings(), before)
        check("the failure is on the page", auto.last_attempt()["state"], "failed")
        check("...in words a person can act on",
              "couldn't ask the CLI" in (auto.last_attempt()["note"] or ""), True)
        check("the slice carries it too",
              models.engine_slice_view()["mapping"]["state"], "failed")
        check("resolution still works off the last good mapping",
              models.for_worker("deep"), "ultra-x")

        print("\n  a CLI that answers in prose is the same no-op\n")
        CFG.CLAUDE_BIN = str(cli.path)
        cli.version("8.0.0")
        cli.raw("BROKEN")
        auto.remap(auto.MANUAL, force=True)
        check("still nothing written", models.read_engine_settings(), before)
        check("still a failure on the page", auto.last_attempt()["state"], "failed")
        check("the version trigger was not eaten — a later pass still fires",
              models.read_engine_settings()["cli_version"], before["cli_version"])

        print("\n  a plain restart triggers no pass at all\n")
        cli.raw({"tiers": [{"name": "light", "rank": 1, "model": "haiku"}]})
        cli.version("9.9.9")          # the CLI moved on while vori was down
        cli.forget()
        auto.reset_for_tests()
        _boot_a_session(tmp)
        check("booting a session and registering its acts asks the CLI "
              "nothing — not even its version", cli.counts(), {})
        check("and the mapping is still whatever the vault held",
              models.read_engine_settings()["cli_version"], before["cli_version"])
        check("the page says no pass has run this session",
              auto.last_attempt()["state"], "never")

        print()
        failed = _results.count(False)
        total = len(_results)
        print(f"{total - failed}/{total} passed")
        return 1 if failed else 0


def _boot_a_session(tmp: pathlib.Path) -> None:
    """As close to a real restart as an offline test gets: the same shell
    `test_engine_acts.py` boots, through `_work_start` and
    `_state_register_acts` — every path that runs before a person has
    touched anything."""
    import zlib

    import numpy as np

    from vori.config import CFG
    from vori.memory.system import MemorySystem
    from vori.session import VoiceSession as Session
    from vori.state import memmeta, runtime
    from vori.state.relay import Relay
    from vori.state.server import StateServer

    class Bag:
        status = "ready"

        def encode(self, texts):
            out = np.zeros((len(texts), 64))
            for i, t in enumerate(texts):
                for tok in t.lower().split():
                    out[i, zlib.crc32(tok.encode()) % 64] += 1.0
            return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

    real_boot = MemorySystem.boot.__func__

    def boot(cls, **kw):
        kw.setdefault("encoder", Bag())
        kw.setdefault("model_name", "test-bag")
        kw.setdefault("skip_lock", True)
        return real_boot(cls, **kw)
    MemorySystem.boot = classmethod(boot)

    work = tmp / "session"
    work.mkdir(exist_ok=True)
    CFG.VAULT = True
    CFG.VERIFY = False
    CFG.WORKDIR = str(work)
    CFG.STATE_STORE = True
    CFG.STATE_DIR = str(work / "state")
    memmeta.NOTES_DIR = str(work / "notes")
    memmeta.PRIMERS_DIR = str(work / "primers")
    runtime.reset()
    rt = runtime.get()
    w_sess = rt.claim("session")
    memmeta.reindex()
    relay = Relay(rt)
    (work / "index.html").write_text("<title>vori</title>")
    srv = StateServer(rt, relay, port=0, web_root=str(work))

    sess = Session.__new__(Session)
    sess._pool = None
    sess._verb_server = None
    sess._review = None
    sess._state_server = srv
    sess._state_session = w_sess
    sess._resume_project = ""
    # _state_register_acts builds a session-scoped FeedbackActs from this;
    # a stub that skips __init__ has to supply it or registration raises.
    sess._session_id = "test"
    from vori import ui as _ui
    orig_event = _ui.event
    _ui.event = lambda kind, text, *a, **k: None
    try:
        Session._work_start(sess, rt)
    finally:
        _ui.event = orig_event
    Session._state_register_acts(sess, srv)


if __name__ == "__main__":
    sys.exit(main())
