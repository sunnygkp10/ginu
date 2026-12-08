#!/usr/bin/env python3
"""The Extensions boot assembler (`vori/extensions/boot.py`).

The bug this guards: every area module had a `register()` that wired it
into the shared index and the state façade, and **nothing under `vori/`
called any of them**. Every caller was a test — which is why the suite was
green while `ext list` answered with nothing and every Extensions screen
rendered the empty slice on a real boot.

So the centrepiece here is the DRIFT check. `boot.AREAS` is an explicit
ordered list on purpose (import-time self-registration is what bit
`crumbs.tsx`), and an explicit list's one failure mode is somebody adding
area number ten and forgetting the line. This walks `vori/` on disk, finds
every `register()` that calls `register_kind` or `register_area`, and fails
if one of them is not in the list — the same bug, caught at build time.

Guards:
  - drift: on-disk area registrars ⊆ boot.AREAS, and vice versa
  - the list is ordered and has no duplicates
  - wire() registers every kind and every area, over a real vault
  - wire() fills the trigger engine's four runner seams, and the worker
    pool reaches them as a provider resolved at fire time
  - every one of the ten step kinds has a RUNNER, not only semantics —
    the check this file was missing. It asserted that `wire()` left all
    ten kinds validatable and stopped there, so six kinds that nothing
    could execute looked wired: a workflow with a `checkpoint`
    step saved cleanly and then failed at run time claiming the kind was
    not built yet, which was false.
  - wire() fills `ask_slot`'s renderer and announcer, and a `checkpoint`
    step driven end to end actually reaches both. Registering the runner
    without filling those two turns a dead feature into a silently
    swallowing one, which is why they are asserted together.
  - wire() hands the runner its retry policy
  - wire() fills the stop step's other two seams (`set_step_effects`,
    `set_trigger_arming`) — a stop step's own `set`/`append` persists to
    the vars file (composed with, not instead of, the declared-output
    default) and a var set earlier in a run is visible to a later step;
    `arms` actually arms and disarms a trigger, which nothing read before
  - wire() twice is safe — `register_kind` and `register_area` both replace
  - `register_area` still refuses a *different* owner for a taken name
  - compose() merges `extensions.counts` across the six areas that all
    write it (the AreaConflict that only appears with two areas registered)
  - CFG.TRIGGERS off means no engine, no thread

Run:  .venv/bin/python scripts/test_extensions_boot.py
"""
from __future__ import annotations

import ast
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

ROOT = pathlib.Path(__file__).resolve().parent.parent
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the stubs the two ask-slot seams are filled with ─────────────────────

class Pushes:
    """`ask_slot`'s renderer seam: `fn(component) -> (ok, why)`, the shape
    `Session._screen_component` has."""

    def __init__(self) -> None:
        self.objs: list[dict] = []

    @property
    def last(self) -> dict:
        return self.objs[-1] if self.objs else {}

    def __call__(self, obj: dict):
        self.objs.append(obj)
        return True, "shown"


class FakeQueue:
    """`OutboundQueue.push`'s shape, only what a `notify` step and the
    runner's own report line touch."""

    def __init__(self) -> None:
        self.pushed: list[tuple[str, str, str]] = []

    def push(self, text, source="banked", tag="", **kw):
        self.pushed.append((text, str(source), tag))


def write_workflow(slug: str, steps: list, start: str, **extra) -> None:
    """A workflow straight onto disk — `create_workflow` still refuses a
    non-empty `steps`, so a fixture writes the file a person with an
    editor would write."""
    from vori.extensions import envelope
    from vori.storage import paths as storage_paths

    env = {
        "kind": "workflow", "slug": slug, "name": slug.replace("-", " "),
        "use_when": "a test", "enabled": True, "system": False,
        "products": [], "description": "", "inputs": [], "outputs": [],
        "vars": [], "trigger": None,
        "settings": {"concurrency": {"on_busy": "skip"},
                     "on_error": {"route": "notify-and-stop"}},
        "start": start, "steps": steps,
        "schema_version": envelope.EXT_SCHEMA,
        "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
    }
    env.update(extra)
    p = storage_paths.vault() / "extensions" / "workflows" / f"{slug}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(envelope.render(env, "", "yaml"))


