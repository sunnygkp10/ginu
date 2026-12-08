"""Checking whether an installed item's source has moved (Extensions
design, implementation task 51 `updatecheck`; the extension decisions §11-19
"Update-check interval").

Every item that came from somewhere addressable carries `source.url`
(`envelope.py`, `source.kind in {repo, file}`) and, once it has been
installed, `source.revision` — the revision that was actually installed
(task 29's `install.py` territory; this module never writes it). Checking
for an update is answering one question per item: **has the remote moved
past that revision?** — never "what changed", never "fetch the new
content". That is deliberately as far as this module goes:

- a `repo` source is asked with `git ls-remote <url> HEAD` — no clone
- a `file` source is asked with one HTTP `HEAD` — no body

Both are metadata-only. **The body is never fetched here, update or not**
— turning a moved revision into new bytes on disk is task 52
(`updateapply`)'s job, which also owns the `modified: true` "always ask"
rule and the diff. This module only ever writes one boolean.

## The boundary that matters: local, never the vault

`update_available` is a fact about this laptop's last look at the
network, not about the item — the same reasoning
`vori/extensions/integration_probe.py` gives for a probe verdict. It is
cached in `~/.vori/local.json` under `UPDATE_CHECK` (task 51's own key,
sibling to that module's `INTEGRATION_STATUS`, not sharing its file for
the same reason theirs doesn't share `work.py`'s: each store is small
enough that sharing the pattern is right and sharing the file is not).
Nothing this module does ever calls a `VaultWriter`.

## The clock
The check runs as `trigger:update-check`, fired by `vori/triggers.py`'s
engine on an ordinary `schedule` source — `register_system_trigger` (this
module's one caller of that hook) wires `run_check` in directly, bypassing
the condition/action pipeline built for a user's own triggers, because
there is nothing here for them to have authored. The interval comes from
`settings.extensions.check_interval_s` in the vault's
`settings/settings.yaml`, read once at registration time; absent or
invalid, it is **daily**. `catch_up: true` on the trigger source is
decision 15's "plus catch-up on startup" — the engine's own `startup_pass`
already implements the missed-window logic; this module does not
reimplement it. There is no launch agent: the check only runs while a
session is holding the engine's thread open, which is also why the
settings page (task 54) is asked to say so plainly.
**`system: false`, on purpose (task 3.1).** vori seeds
this trigger unasked, the same way it seeds nine vault directories on
first boot — but unlike the six system agents, it is not one of vori's
own undeletable items: it is visible in the Triggers list, can be
disabled or deleted like anything else, and `source.kind: "vori"` (not
`system: true`) is what still marks it as vori-authored. `register()`
below seeds the definition **once, ever**, gated on a durable marker in
`settings.yaml` rather than on whether the file still exists — deleting
it is an answer, and a later restart must not read the empty space where
it was as "never seeded" and put it back.

## Failure

A source that cannot be reached is not evidence of anything about the
item — the same "an unreadable answer resolves to the not-a-failure
verdict" rule `integration_probe.py` states, so a single flaky source
keeps its last-known `update_available` rather than being cleared. But if
**every** source attempted in one pass failed, `run_check` raises, and
the engine's existing TR-12 machinery (`vori/triggers.py:_error`) is what
actually satisfies "failure backs off, doubling to a one-hour cap, marking
the row red once" — this module does not build a second copy of that.
"""
from __future__ import annotations

import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from ..storage import paths as storage_paths
from .. import winproc
from . import index as ext_index

#: `envelope._URL_SOURCE_KINDS`, restated rather than imported: that name
#: is private to `envelope.py`, and this module's whole job is bound to
#: exactly these two, HEAD-or-ls-remote kinds — a third url-bearing source
#: kind arriving later should not silently start being checked here too.
URL_SOURCE_KINDS: tuple[str, ...] = ("repo", "file")

#: Decision 15: "daily". Used whenever `settings.extensions.check_interval_s`
#: is absent or not a sane whole number of seconds.
DEFAULT_INTERVAL_S = 86400

#: How long one HEAD or one ls-remote gets. There is exactly one network
#: call per item (module docstring), so this is the whole budget for it.
TIMEOUT_S = 10

#: Where in `local.json` the verdicts live.
LOCAL_KEY = "update_check"

