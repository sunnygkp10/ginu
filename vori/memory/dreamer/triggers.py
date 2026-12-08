"""The dreamer runs on a trigger, seeded on every install.

Until now the pass only ran when somebody asked for it, so memory only
grew when somebody remembered to grow it. It ships as a default trigger
instead, on the precedent the update-check already set: vori creates nine
vault directories on first boot without asking, and one visible trigger
is not a different kind of thing. Both are seeded `locked=False` — the
user can see them, disable them and delete them, and a deletion is an
answer a later restart must not overturn.

**Two triggers, different jobs.**

`memory-pass` — *the session goes quiet.* A stretch of quiet is when
there is fresh material and nobody waiting. Explicitly **not** on vori
start: at start there is nothing new to read, and a session left running
for three days would never get a pass at all.

`memory-catch-up` — *boot, as catch-up.* Sessions get killed, and a crash
would otherwise lose the pass entirely. Its question is "is anything
unprocessed", not "do a pass now" — `scope.pending()` answers it without
paying to read the logs, and the usual outcome is `skipped`.

**Why "idle" is not a source kind.** The engine's four sources are
`schedule`, `startup`, `task_finished` and `file_change`; idleness is a
fact about the conversation, which the engine cannot see and should not
learn to. So `memory-pass` rides an ordinary `schedule` that asks every
`DREAMER_IDLE_CHECK_S` whether the session has been quiet for
`DREAMER_IDLE_S`, and answers `skipped` when it has not. That is exactly
what a system trigger is for (`vori/triggers.py`: "a callback, not a
verb") — the definition on disk is real and readable, and the decision
stays in the one place that can make it.

**The definitions are written here, not by `register_system_trigger`.**
That helper only knows how to seed a `schedule` source with `catch_up`
on, and one of these two is a `startup` source. `seed=False` plus a call
to `ensure_system_trigger` is the escape hatch its own docstring names,
and it is the same shape `update_check.register` uses for its seed-once
marker.

**One pass at a time, and not too often.** `Dreamer.run` already ignores
a second call while one is running. `DREAMER_MIN_GAP_S` is the other
half: a pass that commits moves the vault head, which makes the next
check see "the vault has moved" and want another pass. That is correct —
hygiene should re-examine what consolidation just wrote — but it must not
become a treadmill of model calls on a quiet evening.
"""
from __future__ import annotations

from typing import Any, Callable

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

import yaml

from ... import clock
from ...config import CFG
from ...storage import paths as storage_paths
from . import scope as scope_mod

#: The two slugs, and the subsystem that owns them
#: (`register_system_trigger`'s `owner`, so nothing else can take them).
IDLE_SLUG = "memory-pass"
BOOT_SLUG = "memory-catch-up"
OWNER = "dreamer"

#: `settings.memory.<this>` — written once, the first time the
#: definitions are ever seeded, and never again. Not the files' own
#: presence: both are deletable, and "does the file exist" would
#: resurrect at the next restart exactly what a deletion meant.
SEEDED_KEY = "dreamer_triggers_seeded"

#: When the last pass finished, this process. Process-local on purpose:
#: the durable answer is the pass log itself, which `_too_soon` reads;
#: this is only the cheap check that avoids opening it on every tick.
_last_pass_at: float = 0.0


def _settings_path():
    return storage_paths.vault() / "settings" / "settings.yaml"


def _memory_settings() -> dict[str, Any]:
    from ...storage import defaults
    try:
        text = _settings_path().read_text(encoding="utf-8")
    except OSError:
        text = ""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        data = {}
    block = defaults.merged(data).get("memory")
    return dict(block) if isinstance(block, dict) else {}


def _seeded() -> bool:
    return bool(_memory_settings().get(SEEDED_KEY))


def _mark_seeded() -> None:
    """Write the marker directly, the bootstrap-exception way
    `update_check._mark_seeded` does: no `VaultWriter` is guaranteed to
    exist at registration time, and none is needed for a fact this
    durable. Read fresh so a concurrent settings write is merged onto
    rather than clobbered."""
    path = _settings_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    block = dict(data.get("memory") or {})
    block[SEEDED_KEY] = True
    data["memory"] = block
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")


def _definitions() -> list[dict[str, Any]]:
    """What the two trigger files say. `use_when` carries the honest
    sentence the interval alone cannot: `memory-pass`'s schedule is how
    often it *asks*, not how often it runs."""
    return [
        {"slug": IDLE_SLUG, "name": "memory pass",
         "use_when": f"the conversation has been quiet for "
                     f"{int(CFG.DREAMER_IDLE_S // 60)} minutes and there is "
                     f"something new to read",
         "trigger_source": {"kind": "schedule",
                            "interval_s": int(CFG.DREAMER_IDLE_CHECK_S),
                            "catch_up": False},
         "action": {"kind": "call", "verb": "ext memory dream"}},
        {"slug": BOOT_SLUG, "name": "memory catch-up",
         "use_when": "Ginu starts and the last session ended without its "
                     "memory pass",
         "trigger_source": {"kind": "startup"},
         "action": {"kind": "call", "verb": "ext memory dream"}},
    ]


