"""The `onboarding_*` acts — the page's side of the first run.

Registered through `StateServer.register_act` beside the session's own
acts (design §4.2), so the browser reaches them the same way it reaches
everything else and there is no second door.

Two paths write the same record. On the desktop the **shell** writes it
at the gate, because that is the only moment no session exists; in a
plain browser tab against a terminal-started session there is no shell,
so these acts write it instead — through `record.py`, in the same shape,
so the two paths cannot drift.

Every act is idempotent. The connection replays queued acts after a
reconnect, so re-sending one for a step that is already answered must be
an `ok` no-op rather than a second write.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .. import __version__
from . import record


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── what the page sees ───────────────────────────────────────────────────

def view(session: Any, rec: record.FirstRunRecord | None = None) -> dict:
    """`SessionSlice.onboarding`, built from the record and this session.

    The record is the truth about *how far the first run got*; the session
    supplies what is true right now — which prerequisites passed, which
    CLIs are here. Neither is stored in the other.
    """
    if rec is None:
        rec = record.load()
    rows = getattr(session, "_prereqs", None) or []
    agreement = rec.agreement if rec else {}
    return {
        "step": record.current_step(rec),
        "steps": dict(rec.steps) if rec else {},
        "prereqs": [r.as_dict() for r in rows],
        "clis": _clis(),
        "engine": _engine_choice(session, rec),
        # Settings › Data's Agreement row (§12.2) — just enough to show
        # what was accepted and when, never the hash a screen has no use
        # for.
        "agreement": {"version": agreement.get("version") or "",
                      "accepted_at": agreement.get("accepted_at") or ""},
        # The live halves, owned by `import_acts.py` (§9.4): a scan and an
        # import run on threads and report through here, so what the page
        # sees is whatever the last one left behind.
        "scan": dict(getattr(session, "_onboarding_scan", None)
                     or {"state": "idle", "groups": []},
                     roots=list(rec.scan_roots) if rec else []),
        "import": dict(getattr(session, "_onboarding_import", None)
                       or {"state": "idle", "done": 0, "total": 0,
                           "errors": []}),
        "imports": list(rec.imports) if rec else [],
        # The one running (or last-finished) install, owned by
        # `install_acts.py`: which row, and a plain reason on failure.
        "install": dict(getattr(session, "_onboarding_install", None)
                        or {"id": "", "state": "idle", "error": ""}),
    }


def _clis() -> list[dict]:
    """The CLI rows, from the last probe. `snapshot()` rather than
    `probe()`: this runs on every publish, and a publish must never cost
    three process spawns."""
    try:
        from .. import cli_discovery
        return [cli_discovery.snapshot()[c.id] for c in cli_discovery.CLIS]
    except Exception:       # noqa: BLE001
        return []


def _engine_choice(session: Any, rec: record.FirstRunRecord | None) -> str:
    """Which CLI the user picked, wherever the answer currently lives: the
    vault when it took it, the record when the vault was not up (§8.3)."""
    if rec is not None and rec.pending_engine:
        return rec.pending_engine
    try:
        from .. import models
        return models.read_engine_settings()["platform"]
    except Exception:       # noqa: BLE001
        return ""


def publish(session: Any, rec: record.FirstRunRecord | None = None) -> None:
    """Push the onboarding view onto the session slice.

    `kind="onboarding_changed"` so the relay flushes it rather than
    folding it into the next periodic update — every one of these is a
    screen the user is waiting on.
    """
    pen = getattr(session, "_state_session", None)
    if pen is None:
        return
    data = view(session, rec)
    try:
        pen.update(lambda d: d.update(onboarding=data),
                   kind="onboarding_changed")
    except Exception:       # noqa: BLE001 — a publish failure must never
        pass                # take down the act that triggered it


# ── the gate, in a browser tab ───────────────────────────────────────────

def _legal_mismatch(params: dict) -> str:
    """"" when the page's hashes are the ones this build ships, else the
    refusal.

    This is what binds the record to the text that was actually shown. A
    page that sends a version or hash the session does not know is either
    older than the build or not ours, and recording "accepted v2" against
    v1's bytes would make the record a lie in exactly the way its hash
    exists to prevent.
    """
    legal = record.shipped_legal()
    if not legal:
        # No manifest in this build. There is nothing to check against, so
        # there is nothing to refuse — the release gate that requires a
        # real manifest is the build's job (§2.2), and refusing here would
        # only mean a developer build could never be accepted at all.
        return ""
    for key, prefix in (("terms", "terms"), ("privacy", "privacy")):
        want = legal.get(key) or {}
        got_v = str(params.get(f"{prefix}_version") or "")
        got_h = str(params.get(f"{prefix}_sha256") or "")
        if want.get("version") and got_v != want["version"]:
            return (f"this build ships {key} version {want['version']}, "
                    f"not {got_v or '(none)'}")
        if want.get("sha256") and got_h != want["sha256"]:
            return f"the {key} text does not match the one this build ships"
    return ""


def accept(session: Any, params: dict) -> tuple[bool, str]:
    """Write the acceptance record. The browser-tab half of §2.4."""
    why = _legal_mismatch(params)
    if why:
        return False, f"the agreement was not accepted — {why}"

    rec = record.load() or record.FirstRunRecord()
    now = _utcnow()
    legal = record.shipped_legal()
    disclosure = str(params.get("disclosure_version")
                     or legal.get("disclosure_version") or "")
    rec.agreement = {
        "version": str(params.get("terms_version") or ""),
        "sha256": str(params.get("terms_sha256") or ""),
        "accepted_at": now, "app_version": __version__,
        "declined_at": None,
    }
    rec.privacy_notice = {
        "version": str(params.get("privacy_version") or ""),
        "sha256": str(params.get("privacy_sha256") or ""),
    }
    # ON-5: a separate decision on the same screen, and never acceptance.
    # It is recorded here because it was made here, not because accepting
    # the agreement implied it.
    rec.reporting = {
        "enabled": bool(params.get("reporting_enabled", False)),
        "disclosure_version": disclosure,
        "decided_at": now, "app_version": __version__,
        "changed_at": None,
    }
    try:
        record.save(rec)
    except OSError as e:
        return False, f"the acceptance could not be written — {e}"
    # ON-5: the reporting choice is made on this same screen, so the
    # settings slice has to learn it here too. The record is the truth and
    # Settings › Data renders the slice, so an accept that skipped this
    # would tell someone who had just turned reporting on that it is off —
    # in the session that made the choice, and in every one after it.
    _publish_reporting(session, rec)
    # A new acceptance while signed in is copied to the account now rather
    # than at the next boot (vori-server ADR 0032). Background and best
    # effort: the record just written is the acceptance, the copy is not.
    account = getattr(session, "_account", None)
    if account is not None:
        try:
            account.sync_agreement_soon()
        except Exception:       # noqa: BLE001 — never fails the accept
            pass
    return True, "agreement accepted"


def decline(session: Any, _params: dict | None = None) -> tuple[bool, str]:
    """Record the decline and end the session (ON-6).

    Only the marker is written — no reporting choice, no steps, nothing
    that would look like a decision the user did not make. A terminal
    session has already created the vault by the time this runs, which is
    why ON-6's "nothing under the vori home" is a promise about the app
    (§2.1); what this path can honour, and does, is that declining leaves
    nothing behind that pretends the agreement was accepted.
    """
    legal = record.shipped_legal()
    rec = record.FirstRunRecord()
    rec.agreement = {
        "version": str((legal.get("terms") or {}).get("version") or ""),
        "declined_at": _utcnow(), "accepted_at": None,
        "app_version": __version__,
    }
    try:
        record.save(rec)
    except OSError as e:
        return False, f"the decline could not be written — {e}"
    publish(session, rec)
    try:
        session.shutdown()
    except Exception as e:       # noqa: BLE001
        return True, f"agreement declined; the session did not stop cleanly — {e}"
    return True, "agreement declined"


# ── looking again ────────────────────────────────────────────────────────

def recheck(session: Any, _params: dict | None = None) -> tuple[bool, str]:
    """Re-run the prerequisite check, and retry the vault boot if git
    arrived since the last one.

    This is ON-11's whole point, and the reason `_work_start` was split
    (§5.3): someone opens the prerequisites screen, sees "git isn't
    installed — memory is off", runs the install command, presses
    *Re-check*, and has memory. Without this the only way to pick up a
    prerequisite they just installed is to restart the session, which on
    the desktop means finding a terminal — the exact thing a first run is
    supposed to make unnecessary.

    The boot runs on a thread: it opens a git repository, builds an index
    and starts the extensions areas, and the act handler runs on the
    connection's reader thread, which must not block on any of that.
    """
    if (_params or {}).get("manual"):
        # A press, not the screen's own poll: it also lifts every "no" the user
        # gave a just-in-time install, so the next request may ask again.
        from . import capability_ask
        capability_ask.clear_refusals()
    session._prereqs = _check_rows(session)
    publish(session)
    _keep_cli_reachable(session._prereqs)
    _apply_setup_engine(session)
    _revive_brain(session, session._prereqs)

    blocked = ""
    try:
        blocked = session._vault_blocked_by_prereq()
    except Exception:       # noqa: BLE001
        pass
    if blocked or getattr(session, "_work", None) is not None:
        # Nothing to retry: either the prerequisite is still missing, or
        # the vault is already up and `_work_boot()` would no-op anyway.
        return True, "rechecked"
    if not getattr(session, "_vault_boot_attempted", True):
        # `start()` has not reached its own vault boot yet — the Prereqs
        # screen sends this on mount, and on a cold machine that lands
        # while `start()` is still in `preimport.join()`. Its boot is
        # coming; booting here instead would race it for the vault lock
        # (run 36818507273) and open the vault before torch is imported,
        # which is the import deadlock `_torch_preload` exists to prevent.
        return True, "rechecked"

    import threading

    def _retry() -> None:
        try:
            session._work_boot()
        except Exception as e:      # noqa: BLE001 — including a held lock,
            # which is fatal at boot but must not kill a running session on
            # a button press; the reason goes to the screen instead.
            session._publish_vault_unavailable(str(e))
            publish(session)
            return
        publish(session)

    threading.Thread(target=_retry, name="onboarding-recheck",
                     daemon=True).start()
    return True, "rechecked — opening the vault"


def _keep_cli_reachable(rows: list) -> None:
    """A CLI that turned up in `~/.local/bin` (the native installer, run
    from our button or by hand) is put on the login shells' PATH too, so a
    terminal opened later finds it. Idempotent; a no-op once it is there."""
    try:
        import os
        from . import installer
        if os.path.isfile(os.path.join(os.path.expanduser("~"),
                                       ".local", "bin", "claude")):
            installer.fix_cli_path()
    except Exception:       # noqa: BLE001 — housekeeping, never a failure
        pass


def _apply_setup_engine(session: Any) -> None:
    """A CLI chosen or readied during setup becomes the main engine *now*,
    not only when the vault next boots. `apply_pending_engine` was called
    from `_work_boot()` alone, so a vault that opened before the CLI was
    installed (the usual order on a machine with git) left the choice in
    the record for good and the session kept its Claude default — "no CLI
    found" for a user who chose Codex."""
    if getattr(session, "_work", None) is None:
        return          # `_work_boot()` will apply it
    try:
        apply_pending_engine(session)
    except Exception:       # noqa: BLE001 — never fail a recheck on it
        pass


