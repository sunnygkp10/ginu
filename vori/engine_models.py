"""Every model an engine offers, sorted into vori's tiers — the catalog.

The Settings engine table shows one dropdown per tier, and the options in
it come from here. So will the per-agent model overrides that follow, which
is why this is a module of its own and not a helper inside the settings
pen: `catalog(platform)` is the one question every surface asks.

## Where a list comes from, best first
1. **The CLI's own listing.** Codex answers `model/list` on its app server
   (ids, display names, descriptions, `hidden`, `isDefault`, checked
   against codex-cli 0.161.0). Gemini's `agy models` prints
   one `id<TAB>label` line per model (agy 1.2.7, same day). Both are the
   CLI reading its own account's catalog, so a list from either is
   **authoritative**: a model that is not on it is not available.
2. **The registry.** Claude's CLI has no machine-readable model list
   (engine_automap's docstring records the search), and DeepSeek is not a
   CLI at all. For those the catalog is what the adapter declares — its
   tiers, roles and aliases. Not authoritative: a model absent from it may
   still work, so nothing is ever called *missing* on the strength of it.
3. **Asking a model** is deliberately not a source here. A model asked to
   list models invents names. The one place vori still asks one — the
   auto-mapper's classifier, for an engine with no listing — validates
   every name it gets back against this catalog and the CLI's own `--help`
   before it may be written (`engine_automap._validated`).

A listing that fails leaves the previous catalog standing, says why in
`error`, and never crashes the page: the registry is always there under it.

## Sorting into tiers

A listing names models; it does not say how expensive they are. The tier
comes from the adapter's `families` — a short, reviewable table of name
patterns in `models.py` (Codex: luna light, terra/sol standard, astra
deep) — and, failing that, from where the adapter itself declares the
model. A model neither places is still offered, under `other`: hiding a
model the CLI says exists would be vori second-guessing the account.

## What is kept, and where

The last good listing per platform is cached in memory and in
`<VORI_HOME>/engine_models.json` — a fact about this laptop's CLI, not a
decision anyone made, so it stays out of the vault (the line
`models.py` draws for the engine key and `engine_automap` for its last
attempt). The cache is what lets a pinned model that has vanished be
noticed at boot without running a CLI at boot, which nothing may do.

The same file remembers which vanished pins the person has already been
told about, so "a model you pinned is gone" is said once per
disappearance, not once per restart.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from . import models

#: The tier label for a model the adapter's families can't place.
OTHER = "other"

_LIST_TIMEOUT_S = 30

CLI = "cli"
REGISTRY = "registry"


@dataclass(frozen=True)
class ModelInfo:
    """One model an engine offers. `id` is what is stored and sent to the
    CLI — never `label`, which is the CLI's display name and may change
    under the same id (decision 0035: bindings store ids)."""

    id: str
    label: str = ""
    tier: str = OTHER
    description: str = ""
    #: the CLI's own default for a new conversation, where it says
    default: bool = False


@dataclass
class Catalog:
    platform: str
    models: list[ModelInfo] = field(default_factory=list)
    #: `cli` — the CLI listed its own models; `registry` — the adapter's
    #: declaration stands in because the CLI offers no list (or none yet)
    source: str = REGISTRY
    #: only a CLI listing may declare a model missing
    authoritative: bool = False
    #: when the CLI was last asked successfully; None for the registry
    at: float | None = None
    #: why the last attempt to list failed, if it did — the list above is
    #: then the previous good one (or the registry), never empty
    error: str | None = None

    def ids(self) -> list[str]:
        return [m.id for m in self.models]

    def has(self, model_id: str) -> bool:
        return any(m.id == model_id for m in self.models)

    def tier_of(self, model_id: str) -> str | None:
        for m in self.models:
            if m.id == model_id:
                return m.tier
        return None

    def view(self) -> dict[str, Any]:
        return {"platform": self.platform, "source": self.source,
                "authoritative": self.authoritative, "at": self.at,
                "error": self.error,
                "models": [asdict(m) for m in self.models]}


# -- tiering ------------------------------------------------------------------

def classify(adapter: models.Adapter, model_id: str) -> str:
    """The tier `model_id` belongs in for this engine: the adapter's name
    families first, then wherever the adapter itself declares the model
    (cheapest tier wins), else `other`."""
    for pattern, tier in adapter.families:
        if re.search(pattern, model_id):
            return tier
    for tier in models.TIERS:
        if adapter.tiers.get(tier) == model_id:
            return tier
    return OTHER


_TIER_ORDER = {t: i for i, t in enumerate((*models.TIERS, OTHER))}


def _sorted(models_: list[ModelInfo]) -> list[ModelInfo]:
    """Cheapest tier first; within a tier the CLI's own order, which is
    newest first for both listings seen so far."""
    return sorted(models_, key=lambda m: _TIER_ORDER.get(m.tier, len(_TIER_ORDER)))


def registry_catalog(platform: str) -> Catalog:
    """What the adapter declares, as a catalog. Always available, never
    authoritative."""
    adapter = models.REGISTRY[platform]
    seen: dict[str, ModelInfo] = {}
    declared = [*adapter.tiers.values(), *adapter.roles.values(), *sorted(adapter.aliases)]
    for model_id in declared:
        if model_id and model_id not in seen:
            seen[model_id] = ModelInfo(id=model_id, tier=classify(adapter, model_id))
    return Catalog(platform=platform, models=_sorted(list(seen.values())))


# -- the CLI listings ---------------------------------------------------------

def _binary(adapter: models.Adapter) -> str:
    from . import cli_discovery
    return cli_discovery.resolve_binary(adapter.binary) or adapter.binary


def _creationflags() -> int:
    from . import winproc
    return winproc.creationflags()


def _list_codex(adapter: models.Adapter) -> list[ModelInfo]:
    """`model/list` over a short-lived `codex app-server`. Follows
    `nextCursor`, drops `hidden` models, keeps the CLI's order."""
    proc = subprocess.Popen([_binary(adapter), "app-server", "--listen", "stdio://"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True,
                            creationflags=_creationflags())
    deadline = time.monotonic() + _LIST_TIMEOUT_S
    result: list[dict] = []
    error: list[str] = []

    def converse():
        def send(msg):
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def reply(rid):
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("id") == rid:
                    return msg
            raise RuntimeError("the CLI closed before answering")

        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "vori-models", "version": "0.1.0"},
                         "capabilities": {"experimentalApi": True}}})
        reply(1)
        send({"method": "initialized", "params": {}})
        cursor, rid = None, 2
        while True:
            params = {"cursor": cursor} if cursor else {}
            send({"id": rid, "method": "model/list", "params": params})
            msg = reply(rid)
            if "error" in msg:
                raise RuntimeError((msg["error"] or {}).get("message") or "model/list failed")
            body = msg.get("result") or {}
            result.extend(d for d in body.get("data") or [] if isinstance(d, dict))
            cursor, rid = body.get("nextCursor"), rid + 1
            if not cursor or rid > 20:
                return

    def run():
        try:
            converse()
        except Exception as exc:         # reported, never raised off-thread
            error.append(str(exc))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(max(0.0, deadline - time.monotonic()))
    try:
        proc.kill()
    except OSError:
        pass
    if t.is_alive():
        raise TimeoutError(f"the CLI did not list its models within {_LIST_TIMEOUT_S}s")
    if error:
        raise RuntimeError(error[0])
    out = []
    for d in result:
        model_id = str(d.get("id") or d.get("model") or "").strip()
        if not model_id or d.get("hidden"):
            continue
        out.append(ModelInfo(id=model_id, label=str(d.get("displayName") or ""),
                             tier=classify(adapter, model_id),
                             description=str(d.get("description") or ""),
                             default=bool(d.get("isDefault"))))
    return out


