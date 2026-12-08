"""Asking whether the operator has anything to say (service-notice plan).

One static object read over HTTPS, through the update check's own
`Fetcher` so the request cannot drift from the one the privacy notice
describes:

    GET {VORI_RELEASES_BASE_URL}/releases/notice.json

No query, no cookie, no body, the same fixed `User-Agent: vori-update-check`,
nothing about this install. The privacy notice lists exactly that set.

## Failure is a non-event

Any exception — DNS, TLS, timeout, a 403 or 5xx, malformed JSON, an
unknown `schema`, a body over 32 KB — is caught, noted at debug level and
returned as `skipped`. Never `error`: that is what drives the engine's
back-off and marks the trigger row red, and "the network was down" is not
an event. A failed fetch leaves the cache exactly as it was, so a flaky
network never erases a live outage notice; `ends` is the backstop.

A **404 is an answer**: no notice file, nothing to say, clear the cache.
Otherwise "delete the file" would not clear anything. A 200 with an empty
list clears too, and is what the operator script uploads by preference.

## Cadence

Once shortly after launch and then every 30 minutes. The engine's own
startup pass is not "at launch" for this job — it waits out one full
interval for a schedule that has never run, and fires a catch-up only when
a window was missed — so `launch_check` is its own short-delay timer,
registered beside the trigger. Both go through a timer thread with up to
two minutes of jitter, so a relay outage that makes every install restart
together does not become a synchronised wall of requests, and so the
engine thread is never held for the length of a timeout.

Nothing here is spoken, written to the transcript, sent to the model,
raised as an OS notification, a modal or a sound. The slice is the only
output.

## The cache is machine-local, never the vault

`~/.vori/local.json` under `service_notice`: the last good validated list
(so a restart while offline still shows a live outage) and, from the pen
and acts, the dismissed ids. See `docs/machine-local-state.md`.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from datetime import datetime, timezone
from typing import Any

from ..config import CFG
from ..storage import paths as storage_paths
from ..updates.check import CheckFailed, Fetcher, _short
from . import parse

#: Built from the releases base, like the update manifest: one host, one
#: distribution, so the privacy cover is the same as the update check's.
URL = f"{CFG.RELEASES_BASE_URL}/releases/notice.json"

#: Five seconds total, one attempt.
TIMEOUT_S = 5

LOCAL_KEY = "service_notice"

SLUG = "service-notice-check"
OWNER = "notices"

#: Thirty minutes is the right order for an emergency channel, and 48
#: requests a day of a ~1 KB file is nothing for a CDN.
INTERVAL_S = 1800

#: Up to two minutes of spread on every fetch.
JITTER_MAX_S = 120

#: The launch fetch waits this long before its jitter: never on the paint
#: path, and after the state store the pen needs has come up.
LAUNCH_DELAY_S = 8

_Timer = threading.Timer
_fetcher = Fetcher()
_file_lock = threading.RLock()


def _F(fetcher: Fetcher | None) -> Fetcher:
    return fetcher or _fetcher


def _note(text: str) -> None:
    """Debug-level and nothing else — see the module docstring."""
    try:
        from .. import ui
        ui.diagnostic("notices", text, ui.DEBUG)
    except Exception:  # noqa: BLE001 — logging must never be the failure
        pass


# ── the cache ────────────────────────────────────────────────────────────

def _local() -> dict[str, Any]:
    try:
        with open(storage_paths.local_json(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def record() -> dict[str, Any]:
    """This module's slot in `local.json`, `{}` if nothing was written."""
    rec = _local().get(LOCAL_KEY)
    return dict(rec) if isinstance(rec, dict) else {}


def write_record(rec: dict[str, Any]) -> None:
    from ..state.disk import write_json_atomic

    with _file_lock:
        path = str(storage_paths.local_json())
        d = _local()
        d[LOCAL_KEY] = rec
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json_atomic(path, d)


def update_record(mutate) -> dict[str, Any]:
    """Read-modify-write this module's slot under one lock, so a fetch
    landing while a person dismisses cannot lose either write. Raises
    `OSError` if the file cannot be written."""
    with _file_lock:
        rec = record()
        mutate(rec)
        write_record(rec)
        return rec


def dismissed_ids() -> list[str]:
    """The ids this install has acknowledged, oldest first."""
    ids = record().get("dismissed")
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