def note_setup_cli(platform: str) -> None:
    """The user installed or signed in to this CLI during first-run setup:
    it is the one picked, so it is the pending engine — over whatever
    `prereqs._maybe_preselect_engine` filled in by detection order. Does
    nothing once the Engine step is answered or the user picked an engine
    (a real choice is never overruled), and never raises."""
    try:
        from .. import models
        rec = record.load()
        if rec is None or rec.steps.get("engine") != "pending":
            return
        if rec.engine_chosen == "user" or rec.pending_engine == platform:
            return
        if models.bridge_unavailable_reason(platform):
            return
        rec.pending_engine = platform
        record.save(rec)
    except Exception:       # noqa: BLE001
        pass


def _revive_brain(session: Any, rows: list) -> None:
    """The CLI row flipped to ready while the brain is down: bring it up
    now, in this process — the first run must not need a restart. On a
    thread, because the act handler runs on the connection's reader."""
    if not getattr(session, "_brain_error", None):
        return
    if not any(getattr(r, "id", "") == "cli" and getattr(r, "ok", False)
               for r in rows):
        return
    import threading

    def _up() -> None:
        try:
            session._retry_brain()
        except Exception:       # noqa: BLE001 — the next turn retries too
            pass

    threading.Thread(target=_up, name="onboarding-brain", daemon=True).start()


