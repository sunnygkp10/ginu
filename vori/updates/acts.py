"""The updates acts (updates-and-distribution §2.5, §4.5).

Registered from `vori/session.py` beside every other act. This module is
the on-demand half of the check and the consent boundary, and nothing
else crosses into it: onboarding's native "check for update" menu item
emits the Tauri event `vori://check-for-update`, the web layer listens
for it and dispatches `connection.act('update_check')`, and that lands
here.

**`register_act`'s handler runs on the connection's reader thread.** Its
own docstring says "must be quick or hand off", and a five-second network
read is not quick: held there it would stall every other act and every
patch on that socket for the length of a timeout. So the act hands off to
a short-lived thread and answers immediately. The answer the person sees
is the slice arriving a moment later, pushed by the pen from the worker
thread — the ordinary path, not a second one.

Only one check runs at a time. A second press while one is in flight is
answered in words rather than queued: two simultaneous reads of the same
static object would race to write the same slice for no gain, and
`send-to-finished-lies` is the record of what a verb that pretends costs.
"""

from __future__ import annotations

import threading

from . import check as _check

_lock = threading.Lock()
_running = False


def in_flight() -> bool:
    with _lock:
        return _running


def update_check(params: dict | None = None) -> tuple[bool, str]:
    """`server.register_act`'s handler. No params.

    Returns immediately; `run_check(force=True)` runs on its own thread
    and the slice is pushed when it resolves — including, on a failure,
    the `check_error` that keeps the button from looking broken (§2.5).
    """
    global _running
    with _lock:
        if _running:
            return False, "a check is already running"
        _running = True

    def _run() -> None:
        global _running
        try:
            _check.run_check(force=True)
        except Exception as e:  # noqa: BLE001
            # `run_check` catches its own network failures, so reaching
            # here means a bug rather than a bad network. A daemon thread
            # dying loudly would print a traceback over a live prompt and
            # still leave the person staring at a button that did nothing;
            # say it on the slice instead, where they are already looking.
            from . import pen
            pen.note_check_error(f"the check failed unexpectedly: {e}")
        finally:
            with _lock:
                _running = False

    threading.Thread(target=_run, name="update-check", daemon=True).start()
    return True, "checking"


# ── dismissal: waving one exact version away (§4.4, FR-11) ───────────────

def update_dismiss(params: dict | None = None) -> tuple[bool, str]:
    """Hide the indication for one version, named exactly.

    The refusal is the point. `dismissed_version` is compared to `latest`
    as a string, so a dismissal written for anything other than the
    version actually on offer would either hide nothing (harmless but
    confusing) or — if a later check moved `latest` between the render
    and the click — hide a version the person never saw. Both are answered
    in words rather than written: `send-to-finished-lies` is the record of
    what a verb that pretends costs.

    There is no "dismiss forever" and no "remind me in N days". 0.2.1 is a
    different string from 0.2.0 and raises the chip again on its own,
    which is the whole mechanism (FR-11).
    """
    version = str((params or {}).get("version") or "").strip()
    if not version:
        return False, "no version to dismiss"

    from . import pen
    latest = str(pen.view().get("latest") or "")
    if not latest:
        return False, "no update has been found to dismiss"
    if version != latest:
        return False, (f"{version} is not the version on offer — "
                       f"the latest is {latest}")

    try:
        _check.dismiss(version)
    except OSError as e:
        return False, f"could not write the dismissal: {e}"
    pen.note_dismissed(version)
    return True, f"{version} dismissed"


# ── the single setting (§4.5, FR-9) ──────────────────────────────────────

#: How the act reaches the vault writer. A callable rather than the writer
#: itself, because the acts are registered while the vault is still
#: booting: holding the handle here would freeze in `None` for the life of
#: the session. `session.py` passes a lambda that looks it up each time.
_writer_get = None


def update_set_auto(params: dict | None = None) -> tuple[bool, str]:
    """`settings.updates.auto_update`, on or off.

    The vault is the record and the slice is the mirror, in that order: the
    write happens first and the slice is re-read from the file afterwards,
    so a failed write leaves the switch showing what is actually stored
    rather than what was clicked.
    """
    p = params or {}
    if "on" not in p:
        return False, "no value — update_set_auto takes on: true or false"
    on = bool(p.get("on"))

    from . import prefs
    writer = _writer_get() if _writer_get is not None else None
    try:
        prefs.set_auto_update(on, writer=writer, actor="user")
    except Exception as e:  # noqa: BLE001 — stated, never swallowed
        prefs.mirror()
        return False, f"could not write the setting: {e}"
    prefs.mirror()
    return True, ("updates will be fetched in the background and applied "
                  "at the next restart" if on else
                  "Ginu will ask before fetching an update")