def _list_agy(adapter: models.Adapter) -> list[ModelInfo]:
    """`agy models`: a progress line, then `id<TAB>label` per model."""
    proc = subprocess.run([_binary(adapter), "models"], capture_output=True, text=True,
                          timeout=_LIST_TIMEOUT_S, stdin=subprocess.DEVNULL,
                          creationflags=_creationflags())
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(tail[-1][:160] if tail else f"the CLI exited {proc.returncode}")
    return parse_agy(adapter, proc.stdout or "")


def parse_agy(adapter: models.Adapter, text: str) -> list[ModelInfo]:
    out = []
    for line in text.splitlines():
        if "\t" not in line:
            continue                     # "Fetching available models..."
        model_id, _, label = line.partition("\t")
        model_id = model_id.strip()
        if model_id and " " not in model_id:
            out.append(ModelInfo(id=model_id, label=label.strip(),
                                 tier=classify(adapter, model_id)))
    return out


#: Named by `Adapter.lister`. An adapter with no lister uses the registry.
LISTERS: dict[str, Callable[[models.Adapter], list[ModelInfo]]] = {
    "codex-app-server": _list_codex,
    "agy-models": _list_agy,
}


# -- the cache ----------------------------------------------------------------

_lock = threading.RLock()
_loaded = False
_catalogs: dict[str, Catalog] = {}
#: platform -> model ids the person has been told went missing
_told: dict[str, set[str]] = {}
_refreshing: set[str] = set()
#: platform -> why the last listing failed (kept when no listing ever worked)
_errors: dict[str, str] = {}