# ── the engine choice ────────────────────────────────────────────────────

def engine(session: Any, params: dict) -> tuple[bool, str]:
    """ON-14: which CLI vori talks through.

    One setting and one refusal rule, shared with the Engine settings page
    — `_set_engine_platform` is the same function that page calls, so a
    non-driveable id is refused in the registry's own words in both places
    and there is no second opinion about what is choosable.

    The one thing this adds is what happens when the vault is not up. The
    Engine screen can come before the vault does (git missing, prerequisite
    not yet fixed), and losing someone's answer because the store that
    holds it was not ready is the kind of small betrayal a first run cannot
    afford. The answer goes into the first-run record instead and
    `_work_boot()`'s success path transfers it — so a missing optional
    prerequisite delays the write, never the decision.
    """
    platform = str(params.get("platform") or "")
    if not platform:
        return False, "no engine named"

    if getattr(session, "_work", None) is None:
        # Still refuse an id the registry cannot drive. The vault being
        # down is a reason to defer the write, never a reason to accept an
        # answer that will be refused later, when the screen that could
        # have explained it is long gone.
        from .. import models
        if platform not in models.REGISTRY:
            return False, (f"unknown platform {platform!r} — choose one of "
                           f"{', '.join(models.REGISTRY)}")
        reason = models.bridge_unavailable_reason(platform)
        if reason:
            return False, reason
        rec = record.load() or record.FirstRunRecord()
        rec.pending_engine = platform
        rec.engine_chosen = "user"
        try:
            record.save(rec)
        except OSError as e:
            return False, f"the choice could not be kept — {e}"
        publish(session, rec)
        return True, f"{platform} kept until the vault is ready"

    ok, why = session._set_engine_platform(platform)
    if ok:
        _clear_pending_engine(chosen="user")
        publish(session)
    return ok, why