#: The system trigger's slug and the subsystem name that owns it —
#: `vori/triggers.py:register_system_trigger`'s `owner`, so a second
#: registration under a different name is refused rather than silently
#: taking the slug over.
SLUG = "update-check"
OWNER = "update_check"

#: How much of a failure's own words are kept — enough to recognise it,
#: short enough for one line on a settings row.
_REASON_CAP = 160


def _short(text: object, cap: int = _REASON_CAP) -> str:
    s = " ".join(str(text).split())
    return s[:cap]


class CheckFailed(RuntimeError):
    """One item's source could not be asked. Caught in `check_item`; never
    meant to escape it except as the input to `run_check`'s all-failed
    check."""


# ── the one way out to the network ───────────────────────────────────────
#
# Everything that spawns `git` or opens a socket goes through a Runner, so
# tests drive every outcome (moved, unmoved, unreachable) without a real
# network call.

@dataclass
class Runner:
    def ls_remote(self, url: str, timeout_s: int) -> str:
        """A `repo` source's revision: `git ls-remote <url> HEAD`, no
        clone. Raises `CheckFailed` for anything that is not a clean
        answer — there is no partial credit for "it ran but said
        nothing"."""
        try:
            p = subprocess.run(
                ["git", "ls-remote", url, "HEAD"],
                capture_output=True, text=True, timeout=timeout_s,
                creationflags=winproc.creationflags())
        except subprocess.TimeoutExpired:
            raise CheckFailed(f"timed out after {timeout_s}s") from None
        except OSError as e:
            raise CheckFailed(f"could not run git: {_short(e)}") from e
        if p.returncode != 0:
            raise CheckFailed(_short(p.stderr) or f"git exited {p.returncode}")
        first = (p.stdout or "").strip().splitlines()[:1]
        sha = first[0].split("\t")[0].strip() if first else ""
        if not sha:
            raise CheckFailed("no HEAD ref returned")
        return sha

    def head(self, url: str, timeout_s: int) -> str:
        """A `file` source's revision: one HTTP HEAD, no body. `ETag` wins
        over `Last-Modified` when a server sends both — it is the tighter
        identifier. Neither present is `CheckFailed`, not a silent "no
        change": a server we cannot fingerprint is one this module cannot
        honestly say anything about."""
        req = urllib.request.Request(url, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                headers = r.headers
        except urllib.error.HTTPError as e:
            raise CheckFailed(f"the server answered HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise CheckFailed(f"could not reach it: {_short(e.reason)}") from e
        except TimeoutError:
            raise CheckFailed(f"no answer within {timeout_s}s") from None
        rev = str(headers.get("ETag") or headers.get("Last-Modified") or "")
        if not rev:
            raise CheckFailed("no ETag or Last-Modified to compare")
        return rev


_runner = Runner()


def _R(runner: Runner | None) -> Runner:
    return runner or _runner


# ── the verdict store: machine-local, never the vault ────────────────────

def _local_path():
    return storage_paths.local_json()


def _local() -> dict[str, Any]:
    import json

    try:
        with open(_local_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_local(d: dict[str, Any]) -> None:
    import os

    from ..state.disk import write_json_atomic

    os.makedirs(os.path.dirname(_local_path()), exist_ok=True)
    write_json_atomic(str(_local_path()), d)


def _records() -> dict[str, Any]:
    recs = _local().get(LOCAL_KEY)
    return dict(recs) if isinstance(recs, dict) else {}


def _write_record(key: str, rec: dict[str, Any]) -> None:
    d = _local()
    recs = dict(d.get(LOCAL_KEY) or {})
    recs[key] = rec
    d[LOCAL_KEY] = recs
    _save_local(d)


def forget(kind: str, slug: str) -> None:
    """Drop one item's verdict — it was deleted, and a status for a
    definition that no longer exists is a fact about nothing."""
    key = f"{kind}:{slug}"
    d = _local()
    recs = dict(d.get(LOCAL_KEY) or {})
    if recs.pop(key, None) is not None:
        d[LOCAL_KEY] = recs
        _save_local(d)


def status_of(kind: str, slug: str) -> dict[str, Any]:
    """One item's last verdict, `pending` when nothing has ever been
    checked — the same three-state discipline `integration_probe.status_of`
    uses."""
    rec = _records().get(f"{kind}:{slug}")
    if not isinstance(rec, dict):
        return {"kind": kind, "slug": slug, "status": "pending",
                "update_available": False, "remote_revision": "",
                "checked_at": 0.0, "error": ""}
    return {"kind": kind, "slug": slug,
            "status": str(rec.get("status") or "pending"),
            "update_available": bool(rec.get("update_available")),
            "remote_revision": str(rec.get("remote_revision") or ""),
            "checked_at": float(rec.get("checked_at") or 0.0),
            "error": str(rec.get("error") or "")}


def all_statuses() -> dict[str, dict[str, Any]]:
    """Every checked item's verdict, keyed `<kind>:<slug>` — a screen joins
    it onto the definition rows it already has, same shape
    `integration_probe.all_statuses` returns for integrations."""
    return {key: status_of(*key.split(":", 1)) for key in _records()}


def is_update_available(kind: str, slug: str) -> bool:
    return bool(status_of(kind, slug).get("update_available"))


# ── the interval: settings, else daily ───────────────────────────────────

def _settings_path():
    return storage_paths.vault() / "settings" / "settings.yaml"


def _extensions_settings() -> dict[str, Any]:
    """`settings.extensions` with the declared defaults filling its holes
    (`vori/storage/defaults.py`) — an absent file, unreadable YAML or a
    document that isn't a mapping all read as the declared block.
    Read fresh, never cached: `check_interval_s` and `_seeded` are each
    only called at registration time, never on a hot path."""
    from ..storage import defaults
    try:
        text = _settings_path().read_text(encoding="utf-8")
    except OSError:
        text = ""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        data = {}
    ext = defaults.merged(data).get("extensions")
    return dict(ext) if isinstance(ext, dict) else {}


def check_interval_s() -> int:
    """`settings.extensions.check_interval_s`, or `DEFAULT_INTERVAL_S`
    when it is absent or not a positive whole number of seconds."""
    value = _extensions_settings().get("check_interval_s")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return DEFAULT_INTERVAL_S
    return value


# ── the seed-once marker (task 3.1) ──────────────────────────────────────
#
# `settings.extensions.update_check_seeded` — not the trigger file's own
# presence. The trigger this module seeds is deliberately deletable
# (`register()` below, `locked=False`), so "does the file exist" would
# silently resurrect exactly what a deletion is supposed to mean. This
# flag is written once, the first time `register()` ever seeds the
# definition, and never again — a deletion afterwards is an answer.

SEEDED_KEY = "update_check_seeded"


def _seeded() -> bool:
    return bool(_extensions_settings().get(SEEDED_KEY))


def _mark_seeded() -> None:
    """Write the marker directly — the same bootstrap-exception style
    `ensure_system_trigger` uses one call up in `register()` below: no
    `VaultWriter` is guaranteed to exist yet, and none is needed for a
    fact this durable. Reads fresh rather than reusing a cached dict, so
    a concurrent settings write through the writer is merged onto, not
    clobbered."""
    path = _settings_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    ext = dict(data.get("extensions") or {})
    ext[SEEDED_KEY] = True
    data["extensions"] = ext
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")


# ── checking one item ─────────────────────────────────────────────────────

def check_item(row: Mapping[str, Any], *, runner: Runner | None = None) -> dict[str, Any]:
    """Check one item row (the shape `ext_index.list()` returns) and store
    the verdict. A row with no `source.url`, or a `source.kind` this
    module does not know how to ask, is not checked — returns the current
    (unwritten) status rather than inventing a `pending` write for
    something that will never move past it."""
    kind = str(row.get("kind") or "")
    slug = str(row.get("slug") or "")
    src = row.get("source")
    if not isinstance(src, dict) or not src.get("url"):
        return {**status_of(kind, slug), "checked": False}
    source_kind = src.get("kind")
    if source_kind not in URL_SOURCE_KINDS:
        return {**status_of(kind, slug), "checked": False}

    url = str(src["url"])
    r = _R(runner)
    installed_revision = str(src.get("revision") or "")
    now = time.time()
    try:
        remote_revision = (r.ls_remote(url, TIMEOUT_S) if source_kind == "repo"
                          else r.head(url, TIMEOUT_S))
    except CheckFailed as e:
        prev = _records().get(f"{kind}:{slug}") or {}
        rec = {
            "status": "unreachable",
            # A blip does not clear what the last good look found (the
            # not-a-failure rule) — it also does not invent a "moved"
            # verdict from nothing.
            "update_available": bool(prev.get("update_available")),
            "remote_revision": str(prev.get("remote_revision") or ""),
            "checked_at": now,
            "error": _short(e),
        }
    else:
        rec = {
            "status": "ok",
            # No `revision` recorded means nothing to compare against —
            # the same "None is not False" reasoning `envelope.is_modified`
            # uses, applied to a boolean the local cache still has to hold:
            # never flagged, never claimed reachable-but-unknown.
            "update_available": bool(installed_revision)
                                and remote_revision != installed_revision,
            "remote_revision": remote_revision,
            "checked_at": now,
            "error": "",
        }
    _write_record(f"{kind}:{slug}", rec)
    return {"kind": kind, "slug": slug, "checked": True, **rec}


def check_all(*, runner: Runner | None = None) -> list[dict[str, Any]]:
    """Every registered item with a checkable `source.url`, one after
    another. Items with nothing to check are left out of the result
    entirely — they are not attempts that could fail."""
    out: list[dict[str, Any]] = []
    for row in ext_index.list():
        src = row.get("source")
        if not isinstance(src, dict) or not src.get("url"):
            continue
        if src.get("kind") not in URL_SOURCE_KINDS:
            continue
        out.append(check_item(row, runner=runner))
    return out


# ── the system trigger's callback ────────────────────────────────────────

def run_check(*, runner: Runner | None = None) -> dict[str, Any]:
    """`register_system_trigger`'s callback. Runs every checkable item and
    raises only when **none** of them could be reached — a mix of good and
    bad answers is not a failure of the check itself, so it must not back
    off checking the items that are working. Raising here is what feeds
    `vori/triggers.py:_error`'s existing TR-12 doubling/cap/red-mark; this
    function does not implement any of that itself."""
    results = check_all(runner=runner)
    attempted = [r for r in results if r.get("checked")]
    if attempted and all(r["status"] != "ok" for r in attempted):
        raise CheckFailed(
            f"could not reach any of {len(attempted)} source"
            f"{'' if len(attempted) == 1 else 's'}")
    changed = sum(1 for r in attempted if r.get("update_available"))
    detail = (f"{changed} update{'' if changed == 1 else 's'} available"
             if changed else "no updates")
    return {"outcome": "started", "detail": detail}


# ── registration ─────────────────────────────────────────────────────────

def register() -> None:
    """Wire the system trigger in. Not called at import — a module reaching
    in here for `status_of`/`check_item` must not thereby start a
    schedule.

    Called every boot (task 3.1 — `vori/extensions/boot.py` is the only
    real caller) because the callback half is process memory and dead
    without it: `run_check` has to be handed to the engine again on every
    restart. The on-disk definition is different — seeded **once, ever**,
    gated on `_seeded()` rather than on the file's own presence, and
    `locked=False` so `delete_trigger` never refuses it. The trigger is
    meant to be visible, disableable and deletable, and a user who
    deletes it has answered; a plain restart must not ask again by
    noticing the file is gone.
    """
    from .. import triggers as engine

    first = not _seeded()
    written = engine.register_system_trigger(
        SLUG, schedule=check_interval_s(), callback=run_check, owner=OWNER,
        locked=False, seed=first)
    if first:
        if written:
            _commit_seed(written)
        _mark_seeded()


def _commit_seed(rel_path: str) -> None:
    """Commit the freshly seeded definition right away — the bootstrap
    exception `ensure_system_trigger`'s own write predates any
    `VaultWriter`, so left alone the file sits untracked in git, same as
    `storage/bootstrap.py`'s system-agents backfill before its own
    explicit `git.add`/`git.commit`. Undeletable system triggers can get
    away without this (nothing ever tries to remove them, so the file
    eventually rides along on the next unrelated commit); this one is
    deletable from the moment it exists, and `delete_trigger`'s ordinary
    `git add -A` on a removal has nothing to stage for a path git has
    never heard of — a raw `GitError` where a person expects an ordinary
    delete."""
    from ..storage import git
    from ..storage.vault import commit_message

    root = storage_paths.vault()
    git.add(root, [rel_path])
    git.commit(root, commit_message(
        "vori: seed the update-check trigger", actor="vori",
        reason="seed-update-check"))