def _path():
    from .storage import paths as storage_paths
    return storage_paths.home() / "engine_models.json"


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for platform, raw in (data.get("catalogs") or {}).items():
        if platform not in models.REGISTRY or not isinstance(raw, dict):
            continue
        try:
            listed = [ModelInfo(**{k: v for k, v in m.items() if k in ModelInfo.__dataclass_fields__})
                      for m in raw.get("models") or [] if isinstance(m, dict) and m.get("id")]
        except TypeError:
            continue
        if listed:
            _catalogs[platform] = Catalog(platform=platform, models=listed, source=CLI,
                                          authoritative=True, at=raw.get("at"))
    for platform, ids in (data.get("told") or {}).items():
        if isinstance(ids, list):
            _told[platform] = {str(i) for i in ids}


def _save() -> None:
    _load()                  # never write over what disk had before we read it
    data = {"catalogs": {p: {"at": c.at, "models": [asdict(m) for m in c.models]}
                         for p, c in _catalogs.items() if c.source == CLI},
            "told": {p: sorted(ids) for p, ids in _told.items() if ids}}
    try:
        from .state import disk as state_disk
        state_disk.write_json_atomic(str(_path()), data, indent=None)
    except Exception:
        pass                             # a cache; losing it costs one listing


def reset_for_tests() -> None:
    global _loaded
    with _lock:
        _loaded = False
        _catalogs.clear()
        _told.clear()
        _refreshing.clear()
        _errors.clear()


# -- the questions ------------------------------------------------------------

def catalog(platform: str) -> Catalog:
    """Every model `platform` offers, tiered. Never raises and never empty
    for a registered platform: the last good CLI listing if there is one,
    else the registry. Runs no process — `refresh` does that."""
    if platform not in models.REGISTRY:
        raise KeyError(platform)
    with _lock:
        _load()
        cached = _catalogs.get(platform)
        if cached is not None:
            return cached
        fallback = registry_catalog(platform)
        fallback.error = _errors.get(platform)
        return fallback



def is_missing(platform: str, model_id: str) -> bool:
    """True only when the CLI's own list is known and `model_id` is not on
    it. A registry catalog never makes anything missing."""
    if not model_id or platform not in models.REGISTRY:
        return False
    cat = catalog(platform)
    return cat.authoritative and not cat.has(model_id)