def _clear_pending_engine(chosen: str = "") -> None:
    rec = record.load()
    if rec is None or not (rec.pending_engine or chosen):
        return
    rec.pending_engine = None
    if chosen:
        rec.engine_chosen = chosen
    try:
        record.save(rec)
    except OSError:
        pass


def apply_pending_engine(session: Any) -> str:
    """Write a deferred engine choice now that the vault is up, and clear
    it. Called from `_work_boot()`'s success path; returns the platform it
    landed, or "" when there was nothing waiting.

    Never raises. This runs inside a boot, and a first-run preference that
    cannot be written is not a reason to fail the vault that just opened.
    """
    rec = record.load()
    if rec is None or not rec.pending_engine:
        return ""
    platform = rec.pending_engine
    try:
        ok, _why = session._set_engine_platform(platform)
    except Exception:       # noqa: BLE001
        ok = False
    if not ok:
        return ""
    rec.pending_engine = None
    if rec.engine_chosen != "user":
        rec.engine_chosen = "setup"
    try:
        record.save(rec)
    except OSError:
        pass
    publish(session, rec)
    return platform


# ── moving through the steps ─────────────────────────────────────────────

def step(session: Any, params: dict) -> tuple[bool, str]:
    """Answer one step: `{step, state}` where state is `done` or `skipped`.

    Idempotent on purpose. The connection replays queued acts after a
    reconnect, so a re-send for a step that already has this answer must
    be an `ok` no-op — not a second write, and above all not a second
    `completed_at`.

    `skipped` is a real answer, not a missing one (ON-44): it is what
    lets a first run finish with a step the user chose not to do, and the
    finish screen's skip is the one that decides whether the profile
    seeding ever happens (§10.5).
    """
    name = str(params.get("step") or "")
    state = str(params.get("state") or "")
    if name not in record.STEPS:
        return False, f"not an onboarding step: {name!r}"
    if state not in ("done", "skipped"):
        return False, f"a step is answered done or skipped, not {state!r}"

    rec = record.load()
    if rec is None or not record.accepted(rec):
        return False, "the agreement has not been accepted"
    if rec.steps.get(name) == state:
        return True, f"{name} is already {state}"

    record.mark(rec, name, state)
    try:
        record.save(rec)
    except OSError as e:
        return False, f"the step could not be recorded — {e}"
    if name == "finish":
        # The skip is a decision the register owns directly, not something
        # it has to read back out of the step state: "I'll fill the profile
        # in Settings" declines the voice ask; "ask me later" arms it.
        try:
            from .. import profile_ask
            profile_ask.apply("decline" if state == "skipped" else "on")
        except Exception:       # noqa: BLE001 — the step is already recorded
            pass
    publish(session, rec)
    return True, f"{name} {state}"