#: A dismissal is a fact about an id, and ids are never reused, so the
#: store only needs to outlive the longest notice (14 days at the operator).
DISMISSED_CAP = 100


def dismiss(notice_id: str) -> list[str]:
    """Mark one id acknowledged, on this install for good. Returns the
    stored list. Raises `OSError` if it could not be written."""
    def _apply(rec: dict[str, Any]) -> None:
        ids = [i for i in (rec.get("dismissed") or []) if isinstance(i, str)
               and i != notice_id]
        rec["dismissed"] = (ids + [notice_id])[-DISMISSED_CAP:]
    return list(update_record(_apply)["dismissed"])


def cached(now: datetime | None = None) -> list[dict[str, Any]]:
    """The last good list, still held to the rules: one that ended while
    the app was off is not shown."""
    return parse.revalidate(record().get("list"), now or _utcnow())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ── the check itself ─────────────────────────────────────────────────────

def run_check(*, fetcher: Fetcher | None = None,
              now: datetime | None = None) -> dict[str, Any]:
    """One pass. Never raises. Returns a trigger `Fire` dict.

    A failed fetch is `skipped` and changes nothing. A good one — including
    an empty list or a 404 — replaces the cache and the slice."""
    now = now or _utcnow()
    try:
        text = _F(fetcher).get(URL, TIMEOUT_S, max_bytes=parse.MAX_FILE_BYTES,
                               missing_ok=True)
        live = [] if text is None else parse.parse_notices(text, now)
    except (CheckFailed, parse.NoticeFileInvalid) as e:
        _note(f"notice check failed: {e}")
        return {"outcome": "skipped", "detail": _short(e)}
    except Exception as e:  # noqa: BLE001 — the docstring's "never raises"
        _note(f"notice check failed: {e!r}")
        return {"outcome": "skipped", "detail": _short(e)}

    checked_at = _now_iso()
    try:
        update_record(lambda rec: rec.update(list=live, checked_at=checked_at))
    except OSError as e:
        # A cache we could not write is not a reason to lose the answer we
        # already have in memory — the slice is still pushed below.
        _note(f"could not write the notice cache: {e}")
    _push(live, checked_at)
    return {"outcome": "started", "detail": f"{len(live)} live"}


def _push(live: list[dict[str, Any]], checked_at: str) -> None:
    """Hand the answer to the slice. Never raises."""
    try:
        from . import pen
        pen.note_result(live, checked_at)
    except Exception as e:  # noqa: BLE001
        _note(f"could not update the notices slice: {e!r}")


# ── cadence ──────────────────────────────────────────────────────────────

def jitter_s(rng: Any = random) -> float:
    return rng.uniform(0, JITTER_MAX_S)


def _background() -> None:
    try:
        run_check()
    except Exception as e:  # noqa: BLE001
        _note(f"notice check failed: {e!r}")


def _after(delay_s: float) -> None:
    t = _Timer(delay_s, _background)
    t.daemon = True
    t.start()


def run_scheduled() -> dict[str, Any]:
    """The trigger's callback. Returns at once; the fetch runs on a timer
    thread after the jitter, so the engine's thread is never held."""
    _after(jitter_s())
    return {"outcome": "started", "detail": "scheduled"}


def launch_check() -> None:
    """The at-launch fetch. See the module docstring on why this is not the
    engine's startup pass."""
    _after(LAUNCH_DELAY_S + jitter_s())


# ── registration ─────────────────────────────────────────────────────────

def register() -> None:
    """Wire the half-hourly check into the one clock every trigger shares,
    and start the launch fetch.

    Called from `vori/session.py` beside the update check, before
    `start_triggers`. `locked=True`: vori telling you something is not a
    row for you to delete. **Not on the boot path** — nothing here waits on
    the network, the launch fetch is a timer thread. Never raises."""
    from .. import triggers as engine

    try:
        engine.register_system_trigger(
            SLUG, schedule=float(INTERVAL_S), callback=run_scheduled,
            owner=OWNER, locked=True, verb="ext notices check")
    except Exception as e:  # noqa: BLE001
        _note(f"could not register the notice check: {e!r}")
    try:
        launch_check()
    except Exception as e:  # noqa: BLE001
        _note(f"could not schedule the launch notice check: {e!r}")