# ── the drift walk ───────────────────────────────────────────────────────

#: `register_area` and `register_kind` are *defined* in these two; a
#: definition is not a registration.
DEFINERS = {"vori.extensions.__init__", "vori.extensions.index"}

MARKERS = {"register_area", "register_kind"}


def _calls(node: ast.AST) -> set[str]:
    """Every function name called anywhere under `node`, bare or attributed
    (`register_area(...)` and `ext_index.register_kind(...)` both count)."""
    out: set[str] = set()
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        fn = sub.func
        if isinstance(fn, ast.Name):
            out.add(fn.id)
        elif isinstance(fn, ast.Attribute):
            out.add(fn.attr)
    return out


def area_modules_on_disk() -> dict[str, list[str]]:
    """`{dotted module: [register qualnames]}` for every module holding a
    `register()` — module-level or a method — that registers a kind or an
    area. Methods count: `Skills.register` is one of them."""
    found: dict[str, list[str]] = {}
    for path in sorted(ROOT.joinpath("vori").rglob("*.py")):
        rel = path.relative_to(ROOT).with_suffix("")
        dotted = ".".join(rel.parts)
        if dotted in DEFINERS:
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        hits: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name != "register":
                continue
            if _calls(node) & MARKERS:
                hits.append(node.name)
        if hits:
            # a package module reads as `vori.extensions.__init__` above but
            # is imported as `vori.extensions`; neither is an area anyway
            found[dotted] = hits
    return found


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.config import CFG
        from vori import extensions
        from vori.extensions import boot, index as ext_index

        print("drift — the on-disk areas and the boot list are the same set")
        on_disk = area_modules_on_disk()
        listed = set(boot.AREA_MODULES)
        missing = sorted(set(on_disk) - listed)
        check("every area module that registers a kind or an area is in "
              "boot.AREAS", not missing,
              f"not wired at boot: {missing} — add the line in "
              f"vori/extensions/boot.py")
        stale = sorted(listed - set(on_disk))
        check("…and every line in boot.AREAS is still a real area", not stale,
              f"listed but no longer registers anything: {stale}")
        check("the walk actually found something (a broken walk would pass "
              "vacuously)", len(on_disk) >= 7, str(sorted(on_disk)))
        check("boot.AREAS has no duplicates",
              len(boot.AREA_MODULES) == len(listed))
        check("…and Skills is in it, whose register() is a method not a "
              "module function", "vori.extensions.skills" in listed)
        check("…and the engine's own activity area, which lives outside "
              "the package", "vori.triggers" in listed)
        check("update_check is NOT wired at boot — it installs a system "
              "trigger into the vault, which is a decision not plumbing",
              "vori.extensions.update_check" not in listed)

        print("\nwire() over a real vault")
        CFG.VAULT = True
        CFG.STATE_STORE = False       # registration is not the store's job
        from vori.storage import vault as vault_mod
        from vori.storage.writer import VaultWriter
        # the real skeleton, so the six system agents are on disk — the
        # areas read `storage_paths.vault()`, which VORI_HOME points here
        v = vault_mod.create(pathlib.Path(tmp) / "vault")
        w = VaultWriter(v)
        extensions.reset_for_tests()
        ext_index.reset()
        # The two ask-slot seams are filled from here, so the stubs go in
        # at the same door the session's real ones do.
        pushes = Pushes()
        said: list[str] = []
        announce = said.append
        b = boot.wire(vault=v, writer=w, show_component=pushes,
                      announce=announce)
        check("nothing refused to register", not b.failed, str(b.failed))
        check("every listed area registered",
              b.registered == boot.AREA_MODULES,
              f"{b.registered!r}")
        kinds = set(ext_index._kinds_in_order())
        for k in ("agent", "workflow", "surface", "integration", "trigger",
                  "skill", "vocab"):
            check(f"the index knows the {k} kind", k in kinds, str(sorted(kinds)))
        areas = set(extensions.registered_areas())
        for a in ("agents", "workflows", "surfaces", "integrations",
                  "integration_probe", "triggers", "trigger_activity",
                  "skills", "vocabulary", "ask_slot"):
            check(f"the façade holds the {a} area", a in areas, str(sorted(areas)))
        check("the Skills store is kept — its rows() is a bound method and "
              "has to outlive wire()", b.skills is not None)

        print("\nthe trigger engine's four seams — the other thing nobody "
              "assembled")
        # The same bug as the ten step kinds, one area over: four
        # implementations existed (`trigger_action`, `trigger_condition`,
        # `trigger_sources`, `runs`), four `set_*` seams existed, and the
        # only callers of any of them were tests. So the beat ran, user
        # triggers evaluated, and every fire recorded `suppressed: action
        # runner not wired yet`. Not an AREAS line — it registers no kind
        # and no area — so it gets its own named guard, exactly like
        # `_register_step_kinds`. What each seam DOES is
        # scripts/test_extensions_trigger_engine.py's business.
        from vori import triggers as engine
        for seam in ("_action_runner", "_condition_runner", "_source_poller",
                     "_run_recorder"):
            check(f"wire() filled {seam}", getattr(engine, seam) is not None)
        check("…and the pool reaches the adapter as a provider, resolved at "
              "fire time — the session's pool does not exist yet when "
              "wire() runs", boot._pool() is None and b.pool is None)
        pool_marker = object()
        b2_pool = boot.wire(vault=v, writer=w, pool=lambda: pool_marker)
        check("…and a provider handed in is what a fired action gets",
              boot._pool() is pool_marker)
        check("…a bare pool works too, for a caller that has one already",
              (boot.wire(vault=v, writer=w, pool=pool_marker)
               is not None) and boot._pool() is pool_marker)
        del b2_pool

        print("\nthe hook dispatcher's two seams — set_hook_runner and set_say")
        # `vori/hooks.py:set_hook_runner`
        # had thirty-three call sites and every one of them was a test —
        # five test files plus their fixtures. `hooks_wired()` read False in
        # every shipped session and `vori/permissions.py` short-circuited on
        # it, so every hook a user authored saved, listed and rendered, and
        # never fired. It hid because `set_hook_lister` WAS wired
        # (`vori/extensions/hooks.py:register`, called from
        # `vori/extensions/verbs.py:register`), so the Hooks list populated
        # while nothing behind it could run.
        from vori import hooks as hook_dispatcher
        from vori.extensions import hooks as ext_hooks
        from vori.extensions import triggers as ext_triggers

        check("wire() filled the hook runner — hooks_wired() is true on a "
              "real boot", hook_dispatcher.hooks_wired() is True)
        check("…and the same announce callable the ask slot uses reaches "
              "the hook's own voice too", hook_dispatcher._say is announce)

        print("\na hook, end to end — its own action actually runs")
        ext_hooks.register()          # the production call site is
                                       # ext_verbs.register(), not boot.wire()
        hook = ext_hooks.create_hook({
            "name": "Boot probe", "use_when": "proves the runner is real",
            "event": "tool.pre", "timeout_s": 2,
            "action": {"kind": "call", "verb": "ext list"},
        }, writer=w, actor="test")
        hv = hook_dispatcher.dispatch("tool.pre", {"tool": "Read"})
        check("the dispatcher ran the hook's real action, not a stub",
              hv.verdict == "allow" and not hv.timed_out, hv.as_dict())
        check("…naming the hook that answered", hv.hook == hook["slug"], hv.as_dict())
        ext_triggers.delete_trigger(hook["slug"], writer=w, actor="test")

        print("\na hook whose action fails is reported, not silently waved "
              "through with no reason — the second silent-swallow the audit "
              "flagged at hooks.py:752")
        broken = ext_hooks.create_hook({
            "name": "Broken action", "use_when": "the action itself errors",
            "event": "tool.pre", "timeout_s": 2,
            "action": {"kind": "call", "verb": "ext show",
                       "ref": "agent:no-such-thing"},
        }, writer=w, actor="test")
        hv = hook_dispatcher.dispatch("tool.pre", {"tool": "Read"})
        check("still fails open — allow", hv.verdict == "allow", hv.as_dict())
        check("…but the reason names the real failure, not a blank "
              "pass-through of a verdict-less dict",
              "no-such-thing" in hv.reason, hv.as_dict())
        ext_triggers.delete_trigger(broken["slug"], writer=w, actor="test")
        hook_dispatcher.set_hook_lister(None)
        hook_dispatcher.shutdown()

        print("\nthe ten step kinds — the seam that was assembled by nobody")
        # Tasks 55-65 each built one step kind correctly and in parallel,
        # and NOTHING put them together: four modules had a register() no
        # caller called, six exposed a validator with no register() at
        # all, and two rival registries disagreed about which kinds even
        # existed. This is the check that would have caught it.
        from vori.extensions import workflow_validate as wv
        wired = set(wv.registered_step_kinds())
        for kind in wv.STEP_KINDS:
            check(f"the {kind} step kind has its semantics wired in",
                  kind in wired, f"wired: {sorted(wired)}")
        check("…and no eleventh kind arrived from anywhere",
              wired <= set(wv.STEP_KINDS), str(sorted(wired)))
        # Registered is not the same as running. `channel` is a field only
        # `workflow_step_io.validate_notify_step` knows about — nothing in
        # workflow_validate's own tables mentions it — so seeing it named
        # is proof the wiring carries all the way through the pass.
        r = wv.validate({"slug": "boot-probe", "start": "say", "steps": [
            {"id": "say", "kind": "notify", "message": "hi", "channel": "smoke"}]})
        check("…and a wired validator actually runs inside the pass",
              any("channel" in p for p in r.problems), str(r.problems))
        r = wv.validate({"slug": "boot-probe", "start": "say", "steps": [
            {"id": "say", "kind": "notify", "message": "hi"}]})
        check("…while an ordinary graph still passes it cleanly",
              r.problems == [], str(r.problems))

        print("\n…and every one of the ten can actually RUN")
        # The half this file used to miss. Semantics is what a kind is
        # allowed to say; a runner is what happens when a run reaches it.
        # Six kinds had the first and not the second — checkpoint, call,
        # subflow, notify, wait and stop — all of them built, tested and
        # merged, and none of them registered. The symptom
        # was a step that failed with "the 'checkpoint' step kind is not
        # built yet", which was not true, and this test passing, which
        # was why nobody looked.
        from vori.extensions import workflow_runner as wr
        runners = set(wr.registered_step_kinds())
        for kind in wv.STEP_KINDS:
            check(f"the {kind} step kind has a runner", kind in runners,
                  f"registered: {sorted(runners)}")
        check("…and every registered runner is one of the ten",
              runners <= set(wv.STEP_KINDS), str(sorted(runners)))
        check("…and the retry policy reached the runner too — the same "
              "missing line, one module over",
              wr._retry_policy is not None)

        print("\nthe ask slot's two delivery seams")
        # Downstream of the kinds above, and the reason they had to land
        # together: with a checkpoint runner registered and these two
        # empty, a checkpoint fires, suspends the run, and the question
        # is drawn nowhere and said to nobody.
        from vori.extensions import ask_slot
        check("wire() filled the renderer", ask_slot._renderer is not None)
        check("wire() filled the announcer", ask_slot._announcer is not None)

        print("\na checkpoint, end to end — registered is not the same as "
              "reaching the user")
        # Nothing here is mocked past the two seams the session fills: a
        # real definition on disk, the real runner, the real registered
        # checkpoint handler, the real slot. What is asserted is the
        # thing a person would see — a question on the scratchpad, the
        # same question said out loud, and the run moving when it is
        # answered.
        write_workflow("approve", start="ask", steps=[
            {"id": "ask", "kind": "checkpoint", "ask": "post it?",
             "options": [{"id": "post", "label": "post it"},
                         {"id": "hold", "label": "hold it"}],
             "outputs": {"post": "announce", "hold": "drop"}},
            {"id": "announce", "kind": "notify", "message": "posted"},
            {"id": "drop", "kind": "stop", "status": "done",
             "message": "held"},
        ])
        queue = FakeQueue()
        eng = wr.WorkflowRunner(outbound=queue)
        run = eng.begin("approve")
        check("the run suspends on the checkpoint",
              run.status == wr.CHECKPOINT, run.status)
        check("…and the question reached the renderer",
              pushes.last.get("type") == "choice"
              and pushes.last.get("question") == "post it?", str(pushes.last))
        check("…and was said out loud, which on a phone is the whole of "
              "the delivery", any("post it" in s for s in said), str(said))
        check("…and the slice says it was delivered",
              ask_slot.awaiting().get("delivered") is True,
              str(ask_slot.awaiting()))
        stored = wr.load_run(run.run_id)
        check("…and the question survived the transition that suspended "
              "the run for it",
              (stored.checkpoint or {}).get("ask") == "post it?",
              str(stored.checkpoint))
        answered = ask_slot.answer_checkpoint("post it")
        eng.resume(run.run_id, next_step=answered.get("next"))
        done = wr.load_run(run.run_id)
        check("answering routes to the step that option names",
              [h["step"] for h in done.history] == ["ask", "announce"],
              str(done.history))
        check("…the run finishes", done.status == wr.DONE, done.status)
        check("…the notify step spoke through the queue it was handed",
              any(t[0] == "posted" for t in queue.pushed), str(queue.pushed))
        check("…and nothing is left waiting on the user",
              ask_slot.awaiting() == {}, str(ask_slot.awaiting()))

        print("\nthe stop step's other two seams — set/append and arms")
        # `workflow_runner.py`'s own seam table names `set_step_effects`
        # and `set_trigger_arming` as task 64 `workflowstop`'s to fill,
        # same row as the `stop` kind above — and until this task, nothing
        # ever called either. `scripts/test_seams_wired.py` found this.
        check("wire() filled set_step_effects", wr._step_effects is not None)
        check("wire() filled set_trigger_arming",
              wr._arm_trigger is not None and wr._disarm_trigger is not None)

        print("\n…driven end to end: a stop step's set/append, and arms")
        # Three things nothing before this task made true: a var set by
        # one step is readable by a later step in the same run
        # (`{{vars.*}}`); the same `set`/`append` — including a stop
        # step's own — persists to `workflow_stop`'s vars file, which is
        # what makes it survive the run; and a stop step's `arms` actually
        # arms a trigger and the runner disarms it again the moment the
        # run ends (WF-24). None of this touches `_default_effects` —
        # `count`, declared as an output below, still fills in exactly as
        # it did before this task, proving the two are composed, not
        # swapped.
        from vori.extensions import workflow_stop
        write_workflow("stopseams-flow", start="mark", steps=[
            {"id": "mark", "kind": "notify", "message": "marking",
             "set": {"count": 1}, "next": "echo"},
            {"id": "echo", "kind": "notify", "message": "count is {{vars.count}}",
             "append": {"seen": "ticket-1"}, "next": "end"},
            {"id": "end", "kind": "stop", "status": "done", "message": "done",
             "set": {"final": True}, "arms": ["stopseams-trigger"]},
        ], outputs=[{"name": "count"}])
        stop_queue = FakeQueue()
        # `arms` names a trigger this fixture never creates; the start
        # preflight would refuse that (as the on-switch does), and what is
        # under test here is the seams, so it is lifted for this one start.
        real_preflight = wr.preflight_problems
        wr.preflight_problems = lambda env: []
        try:
            stopped = wr.WorkflowRunner(outbound=stop_queue).begin("stopseams-flow")
        finally:
            wr.preflight_problems = real_preflight
        check("the run finishes", stopped.status == wr.DONE, stopped.status)
        check("a non-stop step's `set` still fills a declared output, "
              "unchanged by this task",
              stopped.outputs.get("count") == 1, stopped.outputs)
        check("a var set by an earlier step is visible to a later step in "
              "the same run, through {{vars.*}} — bag.vars actually "
              "refreshed from the write",
              any(t[0] == "count is 1" for t in stop_queue.pushed),
              str(stop_queue.pushed))
        check("the stop step's OWN `set` reaches the run's bag too — the "
              "exact silent-no-op this task exists to fix",
              stopped.outputs.get("final") is True, stopped.outputs)
        persisted = workflow_stop.read_vars("stopseams-flow")
        check("every step's set/append persisted to the vars file, "
              "including the stop step's — the state that used to vanish "
              "with the run",
              persisted == {"count": 1, "seen": ["ticket-1"], "final": True},
              persisted)
        check("the stop step's `arms` disarmed cleanly — run.armed is "
              "empty once the run reached a terminal state",
              stopped.armed == [], stopped.armed)
        from vori.storage import logs as storage_logs
        rows = [json.loads(ln) for ln in storage_logs.tail(
            f"workflows/stopseams-flow/{stopped.run_id}.jsonl", n=50)]
        events = {(r.get("ev"), r.get("trigger")) for r in rows}
        check("…and it really was armed at all — nothing read `arms` "
              "before this task",
              ("trigger_armed", "stopseams-trigger") in events, rows)
        check("…and disarmed again once the run ended",
              ("trigger_disarmed", "stopseams-trigger") in events, rows)

        print("\ncompose() — the six areas that all write extensions.counts")
        # This is the conflict nothing could ever hit before: `_fold` gave
        # one field to one area, and agents/skills/surfaces/triggers/
        # workflows/integrations every one of them writes `counts`.
        bodies = extensions.compose()
        counts = bodies["extensions"]["counts"]
        for k in ("agent", "workflow", "surface", "integration", "trigger",
                  "skill"):
            check(f"counts carries {k}", k in counts, str(counts))
        check("the vault's six system agents are in the rows",
              len(bodies["extensions"]["agents"]) == 6,
              str(len(bodies["extensions"]["agents"])))
        check("…and counted", counts.get("agent") == 6, str(counts))

        print("\nidempotency — wire() twice")
        b2 = boot.wire(vault=v, writer=w)
        check("a second wire() does not raise", not b2.failed, str(b2.failed))
        check("…and registers the same areas",
              set(extensions.registered_areas()) == areas)
        check("…and the same kinds", set(ext_index._kinds_in_order()) == kinds)
        check("…with a fresh Skills store, which is the answer you want "
              "when the vault underneath changed",
              b2.skills is not None and b2.skills is not b.skills)
        check("compose() still works after the second pass",
              extensions.compose()["extensions"]["counts"] == counts)
        # Not "still registered" — registered ONCE. A step-kind registry
        # that appends would stack a second copy of every check here, and
        # the symptom is every save-time problem reported twice in the one
        # place a person is reading a refusal carefully.
        doubled = [k for k in wv.STEP_KINDS if len(wv.step_validators(k)) != 1]
        check("…and every step kind is still registered exactly once, not "
              "twice", not doubled,
              str({k: len(wv.step_validators(k)) for k in doubled}))
        # Two distinct checkers (the wait-position rule, and `{{…}}`
        # reference resolution), each registered once.
        names = sorted(getattr(c, "__name__", "?") for c in wv._EXPRESSION_CHECKERS)
        check("…and the same for the whole-definition checkers: two, each once",
              len(wv._EXPRESSION_CHECKERS) == 2 and len(set(names)) == 2, str(names))

        print("\n…but a different owner for a taken name still refuses")
        try:
            extensions.register_area("agents", lambda: {})
            check("register_area refuses a stranger under a taken name", False,
                  "it accepted one")
        except extensions.AreaConflict as e:
            check("register_area refuses a stranger under a taken name", True)
            check("…and names both sides", "agents" in str(e) and "view" in str(e),
                  str(e))

        print("\nthe trigger engine is on its own switch")
        from vori import triggers as engine
        engine.stop()
        CFG.TRIGGERS = False
        check("TRIGGERS off: start_triggers() returns None",
              boot.start_triggers() is None)
        check("…and no engine exists", engine.engine() is None)
        boot.stop_triggers()          # must be safe with nothing started
        check("…and stopping nothing is safe", engine.engine() is None)
        CFG.TRIGGERS = True
        eng = boot.start_triggers(tick_s=3600)
        try:
            check("TRIGGERS on: an engine starts", eng is not None)
            check("…and it is the process's one engine", engine.engine() is eng)
            check("…and its thread is alive", eng is not None and eng.alive())
            check("…and a second start returns the same one",
                  boot.start_triggers(tick_s=3600) is eng)
        finally:
            boot.stop_triggers()
        check("stop_triggers() joins it", engine.engine() is None)
        check("…and the thread is gone", eng is None or not eng.alive())
        CFG.TRIGGERS = False

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
