"""Per-agent model overrides — one engine and one model for one agent.

An agent definition names a **tier** (`light`/`standard`/`deep`), never a
model: a tier means something on every engine, so a definition written on
Claude still runs on Codex. That stays the portable default. An override
is the person saying "but when *this* agent runs, use *that* model" — the
beta request was a Codex user wanting their designer on one GPT model and
their implementers on another.

## The data model (what a later change may rely on)

Stored in vault settings, beside the engine table it refines, never in the
agent's own file — the definition stays portable and a system agent's file
stays untouched (AG-6 locks its tier; an override doesn't edit it):

    engine:
      agents:
        <agent slug>:            # the agent's id (decision 0035), never its name
          platform: codex        # a `models.REGISTRY` key
          model: gpt-6.1-astra   # the CLI's own model id, never a display label
          is the person saying "but when *this* agent runs, use *that* model" —
          for example a designer on one GPT model and implementers on another.
which is exactly how every agent behaved before this existed.

`always` decides when the override applies:

- **false** (the default) — only when the agent would run on `platform`
  anyway. On any other engine the agent uses its tier, as if there were no
  override. "Would run on" is the platform the spawn resolved by itself
  (`WorkerPool._resolve_platform`): the conversation's engine unless the
  Workers table sends that tier elsewhere.
- **true** — the agent always runs on `platform`, even when the
  conversation is on another engine. The screen asks for an explicit
  confirmation before storing this; the store itself does not.

## Resolution, once, at spawn

`resolve()` is the one function a spawn asks. It returns the platform the
worker runs on and the model id to send, or `model=None` for "the tier, as
before". It never refuses: an override that cannot be honoured falls back
to the tier on the platform the spawn would otherwise have used, keeps
running, and says so once (`_tell_once`):

- `always` and `platform` not installed/signed in/unregistered
- the chosen model gone from that CLI's own list
  (`engine_models.is_missing` — only an authoritative listing can say so)
That is a deliberate exception to 0035's fail-closed rule, made by the user:
falling back to the tier is never a *wider* capability than asked — the agent's
mandate, tools and brief are unchanged; only the model is — and a missing model
is the account's change, not a bad binding.

The result is stamped on the record (`TaskRecord.agent_model` and
`.platform`), so a resumed worker comes back on the same model even if the
override has moved since — the same discipline `rec.platform` keeps.

An explicit `--model` at spawn bypasses the override entirely (it is the
spoken escape hatch and already names a model or tier). An explicit
`--engine` keeps its platform: `always` cannot move it, but the model still
applies when the engines match.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

from . import models

#: The key under `engine:` in settings.yaml.
KEY = "agents"


@dataclass(frozen=True)
class Override:
    slug: str
    platform: str
    model: str
    always: bool = False

    def view(self) -> dict[str, Any]:
        return {"platform": self.platform, "model": self.model, "always": self.always}


@dataclass(frozen=True)
class Resolution:
    """What a spawn runs. `model` is None when the tier decides, exactly as
    with no override; `note` is the fallback line when the override could
    not be honoured (said once, but returned every time so the record can
    carry it)."""

    platform: str
    model: str | None = None
    note: str | None = None


# -- storage ------------------------------------------------------------------

def _parse(raw: Any) -> dict[str, Override]:
    out: dict[str, Override] = {}
    if not isinstance(raw, dict):
        return out
    for slug, row in raw.items():
        if not isinstance(row, dict):
            continue
        platform = str(row.get("platform") or "").strip().lower()
        model = str(row.get("model") or "").strip()
        if slug and platform and model:
            out[str(slug)] = Override(str(slug), platform, model, bool(row.get("always")))
    return out


def read_all() -> dict[str, Override]:
    """Every stored override, keyed by agent slug. Includes overrides for
    slugs no agent has any more — `views()` filters those for the screen."""
    with models._settings_lock:                                  # noqa: SLF001
        engine = models._engine_data(models._read_full_settings())  # noqa: SLF001
        return _parse(engine.get(KEY))


def get(slug: str) -> Override | None:
    return read_all().get(slug)


def _write(mutate) -> None:
    import yaml
    with models._settings_lock:                                  # noqa: SLF001
        data = models._read_full_settings()                      # noqa: SLF001
        engine = models._engine_data(data)                       # noqa: SLF001
        current = {s: o.view() for s, o in _parse(engine.get(KEY)).items()}
        mutate(current)
        if current:
            engine[KEY] = current
        else:
            engine.pop(KEY, None)
        data["engine"] = engine
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        models._settings_path().write_text(text, encoding="utf-8")  # noqa: SLF001


def set_override(slug: str, platform: str, model: str, always: bool = False) -> Override:
    """Store (or replace) `slug`'s override. Validation is the caller's —
    `VoiceSession._set_agent_model` is the door; this only writes."""
    override = Override(slug, platform, model, bool(always))
    _write(lambda rows: rows.__setitem__(slug, override.view()))
    return override


def clear(slug: str) -> bool:
    """Remove `slug`'s override; False if there was none. Called on agent
    delete too, so a new agent reusing the slug never inherits it."""
    existed = slug in read_all()
    if existed:
        _write(lambda rows: rows.pop(slug, None))
    return existed


# -- resolution ---------------------------------------------------------------

_lock = threading.Lock()
#: (slug, platform, model, reason) already told this process
_told: set[tuple[str, str, str, str]] = set()


def _tell_once(key: tuple[str, str, str, str], line: str) -> None:
    with _lock:
        if key in _told:
            return
        _told.add(key)
    try:
        from . import ui
        ui.event(ui.KIND_NOTICE, line, ui.NORMAL)
    except Exception:                    # noqa: BLE001 — a notice never blocks a spawn
        pass


def reset_for_tests() -> None:
    with _lock:
        _told.clear()


def resolve(slug: str, natural_platform: str, *, can_switch: bool = True) -> Resolution:
    """The platform and model `slug` runs on, given the platform the spawn
    resolved without any override. `can_switch=False` when an explicit
    `--engine` fixed the platform: `always` may not move it."""
    override = get(slug) if slug else None
    if override is None:
        return Resolution(natural_platform)
    target = natural_platform
    if override.always and can_switch and override.platform != natural_platform:
        reason = (f"unknown engine {override.platform!r}"
                  if override.platform not in models.REGISTRY
                  else models.platform_unavailable_reason(override.platform))
        if reason:
            note = (f"{slug} is set to always run on {override.platform} "
                    f"({override.model}), but {reason} — running it on its tier "
                    f"on {natural_platform} instead.")
            _tell_once((slug, override.platform, override.model, "engine"), note)
            return Resolution(natural_platform, None, note)
        target = override.platform
    if target != override.platform:
        return Resolution(natural_platform)
    from . import engine_models
    if engine_models.is_missing(target, override.model):
        note = (f"{target} no longer offers {override.model}, which you chose "
                f"for {slug} — running it on its tier instead. Pick another "
                "model on the agent, or leave it and it comes back if the "
                "model does.")
        _tell_once((slug, target, override.model, "missing"), note)
        return Resolution(natural_platform, None, note)
    return Resolution(target, override.model)


# -- the slice ----------------------------------------------------------------

def views() -> dict[str, dict[str, Any]]:
    """`settings.engine.agent_overrides`: every override whose agent still
    exists, with `missing` (the model left the CLI's list) and
    `unavailable` (why the engine can't run, or "") so the screen can say
    what will actually happen without re-deriving `resolve`."""
    from . import engine_models
    try:
        from .extensions import agents as agents_mod
        existing = {str(r.get("slug")) for r in agents_mod.list_agents()}
    except Exception:                    # noqa: BLE001 — no vault, no agents
        existing = set()
    out: dict[str, dict[str, Any]] = {}
    for slug, override in read_all().items():
        if slug not in existing:
            continue
        registered = override.platform in models.REGISTRY
        out[slug] = {
            **override.view(),
            "missing": registered and engine_models.is_missing(override.platform, override.model),
            "unavailable": ((models.platform_unavailable_reason(override.platform) or "")
                            if registered else f"unknown engine {override.platform!r}"),
        }
    return out