def refresh(platform: str) -> Catalog:
    """Ask the CLI for its list now, synchronously. On failure the previous
    catalog stands and carries the reason in `error`."""
    adapter = models.REGISTRY[platform]
    lister = LISTERS.get(adapter.lister)
    if lister is None:
        return catalog(platform)
    try:
        listed = lister(adapter)
        if not listed:
            raise RuntimeError("the CLI listed no models")
    except Exception as exc:              # noqa: BLE001 — every failure is a note
        reason = f"couldn't list {platform}'s models ({exc})"[:240]
        with _lock:
            _errors[platform] = reason
            if platform in _catalogs:
                _catalogs[platform].error = reason
        return catalog(platform)
    with _lock:
        _load()
        _errors.pop(platform, None)
        _catalogs[platform] = Catalog(platform=platform, models=_sorted(listed), source=CLI,
                                      authoritative=True, at=time.time())
        _save()
    announce_missing(platform)
    return _catalogs[platform]


def missing_rows(platform: str) -> list[tuple[str, str]]:
    """`(row, model)` for every stored engine row on `platform` naming a
    model the CLI's own list no longer has. Those rows are running on the
    recommendation instead (`models._effective_adapter`)."""
    rows = models.read_engine_settings(for_platform=platform)["rows"]
    return [(row, r["alias"]) for row, r in rows.items()
            if r["alias"] and is_missing(platform, r["alias"])]


def announce_missing(platform: str) -> list[str]:
    """Tell the person, once, about each stored model that has left the
    CLI's list — what it was, and what runs instead. Returns the lines
    said. Never raises: this runs on the tail of a listing."""
    try:
        gone = missing_rows(platform)
        fresh = set(untold_missing(platform, sorted({m for _r, m in gone})))
        if not gone and not fresh:
            return []
        effective = models._effective_adapter(platform)        # noqa: SLF001
        lines = []
        for row, model in gone:
            if model not in fresh:
                continue
            instead = (effective.roles.get(models.MAIN) if row == models.CONVERSATION
                       else effective.tiers.get(row))
            lines.append(f"{platform} no longer offers {model}, which you chose for "
                         f"{row} — running {instead} (recommended) instead. Pick "
                         "another in Settings › Engine, or leave it and it comes "
                         "back if the model does.")
        from . import ui
        for line in lines:
            ui.event(ui.KIND_NOTICE, line, ui.NORMAL)
        return lines
    except Exception:                    # noqa: BLE001
        return []


def refresh_async(platform: str, then: Callable[[], None] | None = None) -> bool:
    """`refresh` on its own thread; False if one is already running for
    this platform. `then` runs afterwards, whatever happened."""
    with _lock:
        if platform in _refreshing:
            return False
        _refreshing.add(platform)

    def run():
        try:
            refresh(platform)
        finally:
            with _lock:
                _refreshing.discard(platform)
            if then is not None:
                try:
                    then()
                except Exception:
                    pass

    threading.Thread(target=run, name=f"engine-models-{platform}", daemon=True).start()
    return True


def is_refreshing(platform: str) -> bool:
    with _lock:
        return platform in _refreshing


def stale(platform: str, max_age_s: float = 3600) -> bool:
    """Worth asking the CLI again: it has a listing and we have none, or
    ours is older than `max_age_s`."""
    adapter = models.REGISTRY[platform]
    if adapter.lister not in LISTERS:
        return False
    cat = catalog(platform)
    return cat.source != CLI or not cat.at or time.time() - cat.at > max_age_s


def untold_missing(platform: str, model_ids: list[str]) -> list[str]:
    """Of these missing ids, the ones the person hasn't been told about —
    and mark them told. Ids no longer missing are forgotten, so a model
    that comes back and vanishes again is announced again."""
    with _lock:
        _load()
        told = _told.setdefault(platform, set())
        current = set(model_ids)
        fresh = [m for m in model_ids if m not in told]
        if fresh or told - current:
            _told[platform] = (told & current) | set(fresh)
            _save()
        return fresh


def views() -> dict[str, dict[str, Any]]:
    """Every registered platform's catalog, for the settings slice."""
    out = {}
    for platform in models.REGISTRY:
        view = catalog(platform).view()
        view["refreshing"] = is_refreshing(platform)
        out[platform] = view
    return out