# ── the consent boundary (§4.5, FR-8) ────────────────────────────────────

#: The Tauri event a consented fetch becomes. Named here because Python
#: cannot emit it: the shell has no socket to the session, so the page is
#: the bridge in both directions, and the act's success carries the event
#: name rather than the web layer hard-coding a second copy of it.
FETCH_EVENT = "vori://update-fetch"


def update_fetch(params: dict | None = None) -> tuple:
    """Yes, fetch this version. **The consent boundary, and nothing more.**

    This act does not download. It checks that the thing being consented
    to is the thing that was shown, and returns the event the shell acts
    on — `vori://update-fetch`, carrying the version. The Rust side calls
    the updater plugin's `check()` then `download()`; the plugin is the
    only code that verifies the signature (§8).

    Four refusals, all stated in words. `send-to-finished-lies` is the
    record of what a verb that pretends costs, and this is the verb where
    pretending means installing software on somebody's machine:

    - no manifest has ever been read — there is nothing to consent to;
    - `version` is not the version on offer — the only thing the person
      can have been looking at is `latest`, so anything else is a stale
      click or a caller guessing;
    - nothing is on offer for this machine (`available` false) — a
      `latest` equal to the running version, or a release with no artefact
      for this platform, is not a fetchable update;
    - `stage` is not `idle` — a fetch is already in flight, ready to
      install, or failed and waiting to be looked at.

    **It deliberately does not set `stage` itself.** The shell owns that
    transition (phase 4), and for a reason: this act cannot know whether a
    shell heard the event at all — in a plain browser tab nothing does.
    Marking `fetching` here would leave that tab showing a download that
    is not happening, forever, and a permanent lie is worse than the
    millisecond window in which a very fast second click gets through and
    is answered by the plugin instead.
    """
    version = str((params or {}).get("version") or "").strip()
    if not version:
        return False, "no version to fetch"

    from . import pen
    s = pen.view()
    latest = str(s.get("latest") or "")
    if not latest:
        return False, "no update has been found — check for one first"
    if version != latest:
        return False, (f"{version} is not the version on offer — "
                       f"the latest is {latest}")
    if not s.get("available"):
        return False, f"{version} is not an update this machine can install"
    stage = str(s.get("stage") or "idle")
    if stage != "idle":
        return False, _stage_refusal(stage, latest)

    return True, f"fetching {version}", {"event": FETCH_EVENT,
                                         "version": version}


def _stage_refusal(stage: str, version: str) -> str:
    return {
        "fetching": f"{version} is already downloading",
        "ready": f"{version} is downloaded and installs when you restart Ginu",
        "failed": f"the last attempt at {version} failed — check the reason first",
    }.get(stage, f"a fetch is already in progress ({stage})")


# ── the shell's answer (§5.1 steps 1-2, phase 4's writer) ────────────────

_STAGES = ("idle", "fetching", "ready", "failed")


def update_stage(params: dict | None = None) -> tuple[bool, str]:
    """The download's outcome, on its way back from the shell.

    The Tauri shell has no socket to the session — the page is the bridge
    in both directions — so `stage: "fetching"` → `"ready"` / `"failed"`
    arrives here as an act, dispatched by the web layer's listener, and is
    written by the one pen that owns this slice.

    An unknown stage is refused rather than written: `stage` drives what
    the settings group renders as its verb, and a value none of the four
    branches match would render as nothing at all.
    """
    p = params or {}
    stage = str(p.get("stage") or "")
    if stage not in _STAGES:
        return False, f"{stage!r} is not one of {', '.join(_STAGES)}"
    error = p.get("error")
    error = str(error) if error else None
    if stage == "failed" and not error:
        # A failure with no reason is the thing §8 exists to prevent: a
        # refused signature must become words, never a silent stall.
        error = "the download could not be verified"
    from . import pen
    pen.note_stage(stage, error if stage == "failed" else None)
    return True, stage


def register(server, *, writer_get=None) -> None:
    """Wire the acts this project owns.

    `writer_get` is how `update_set_auto` reaches the vault; without one it
    refuses in words rather than pretending the switch stuck."""
    global _writer_get
    _writer_get = writer_get
    server.register_act("update_check", update_check)
    server.register_act("update_dismiss", update_dismiss)
    server.register_act("update_set_auto", update_set_auto)
    server.register_act("update_fetch", update_fetch)
    server.register_act("update_stage", update_stage)

    # The switch on screen is the file's value, from the first paint — not
    # `false` until somebody clicks it.
    try:
        from . import prefs
        prefs.mirror()
    except Exception:  # noqa: BLE001 — a session without a vault is still a session
        pass
