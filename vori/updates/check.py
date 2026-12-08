"""Asking whether a newer vori exists (updates-and-distribution §2.3-2.5).

One static object read over HTTPS. Not an endpoint, not a query, not a
census:

    GET {VORI_RELEASES_BASE_URL}/releases/manifest.json

No query string. No cookie. No body. One fixed header,
``User-Agent: vori-update-check``, set explicitly because `urllib`'s
default would leak the interpreter version for no benefit — and
deliberately carrying no vori version, because counting installs by
version belongs to the device-id endpoint a person consented to, and a
version in this UA would quietly build a second census in the CDN's
access logs instead.

**The app never tells the server its version, OS or architecture.** The
whole manifest comes back and the comparison happens here. What actually
reaches the CDN is the request path, the client's IP, the TLS SNI name
of the configured API host and that fixed User-Agent — and this list is the one the
website's privacy notice cites (FR-4), so it is a contract, not an
implementation detail. Anything added to the request breaks it.

## Failure is a non-event

Any exception — DNS, TLS, timeout, non-200, malformed JSON, a `schema`
number this build does not understand — is caught, noted at debug level
and returned from. Five seconds, one attempt, no retry: a retry ladder on
a daily check buys nothing and is one more thing to get wrong. The cached
answer in `~/.vori/local.json` is left exactly as it was, so a flaky
network never erases an update a good check already found, and blocking
the API host at the resolver makes no observable difference to boot or use.

The service-notice check (`vori/notices/check.py`) sends the same request
shape through the same `Fetcher` — same fixed User-Agent, no query, no
cookie — for a different path. Its cadence is in the privacy notice too.

The one thing a failure can do is set `check_error` on the slice, and
**only** when a person pressed the button (`force=True`, §2.5). FR-5 read
literally would silence that too, which makes the on-demand check look
broken; the deviation is stated at design §14.1 rather than smuggled.

## The cache is machine-local, never the vault

`~/.vori/local.json` under `app_update`, sibling to `update_check` and
`integration_status` — a dismissal is a fact about this laptop's user
having waved this version away, not a fact about vori.
"""

from __future__ import annotations

import json
import platform as _platform
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from ..capability import windows_machine
from ..config import CFG
from ..storage import paths as storage_paths

#: The one object. Static, CDN-cached, read by three consumers (the app,
#: the website's release page, the website's download buttons) so they
#: cannot disagree. Built from CFG.RELEASES_BASE_URL, not CFG.API_BASE_URL —
#: the installer's home is fixed at the apex forever, while the API's host
#: is free to move; a manifest URL that follows the wrong one is an update
#: check that quietly 404s the moment the two hosts differ.
MANIFEST_URL = f"{CFG.RELEASES_BASE_URL}/releases/manifest.json"

#: Fixed, versionless, and part of the privacy notice's cited list.
USER_AGENT = "vori-update-check"

#: Five seconds total, one attempt (NFR Performance).
TIMEOUT_S = 5

#: The manifest `schema` number this build understands. A manifest
#: carrying anything else is treated as a failed fetch rather than
#: guessed at — forward compatibility is the reason the field exists.
SCHEMA = 1

#: Where in `local.json` this module's cache lives. Lowercase to match
#: `update_check.LOCAL_KEY` and `integration_probe.LOCAL_KEY`; the design
#: writes it `APP_UPDATE` in prose only.
LOCAL_KEY = "app_update"

#: The system trigger's slug and owner (§2.4).
SLUG = "app-update-check"
OWNER = "updates"

#: How much of a failure's own words survive into one settings-row line.
_REASON_CAP = 160

#: Nothing larger than this is a manifest. Fifty releases with inline
#: notes is ~75 KB (§3.3); a megabyte is something else entirely, and
#: reading it into memory before finding that out is the mistake.
MAX_BYTES = 1_048_576


def _short(text: object, cap: int = _REASON_CAP) -> str:
    return " ".join(str(text).split())[:cap]


class CheckFailed(RuntimeError):
    """The manifest could not be read, or could not be believed. Never
    escapes `run_check` — see the module docstring."""