def reporting(session: Any, params: dict) -> tuple[bool, str]:
    """ON-5's off switch, owned by onboarding wherever it is thrown — the
    gate's control and Settings › Data's row write through here.

    `changed_at` is stamped rather than `decided_at` overwritten: when the
    choice was first made, against which disclosure, is the part of the
    record that has to survive, and a later flip is a different fact.
    """
    if "enabled" not in params:
        return False, "no reporting choice given"
    enabled = bool(params.get("enabled"))

    rec = record.load()
    if rec is None:
        return False, "there is no first-run record to change"
    if bool(rec.reporting.get("enabled")) == enabled:
        _publish_reporting(session, rec)
        return True, f"usage reporting is already {'on' if enabled else 'off'}"

    rec.reporting = dict(rec.reporting)
    rec.reporting["enabled"] = enabled
    rec.reporting["changed_at"] = _utcnow()
    try:
        record.save(rec)
    except OSError as e:
        return False, f"the choice could not be written — {e}"
    _publish_reporting(session, rec)
    return True, ("usage reporting on" if enabled else
                  "usage reporting off — no new reports")


def _note_settings() -> None:
    """Hand the ON-5 choice to the settings slice, which has one writer.

    Never raises: the record on disk is the decision, and a screen that
    did not repaint is not a reason to fail the act that wrote it.
    """
    try:
        from ..state import settingspen
        settingspen.note_reporting()
    except Exception:       # noqa: BLE001
        pass


def _publish_reporting(session: Any, rec: record.FirstRunRecord) -> None:
    _note_settings()
    publish(session, rec)


def seed_reporting() -> None:
    """Boot: read the recorded ON-5 choice back into the settings slice.

    `settings.reporting` is written from the record in exactly two places
    and neither is on the way up: `settingspen._seed` derives it, but only
    runs when the settings pen is first claimed, and no boot claims it;
    `_publish_reporting` runs only from the acts. So a choice made at the
    gate — in a browser tab, or by the shell, which writes the record with
    no session alive to tell — was recorded and then invisible to
    Settings › Data in every session afterwards, including a reload of the
    one that made it. The screen renders the slice, and the slice kept its
    schema default (the onboarding audit §3.1).

    Called once from `VoiceSession.start()`, beside the boot publish.
    """
    _note_settings()


def _check_rows(session: Any) -> list:
    """The session's own prerequisite check when it has one (so the two
    cannot answer differently), else the module's."""
    checker = getattr(session, "_prereqs_check", None)
    if checker is not None:
        return checker()
    from . import prereqs
    return prereqs.check()


# ── registration ─────────────────────────────────────────────────────────

def register(server: Any, session: Any) -> None:
    """Hang every onboarding act on the socket."""
    server.register_act("onboarding_accept", lambda p: accept(session, p))
    server.register_act("onboarding_decline", lambda p: decline(session, p))
    server.register_act("onboarding_recheck", lambda p: recheck(session, p))
    server.register_act("onboarding_engine", lambda p: engine(session, p))
    server.register_act("onboarding_step", lambda p: step(session, p))
    server.register_act("onboarding_reporting", lambda p: reporting(session, p))

    # The scan/import/revert three, which run on threads and report
    # through the slice rather than through their return value (§9.4).
    from . import import_acts
    import_acts.register(server, session)

    # The install action (ON-7 addendum) — same shape, its own module.
    from . import install_acts
    install_acts.register(server, session)