def _seed_definitions() -> list[str]:
    """Write both files if they have never been seeded. Returns the
    vault-relative paths actually written."""
    from ...extensions import triggers as trigger_defs

    written: list[str] = []
    for fields in _definitions():
        rel = trigger_defs.ensure_system_trigger(fields, locked=False)
        if rel:
            written.append(rel)
    return written


def _commit_seed(rels: list[str]) -> None:
    """Commit the freshly seeded definitions, for the reason
    `update_check._commit_seed` gives: these are deletable from the
    moment they exist, and `delete_trigger`'s `git add` has nothing to
    stage for a path git has never heard of."""
    from ...storage import git
    from ...storage.vault import commit_message

    root = storage_paths.vault()
    git.add(root, rels)
    git.commit(root, commit_message(
        "vori: seed the memory pass triggers", actor="vori",
        reason="seed-dreamer-triggers"))


# ── the two callbacks ────────────────────────────────────────────────────

def _too_soon(now: float) -> float:
    """Seconds still to wait before another pass is allowed, or 0."""
    gap = float(CFG.DREAMER_MIN_GAP_S)
    if _last_pass_at and now - _last_pass_at < gap:
        return gap - (now - _last_pass_at)
    return 0.0


def _run_pass(system, reason: str) -> dict[str, Any]:
    """Start a pass if there is anything to process. Never blocks the
    engine's thread: `Dreamer.run(block=False)` puts the pass on its own
    thread and hands back its id, which becomes the run record's `ref`."""
    global _last_pass_at
    now = clock.wall()
    wait = _too_soon(now)
    if wait:
        return {"outcome": "skipped",
                "detail": f"a pass ran {int((now - _last_pass_at) / 60)} "
                          f"minutes ago"}
    try:
        verdict = scope_mod.pending(system.vault)
    except Exception as e:                      # noqa: BLE001
        # An unreadable pass log is not a reason to refuse to think; run
        # and let the pass itself decide what it can see.
        verdict = {"pending": True, "why": f"could not check ({e})"}
    if not verdict.get("pending"):
        return {"outcome": "skipped", "detail": str(verdict.get("why") or "")}
    pass_id = system.dreamer.run(block=False)
    if pass_id is None:
        return {"outcome": "skipped", "detail": "a pass is already running"}
    _last_pass_at = now
    return {"outcome": "started", "ref": pass_id,
            "detail": f"{reason}: {verdict.get('why')}"}


def idle_callback(system, idle_s: Callable[[], float]) -> Callable[[], dict]:
    def run() -> dict[str, Any]:
        if not CFG.DREAMER_TRIGGERS:
            return {"outcome": "skipped", "detail": "dreamer triggers are off"}
        try:
            quiet = float(idle_s())
        except Exception:
            quiet = 0.0
        if quiet < float(CFG.DREAMER_IDLE_S):
            # Not an error and not a failure to run: the session is in
            # use, which is the one time a pass must not start.
            return {"outcome": "skipped",
                    "detail": f"the session is not idle ({int(quiet)}s quiet)"}
        return _run_pass(system, "idle")
    return run


def boot_callback(system) -> Callable[[], dict]:
    def run() -> dict[str, Any]:
        if not CFG.DREAMER_TRIGGERS:
            return {"outcome": "skipped", "detail": "dreamer triggers are off"}
        return _run_pass(system, "catch-up")
    return run


# ── registration ─────────────────────────────────────────────────────────

def register(system, *, idle_s: Callable[[], float]) -> list[str]:
    """Wire both triggers in. Returns the slugs registered.

    Called every boot, like `update_check.register`, because the callback
    half is process memory and dead without it. The on-disk half is
    seeded once, ever, gated on `_seeded()`.

    Never raises: a session that cannot seed a memory trigger is still a
    session, and the dreamer can still be run by hand.
    """
    from ... import triggers as engine

    try:
        engine.register_system_trigger(
            IDLE_SLUG, schedule=float(CFG.DREAMER_IDLE_CHECK_S),
            callback=idle_callback(system, idle_s), owner=OWNER, seed=False)
        engine.register_system_trigger(
            BOOT_SLUG, schedule=float(CFG.DREAMER_IDLE_CHECK_S),
            callback=boot_callback(system), owner=OWNER, seed=False)
    except Exception:
        return []
    try:
        if not _seeded():
            written = _seed_definitions()
            if written:
                _commit_seed(written)
            _mark_seeded()
    except Exception:
        pass                # the callbacks are live either way
    return [IDLE_SLUG, BOOT_SLUG]