# ── the one way out to the network ───────────────────────────────────────
#
# Everything that opens a socket goes through a Fetcher, so tests drive
# every outcome (fresh, unchanged, non-200, malformed, timeout) without a
# real network call — the seam `update_check.Runner` already establishes.

@dataclass
class Fetcher:
    def get(self, url: str, timeout_s: int, max_bytes: int = MAX_BYTES,
            missing_ok: bool = False) -> str | None:
        """The whole request, and there is deliberately nothing to it.

        `urllib.request.Request` with one header and no data is a plain
        GET. No opener with a cookie jar is installed, so no cookie is
        sent. Anything that is not a clean 200 with a readable body is
        `CheckFailed`; there is no partial credit.

        `max_bytes` is the one widening, for the service-notice check
        (`vori/notices/check.py`), which shares this request path so the
        URL shape, the fixed User-Agent, the no-cookie rule and the error
        mapping stay one thing. `missing_ok` is the other: a caller for
        which "the file is not there" is an answer rather than a failure
        gets `None` for a 404 and still `CheckFailed` for a 403 or a 5xx.
        The update check passes neither and behaves exactly as before."""
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                if getattr(r, "status", 200) != 200:
                    raise CheckFailed(f"the server answered HTTP {r.status}")
                raw = r.read(max_bytes + 1)
        except urllib.error.HTTPError as e:
            if missing_ok and e.code == 404:
                return None
            raise CheckFailed(f"the server answered HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise CheckFailed(f"could not reach it: {_short(e.reason)}") from e
        except TimeoutError:
            raise CheckFailed(f"no answer within {timeout_s}s") from None
        except OSError as e:
            raise CheckFailed(f"could not reach it: {_short(e)}") from e
        if len(raw) > max_bytes:
            raise CheckFailed(f"the answer is larger than {max_bytes} bytes")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise CheckFailed("the answer is not UTF-8") from e


_fetcher = Fetcher()


def _F(fetcher: Fetcher | None) -> Fetcher:
    return fetcher or _fetcher


# ── SemVer, only as far as precedence ────────────────────────────────────
#
# Hand-written rather than `packaging.version`, which is PEP 440 and
# disagrees with SemVer precisely where releases get interesting:
# `0.2.0-rc.1` is not a PEP 440 version at all. Eighteen lines against an
# undeclared transitive dependency that would quietly mis-order a release
# candidate is the right trade.

def _semver(v: str) -> tuple | None:
    """`(major, minor, patch, prerelease_key)` or None if `v` is not a
    SemVer version. Build metadata (`+…`) is ignored, as the spec says."""
    core, _, _build = v.partition("+")
    core, _, pre = core.partition("-")
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    nums = tuple(int(p) for p in parts)
    if not pre:
        # No prerelease outranks any prerelease: (1,) sorts above (0, …).
        return (*nums, (1,))
    ids: list[tuple] = []
    for ident in pre.split("."):
        if ident.isdigit():
            ids.append((0, int(ident), ""))   # numeric < alphanumeric
        else:
            ids.append((1, 0, ident))
    return (*nums, (0, tuple(ids)))


def is_newer(latest: str, current: str) -> bool:
    """Strictly newer, by SemVer precedence. A version either side that
    cannot be parsed answers False — an unreadable version is not evidence
    that an update exists, and offering one on a guess is worse than
    missing it."""
    a, b = _semver(latest), _semver(current)
    if a is None or b is None:
        return False
    return a > b


# ── this machine, computed locally and never transmitted ─────────────────

_ARCH = {"arm64": "aarch64", "aarch64": "aarch64",
         "x86_64": "x86_64", "amd64": "x86_64"}
_OS = {"darwin": "darwin", "win32": "windows", "linux": "linux"}


def platform_key() -> str:
    """The manifest's `platforms` key for this machine — `darwin-aarch64`
    and friends. Computed here, sent nowhere: the whole manifest is
    fetched and the matching happens locally, which is what lets the
    request carry no OS or architecture at all (§2.3).

    On Windows, `platform.machine()` answers for the *host*, not this
    process — Prism runs our x64 build on an ARM64 host and `machine()`
    still says ARM64, which would make an up-to-date x64 machine believe
    no artefact exists for it. `capability.windows_machine()` reports the
    interpreter's own build target instead, which is what this process can
    actually load. Elsewhere `platform.machine()` already answers for the
    process (Rosetta patches `uname()` on macOS; there is no equivalent
    emulation path on Linux here), so it stays as-is off Windows.
    """
    os_name = _OS.get(sys.platform, sys.platform)
    if sys.platform == "win32":
        machine = windows_machine().lower()
    else:
        machine = _platform.machine().lower()
    arch = _ARCH.get(machine, machine)
    return f"{os_name}-{arch}"


# ── the cache: machine-local, never the vault ────────────────────────────

def _local() -> dict[str, Any]:
    try:
        with open(storage_paths.local_json(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def record() -> dict[str, Any]:
    """This module's slot in `local.json`, `{}` when nothing was ever
    written. Read-only; nothing here ever clears it on a failure."""
    rec = _local().get(LOCAL_KEY)
    return dict(rec) if isinstance(rec, dict) else {}


def _write_record(rec: dict[str, Any]) -> None:
    import os

    from ..state.disk import write_json_atomic

    path = str(storage_paths.local_json())
    d = _local()
    d[LOCAL_KEY] = rec
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomic(path, d)


def dismissed_version() -> str:
    return str(record().get("dismissed_version") or "")


def dismiss(version: str) -> None:
    """Wave a version away (FR-11, §4.4). An exact string: 0.2.1 is a
    different string from 0.2.0 and re-raises on its own, which is why
    there is no "dismiss forever" and no "remind me later" — both are ways
    for a security fix to go unseen."""
    rec = record()
    rec["dismissed_version"] = version
    _write_record(rec)


# ── reading the manifest ─────────────────────────────────────────────────

def parse_manifest(text: str) -> dict[str, Any]:
    """The manifest as a dict, or `CheckFailed`. Every refusal here is a
    refusal to guess: an unknown `schema`, a missing `latest`, a
    `releases` that is not a list."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise CheckFailed(f"the manifest is not valid JSON: {_short(e)}") from e
    if not isinstance(data, dict):
        raise CheckFailed("the manifest is not a JSON object")
    schema = data.get("schema")
    if schema != SCHEMA:
        raise CheckFailed(
            f"the manifest says schema {schema!r}; this build understands "
            f"{SCHEMA}")
    if not isinstance(data.get("latest"), str) or not data["latest"]:
        raise CheckFailed("the manifest names no latest version")
    if not isinstance(data.get("releases"), list):
        raise CheckFailed("the manifest carries no releases list")
    return data


def release_for(manifest: dict[str, Any], version: str) -> dict[str, Any]:
    """The `releases[]` entry for `version`, or `{}`. A `latest` with no
    entry is not fatal — the version comparison still holds — it just
    means there are no notes and no artefact to describe."""
    for entry in manifest.get("releases") or []:
        if isinstance(entry, dict) and entry.get("version") == version:
            return entry
    return {}


def _artefact(entry: dict[str, Any], key: str) -> dict[str, Any]:
    platforms = entry.get("platforms")
    if not isinstance(platforms, dict):
        return {}
    got = platforms.get(key)
    return got if isinstance(got, dict) else {}


def evaluate(manifest: dict[str, Any], current: str,
             key: str | None = None) -> dict[str, Any]:
    """Everything the slice needs, decided locally from the manifest.

    `available` is SemVer-newer **and** an artefact exists for this
    platform. An update that cannot be installed here is not an update
    that is available here — 0.2.0 being Mac-only is exactly the case the
    manifest's `unavailable` map exists to describe, and telling a Linux
    user a newer version is available would be an offer nothing can
    honour. The version is still reported in `latest` either way, so a
    release page and an About line stay truthful."""
    key = key or platform_key()
    latest = str(manifest.get("latest") or "")
    entry = release_for(manifest, latest)
    art = _artefact(entry, key)
    update = art.get("update")
    size = update.get("size") if isinstance(update, dict) else 0
    return {
        "latest": latest,
        "available": is_newer(latest, current) and bool(art),
        "notes": str(entry.get("notes") or ""),
        "pub_date": str(entry.get("pub_date") or ""),
        "size": int(size or 0),
        "min_os": str(art.get("min_os") or ""),
    }


# ── the check itself ─────────────────────────────────────────────────────

def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _note(text: str) -> None:
    """Debug-level, and nothing else. No `ui.event`, no `Mouth.say`, no
    toast — a background check is flagged, never told."""
    try:
        from .. import ui
        ui.diagnostic("update", text, ui.DEBUG)
    except Exception:  # noqa: BLE001 — logging must never be the failure
        pass


def run_check(*, force: bool = False,
              fetcher: Fetcher | None = None) -> dict[str, Any]:
    """One pass. Never raises.

    `force=False` is the daily trigger's call and is silent whatever
    happens. `force=True` is a person pressing **Check now**, and a
    failure then sets `check_error` on the slice so the button is not a
    thing that does nothing (§2.5).

    Returns a trigger `Fire` dict. A failed fetch settles as `skipped`,
    not `error`: `error` is what drives the engine's TR-12 back-off and
    marks the trigger row red, and "the network was down" is expressly
    not an event here.
    """
    from . import pen

    if force:
        pen.clear_check_error()

    current = _current_version()
    try:
        manifest = parse_manifest(_F(fetcher).get(MANIFEST_URL, TIMEOUT_S))
    except CheckFailed as e:
        _note(f"check failed: {e}")
        if force:
            pen.note_check_error(_short(e))
        return {"outcome": "skipped", "detail": _short(e)}
    except Exception as e:  # noqa: BLE001 — the docstring's "never raises"
        _note(f"check failed: {e!r}")
        if force:
            pen.note_check_error(_short(e))
        return {"outcome": "skipped", "detail": _short(e)}

    result = evaluate(manifest, current)
    checked_at = _now_iso()

    rec = record()
    rec.update(last_check_at=checked_at, last_seen_version=result["latest"])
    try:
        _write_record(rec)
    except OSError as e:
        # A cache we could not write is not a reason to lose the answer we
        # already have in memory — the slice is still pushed below.
        _note(f"could not write the update cache: {e}")

    pen.note_result(checked_at=checked_at,
                    dismissed=str(rec.get("dismissed_version") or ""),
                    **result)
    detail = (f"{result['latest']} available" if result["available"]
              else f"up to date at {current}")
    return {"outcome": "started", "detail": detail}


def _current_version() -> str:
    from .. import __version__
    return __version__


# ── registration ─────────────────────────────────────────────────────────

def register() -> None:
    """Wire the daily check into the one clock every trigger shares (§2.4).

    Called from `vori/session.py` rather than `vori/extensions/boot.py`,
    because this is not an extensions area — it is vori checking on vori.

    `schedule=86400.0` and `catch_up: true` on the seeded schedule source:
    "at launch" comes from the engine's own `startup_pass` rather than
    this module reimplementing missed-window logic.

    `locked=True`, unlike `update_check`'s `locked=False`. A third party's
    content moving is a user's business and they may delete that row;
    vori telling you vori moved is not a user's item to delete.

    **Not on the boot path.** The engine holds its own thread, and nothing
    on the paint path waits on this — the ceiling in the NFR is 0 ms and
    the way it is met is that no paint-path code calls this at all.

    Never raises: a session that cannot seed an update check is still a
    session, and the callback half is re-registered on every restart
    anyway (it is process memory).
    """
    from .. import triggers as engine

    try:
        engine.register_system_trigger(
            SLUG, schedule=86400.0, callback=run_check, owner=OWNER,
            locked=True, verb="ext updates check")
    except Exception as e:  # noqa: BLE001
        _note(f"could not register the update check: {e!r}")
