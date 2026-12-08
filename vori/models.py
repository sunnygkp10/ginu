"""Who picks which model: three layers, each owned by whoever knows best.

The problem this solves was measured, not imagined: an evening of real use
spawned fifteen workers that all silently inherited the account default —
the top tier — and burned the five-hour usage window in half an hour
(docs/decisions/0016). And the next CLI's model names will look nothing
like Claude's, so the fix cannot be hardcoding aliases deeper.
Three layers:

1. **vori fixes the vocabulary.** The ROLES are the jobs vori needs done —
   main conversation, worker execution, result summarising. The TIERS are a
   fixed reasoning-depth scale with a cost hint. Fixed, not freeform:
   otherwise vori can't reason about them.
2. **Each adapter declares its models** against those roles and tiers, in
   code, at adapter-authoring time — like tool descriptions.
   Version-controlled, reviewable. Adapters register into `REGISTRY`
   keyed by platform id; `CLAUDE` is the first entry and `DEFAULT_PLATFORM`.
3. **User config overrides any role** (the VORI_MODEL / VORI_WORKER_MODEL /
   VORI_WORKER_SUMMARY_MODEL environment settings), surviving adapter
   updates. If someone wants the top tier for everything, nothing stops
   them. This is a different axis from the engine table below — role, not
   tier — and it keeps winning for the roles it names.

The main thread never guesses a model. Graceful degradation falls out: an
adapter that declares one model resolves every role and tier to it, with no
special-casing anywhere else.
The engine table adds a fourth,
persisted layer between (2) and (3): which platform is active, and a
per-tier alias override a person made in Settings. It lives in the vault's
`settings/settings.yaml` under an `engine:` key — a decision, not a cached
answer, so it belongs beside the vault's other durable state (PR-3), not in
`local.json`. Resolution order for a tier is exactly: a pinned override →
the stored auto-mapped or default row → the adapter's declared default. An
empty or absent `engine:` key — every vault today — resolves identically to
the frozen-literal behaviour this replaces; that is what makes the change
safe to land ahead of the settings surface that will write to it (tasks.md
§1.2-§1.5).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import threading
from typing import Any

from .config import CFG

# -- the fixed vocabulary -----------------------------------------------------

# Roles: the jobs. (The filler role existed here briefly; it died with the
# user-turn-gap filler — docs/decisions/0018.)
MAIN = "main"          # the conversation and orchestration thread
WORKER = "worker"      # a delegated task's executor
SUMMARY = "summary"    # one-shot summarising: handovers, greeting, janitor

ROLES = (MAIN, WORKER, SUMMARY)

# Ginu's first-line approver for worker permission asks (permission-modes
# design §4.2): a bare one-shot judging one request. Not a user-facing role
# — nobody picks its model — so it is kept out of ROLES and resolved at a
# fixed tier on every adapter: STANDARD, chosen not inherited (0016). A
# wrong allow on an outside write is not free, the calls are rare, and the
# price difference is cents. Codex runs it at low effort: a yes/no on one
# request does not need the standard tier's deliberation.
JUDGE = "judge"
JUDGE_TIER = "standard"
JUDGE_EFFORT = {"codex": "low"}

# Tiers: reasoning depth with a cost hint, cheap to expensive. What a spawn
# or retier names when it doesn't name a raw model id. Adapters map these;
# vori's prompts and policies reason in them.
LIGHT = "light"        # mechanical: renames, applying diffs, known test runs
STANDARD = "standard"  # normal coding
DEEP = "deep"          # genuinely hard: subtle debugging, design
APEX = "apex"          # the ceiling, for sustained hard reasoning

TIERS = (LIGHT, STANDARD, DEEP, APEX)


@dataclass(frozen=True)
class Adapter:
    """One agent CLI's declaration: its models, against vori's vocabulary.

    `tiers` and `roles` may be sparse or even single-entry — `resolve`
    degrades to whatever is declared rather than guessing. `aliases` are the
    adapter's own model names, accepted as pass-through so a user who knows
    the CLI can keep speaking its language.
    """

    name: str
    tiers: dict[str, str] = field(default_factory=dict)
    roles: dict[str, str] = field(default_factory=dict)
    aliases: frozenset[str] = frozenset()
    # Does this CLI tell us how much context it is holding? The Claude CLI
    # does, on every `result` event. The next one may not, and that is not a
    # defect — it changes which signal the context swap can trigger on
    # (decision 0022: tokens where reported, timing always, calibration by
    # timing). Declared here beside the models rather than sniffed at
    # runtime, for the same reason the models are: an adapter's capabilities
    # are a fact about the adapter, written down at adapter-authoring time
    # and reviewable, not something the main thread gets to guess.
    reports_usage: bool = True
    live_bridge: bool = False
    # The second axis, where a CLI has one: how hard the model is asked to
    # think, independent of which model it is. Codex advertises six levels
    # per model (`model/list` → `supportedReasoningEfforts`) and inherits
    # `model_reasoning_effort` from the user's config.toml when nobody says
    # otherwise — which is how every tier, including the cheapest background
    # worker, silently ran at whatever the config file happened to name.
    # Declaring it here makes the tier the thing that decides. Empty for an
    # adapter with no such axis: the Claude CLI has none, and a blank effort
    # is never sent rather than being sent as a default.
    efforts: dict[str, str] = field(default_factory=dict)
    #: what a person may choose from, cheapest first. Declared rather than
    #: probed because the settings slice is seeded on the boot path and may
    #: not start a CLI process to ask. Codex also advertises `ultra`, which
    #: is deliberately absent: it delegates to further agents of its own,
    #: and deciding what to delegate is vori's job, not the model's.
    effort_choices: tuple[str, ...] = ()
    #: context window in tokens, per model id, for every model the adapter
    #: names in `tiers`/`roles`. Required: the context swap sizes its bands
    #: as fractions of the running model's window, so a model without one
    #: is measured against the smallest declared window instead.
    #: `scripts/test_model_context_windows.py` refuses a registry row that
    #: leaves a model out.
    context_windows: dict[str, int] = field(default_factory=dict)
    #: How this CLI lists its own models — a key of
    #: `engine_models.LISTERS`, or "" for a CLI with no listing (the
    #: catalog is then this declaration). See `vori/engine_models.py`.
    lister: str = ""
    #: `(regex, tier)` pairs placing a listed model id in a tier, first
    #: match wins. A listing names models but never says what they cost;
    #: this short table is where vori says it, reviewably.
    families: tuple[tuple[str, str], ...] = ()
    #: A role's effort, fixed by `_effective_adapter` before tier rows are
    #: overlaid — so pinning a tier to another model can never change how
    #: hard a ROLE thinks by accident. Empty on the declared adapters.
    role_efforts: dict[str, str] = field(default_factory=dict)

    @property
    def binary(self) -> str:
        # Two engines now answer with an executable of their own, and the
        # fall-through is a real claim rather than a default: DeepSeek and
        # Claude both genuinely run on CLAUDE_BIN (DeepSeek through the
        # Anthropic-compatible endpoint its adapter points there), so
        # anything unnamed really is Claude. Gemini is the first engine that
        # is neither, and this property is the only thing that stops
        # `bridge_for(platform="gemini")` spawning the Claude binary and
        # reporting itself as Gemini. A new CLI must be added here, in
        # `bridge_for`, and in `cli_discovery.CLIS` — the test asserts the
        # first two together, because either one alone fails silently. It
        # also needs a memory-source declaration in `engine_memory.py`;
        # `scripts/test_engine_memory_sources.py` refuses a registry
        # without one.
        if self.name == "codex":
            return CFG.CODEX_BIN
        if self.name == "gemini":
            return CFG.GEMINI_BIN
        return CFG.CLAUDE_BIN

    def effort_for_tier(self, tier: str) -> str:
        """The reasoning effort for a tier — "" when this CLI has no such
        axis, or when the tier isn't one of ours (a raw model id, say)."""
        return self.efforts.get(tier, "")

    def effort_for_role(self, role: str) -> str:
        """A role's effort, via the first tier declaring that role's model.

        Deterministic because `tiers` is written cheapest-first and dicts
        keep insertion order: a model declared at both `deep` and `apex`
        answers with `deep`'s effort, which is the conservative one.
        """
        if role in self.role_efforts:
            return self.role_efforts[role]
        for tier, model in self.tiers.items():
            if model == self.roles.get(role):
                return self.efforts.get(tier, "")
        return ""

    def model_for_tier(self, tier: str) -> str | None:
        if tier in self.tiers:
            return self.tiers[tier]
        if tier in self.aliases or tier.startswith("claude-"):
            return tier                      # the adapter's own vocabulary
        return None

    def model_for_role(self, role: str) -> str:
        if role in self.roles:
            return self.roles[role]
        # Degradation: one declared model serves every job. An adapter with
        # nothing declared at all is a bug worth hearing about early.
        for fallback in (self.roles.get(MAIN), *self.tiers.values()):
            if fallback:
                return fallback
        raise ValueError(f"adapter {self.name!r} declares no models at all")


# The Claude CLI's declaration. Chosen per 0016: conversation floors at
# opus with apex one verb away; workers floor at sonnet with per-task
# escalation; summarising is easier than producing, so haiku.
CLAUDE = Adapter(
    name="claude",
    live_bridge=True,
    tiers={LIGHT: "haiku", STANDARD: "sonnet", DEEP: "opus", APEX: "fable"},
    roles={MAIN: "opus", WORKER: "sonnet", SUMMARY: "haiku"},
    aliases=frozenset({"haiku", "sonnet", "opus", "fable"}),
    # No `lister`: the Claude CLI has no machine-readable model list
    # (engine_automap's docstring), so its catalog is this declaration.
    families=((r"haiku", LIGHT), (r"sonnet", STANDARD), (r"opus", DEEP),
              (r"fable", APEX)),
    # `usage.cache_read_input_tokens` / `cache_creation_input_tokens` /
    # `input_tokens` on every result event — verified against the installed
    # CLI, and the numbers `context.py` writes down.
    reports_usage=True,
    context_windows={"haiku": 200_000, "sonnet": 1_000_000,
                     "opus": 1_000_000, "fable": 1_000_000},
)

# The Codex CLI's declaration, taken from what the installed CLI itself
# advertises (`model/list` on the app server, 0.154.0) rather
# than from a guess: five models, each supporting low → ultra effort.
# `gpt-5.3-codex` was declared here first and is NOT usable — the API
# rejects it outright for ChatGPT accounts ("model is not supported when
# using Codex with a ChatGPT account").
#
# The ramp below spends on the two axes together: a cheaper model AND less
# reasoning at the bottom, the most capable model thinking hard at the top.
# `xhigh` rather than `max`/`ultra` at the ceiling is deliberate — `ultra`
# delegates to further agents of its own, which is vori's job, not the
# model's. Bridge availability remains a separate capability.
CODEX = Adapter(
    name="codex",
    live_bridge=True,
    tiers={LIGHT: "gpt-5.6-luna", STANDARD: "gpt-5.6-terra",
           DEEP: "gpt-6-astra", APEX: "gpt-6-astra"},
    # Codex's own quality axis. The top two tiers share a model and differ
    # only here, which is the whole reason this field exists.
    efforts={LIGHT: "low", STANDARD: "medium", DEEP: "high", APEX: "xhigh"},
    effort_choices=("low", "medium", "high", "xhigh", "max"),
    roles={MAIN: "gpt-6-astra", WORKER: "gpt-5.6-terra",
           SUMMARY: "gpt-5.6-luna"},
    aliases=frozenset({"gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra",
                       "gpt-5.6-luna", "gpt-5.5"}),
    reports_usage=False,
    # `model/list` on the app server — the account's real list, so a pinned
    # model that leaves it is noticed (vori/engine_models.py). The families
    # follow Codex's own descriptions: luna "fast and affordable", terra
    # "balanced", sol "workhorse", astra "frontier".
    lister="codex-app-server",
    families=((r"luna", LIGHT), (r"terra", STANDARD), (r"sol", STANDARD),
              (r"astra", DEEP)),
    context_windows={"gpt-6-astra": 400_000, "gpt-5.6-terra": 400_000,
                     "gpt-5.6-luna": 400_000},
)

# DeepSeek, and the reason it is an adapter rather than a third CLI: it
# publishes an Anthropic-compatible endpoint, so it runs on the Claude
# binary and the Claude bridge with a base URL and token pointed elsewhere.
# `binary` below already answers CLAUDE_BIN for it, and `bridge_for` already
# returns ClaudeBridge for anything that is not codex — neither needed a
# special case, which is the point.
# Two models, priced at $0.15/$0.60 per Mtok off-peak for flash
# against $3/$15 for Kimi K3, which is why this one and not that one. Their
# own gateway maps claude-opus* to v4-pro and claude-sonnet*/haiku* to
# flash; we name their models directly instead, so the tier we chose is the
# tier that runs rather than a mapping we would have to keep in step.
# `reports_usage=True` is now verified rather than assumed: the dsproof2
# worker lane ran on this platform and its transcript carries
# real `usage` blocks — input_tokens, output_tokens, and a non-zero
# cache_read_input_tokens, which a surface that merely echoed a shape would
# not produce. That is what the token-based half of the context swap needs
# (decision 0022); it no longer has to fall back to timing here.
DEEPSEEK = Adapter(
    name="deepseek",
    live_bridge=True,
    tiers={LIGHT: "deepseek-flash", STANDARD: "deepseek-flash",
           DEEP: "deepseek-v4-pro", APEX: "deepseek-v4-pro"},
    roles={MAIN: "deepseek-v4-pro", WORKER: "deepseek-flash",
           SUMMARY: "deepseek-flash"},
    aliases=frozenset({"deepseek-flash", "deepseek-v4-pro"}),
    families=((r"flash", STANDARD), (r"pro", DEEP)),
    reports_usage=True,
    context_windows={"deepseek-flash": 128_000, "deepseek-v4-pro": 128_000},
)

# Gemini, and the first engine here that is a genuine third CLI rather than
# a second endpoint on an existing binary. It is spawned by `GeminiBridge`
# (vori/gemini_bridge.py) — a long-lived `agy`/`gemini` process in
# bidirectional stream-json mode — and the executable is `binary` above.
# Every model name below comes from the installed CLI's own `agy models`
# (3.8-flash / 3.7-flash / 3.6-flash / 3.1-pro) rather than
# from a guess about what Google calls things, and each name carries its
# reasoning depth in the name itself — `-low`, `-medium`, `-high`. That is
# why `efforts` is left EMPTY even though `agy --effort` exists: the tier
# and the effort are already the same decision, spelled once in the model
# id, and declaring a second axis would let the two disagree.
# `gemini_bridge._argv` drops an effort that is not one of agy's three,
# which matters because `ClaudeBridge.__init__` resolves effort against the
# SESSION's platform even when the worker is on a different one.
#
# `reports_usage=False` for now, and for the reason DEEPSEEK's comment
# records rather than a different one: the CLI's changelog says the
# stream-json usage object "now reports token accounting including
# cache_read_tokens", and `GeminiBridge._handle` reads exactly that key —
# but no real run has been checked, and a wrong True feeds the context swap
# fabricated numbers (decision 0022). Flip it after one worker lane's
# transcript is read, the way DeepSeek was flipped after dsproof2.
GEMINI = Adapter(
    name="gemini",
    live_bridge=True,
    tiers={LIGHT: "gemini-3.8-flash-low", STANDARD: "gemini-3.8-flash-medium",
           DEEP: "gemini-3.1-pro-low", APEX: "gemini-3.1-pro-high"},
    roles={MAIN: "gemini-3.1-pro-high", WORKER: "gemini-3.8-flash-medium",
           SUMMARY: "gemini-3.8-flash-low"},
    aliases=frozenset({
        "gemini-3.8-flash-low", "gemini-3.8-flash-medium", "gemini-3.8-flash-high",
        "gemini-3.1-pro-low", "gemini-3.1-pro-high"}),
    # `agy models` lists every model the account can use, including other
    # vendors' (claude-*, gpt-oss-*); those land under `other`.
    lister="agy-models",
    families=((r"^gemini-.*flash.*-low$", LIGHT),
              (r"^gemini-.*flash", STANDARD), (r"^gemini-.*pro", DEEP)),
    reports_usage=False,
    context_windows={
        "gemini-3.8-flash-low": 1_000_000, "gemini-3.8-flash-medium": 1_000_000,
        "gemini-3.1-pro-low": 1_000_000, "gemini-3.1-pro-high": 1_000_000},
)

# The registry: every adapter vori knows about, keyed by platform id. CLAUDE
# is the first entry and the default platform — the one an absent or unknown
# `engine.platform` resolves to (tasks.md §1.1). The next CLI's adapter
# registers here; nothing else in this module changes shape to take it.
# Registering also means declaring where the engine keeps its own memory
# and instruction files (`vori/engine_memory.py`) — required, and enforced
# by `scripts/test_engine_memory_sources.py`.
REGISTRY: dict[str, Adapter] = {
    CLAUDE.name: CLAUDE, CODEX.name: CODEX, DEEPSEEK.name: DEEPSEEK,
    GEMINI.name: GEMINI}
DEFAULT_PLATFORM = CLAUDE.name


def context_window(model: str) -> int | None:
    """The declared context window of a model id, or None if no adapter
    declares it. Model ids are unique across adapters."""
    for adapter in REGISTRY.values():
        if model in adapter.context_windows:
            return adapter.context_windows[model]
    return None


def min_context_window() -> int:
    """The smallest declared window — the conservative stand-in for a model
    nobody declared."""
    return min(w for a in REGISTRY.values() for w in a.context_windows.values())


def _hosted_availability(platform: str) -> dict[str, Any]:
    """An availability row for a platform that is not a CLI at all.

    `cli_discovery` probes executables, and DeepSeek has none — it borrows
    the Claude binary. So there is no row to look up, and a screen that
    iterates the registry would otherwise crash on the lookup rather than
    show anything. Its real readiness is one question, whether a key is
    set, which `bridge_unavailable_reason` already answers; the fields that
    only mean something for an installed CLI are left honestly empty.
    `installed: True` is not a claim about disk — it says there is nothing
    to install, so nothing to offer installing.
    """
    adapter = REGISTRY.get(platform)
    reason = bridge_unavailable_reason(platform)
    return {
        "id": platform,
        "label": adapter.name if adapter else platform,
        "installed": True,
        "auth": "unknown" if reason else "authenticated",
        "version": "",
        "login": "",
        "driveable": reason is None,
        "reason": reason,
        "install_hint": "",
        "home": "",
    }


def bridge_unavailable_reason(platform: str) -> str | None:
    adapter = REGISTRY.get(platform)
    if adapter is None:
        return f"unknown platform {platform!r}"
    if not adapter.live_bridge:
        return f"{platform} streaming bridge is not implemented"
    # DeepSeek's bridge exists (it is Claude's), but without a key every
    # worker on it would start, fail its first call and report something
    # unhelpful. Unavailable-with-a-reason is the honest state, and it is
    # the state the settings slice already knows how to show.
    if platform == DEEPSEEK.name and not CFG.DEEPSEEK_API_KEY:
        return "no DeepSeek API key — set DEEPSEEK_API_KEY"
    # Gemini deliberately gets no branch here, and that is the decision
    # rather than an omission. DeepSeek needs one because it is not a CLI
    # and so `cli_discovery` has no row that could answer "is a credential
    # present". Gemini IS a CLI: `cli_discovery` owns installed-ness and
    # sign-in state for it, and `engine_slice_view` reads its row for both.
    # Adding a second, key-shaped answer here would be a claim about a
    # credential the CLI holds itself (OAuth, not a key we hand it), and
    # the two answers could disagree on screen.
    return None

# User-config overrides, by role. CFG values are the user's file/env layer;
# empty string means "no opinion", which falls through to the adapter. A
# different axis from the engine table below — role, not tier — and it
# keeps winning for the roles it names (tasks.md §1.1).
_OVERRIDES = {
    MAIN: lambda: CFG.MODEL,
    WORKER: lambda: CFG.WORKER_MODEL,
    SUMMARY: lambda: CFG.WORKER_SUMMARY_MODEL,
}


# -- the engine table: persisted platform + per-tier alias overrides --------

#: The vault-relative path every settings read/write in the codebase agrees
#: on (`vori/storage/vault.py` writes it as `{}` at skeleton time).
SETTINGS_PATH = "settings/settings.yaml"

#: The engine table only edits these three — `apex` is an escalation, named
#: by saying so for one spawn, never a fourth peer row (design.md §7.3).
ENGINE_TIERS = (LIGHT, STANDARD, DEEP)

#: The fourth row, and not a tier: the model the MAIN role — the voice
#: conversation itself — runs on. Before it existed nothing in Settings
#: reached that model at all. MAIN resolves through `roles[MAIN]`, never
#: through a tier row, so pinning `deep` to another model left the
#: conversation where it was, and the only way to move it was `/model`
#: (or saying "use X"), which lasts one session.
CONVERSATION = "conversation"
ENGINE_ROWS = (CONVERSATION, *ENGINE_TIERS)
_settings_lock = threading.RLock()


def _settings_path():
    from .storage import paths as storage_paths
    return storage_paths.vault() / SETTINGS_PATH


def _read_full_settings() -> dict[str, Any]:
    """The settings document with the declared defaults filling its holes
    (`vori/storage/defaults.py`). An absent or unreadable file reads as the
    defaults, not as `{}` — the answer is the same either way, but now it
    comes from somewhere you can read."""
    import yaml
    from .storage import defaults
    try:
        data = yaml.safe_load(_settings_path().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        data = {}
    return defaults.merged(data)


def _engine_data(data: dict) -> dict:
    """Normalize legacy settings in memory; persist on the next edit.

    Legacy rows were authored for Claude, even if the old picker subsequently
    saved Codex. Never migrate them to the selected platform by accident.
    """
    raw = data.get("engine")
    engine = dict(raw) if isinstance(raw, dict) else {}
    platforms = engine.get("platforms")
    platforms = dict(platforms) if isinstance(platforms, dict) else {}
    legacy = {key: engine.pop(key) for key in ("rows", "cli_version", "mapped_at")
              if key in engine}
    if legacy:
        claude = dict(platforms.get("claude") or {})
        legacy_rows = legacy.get("rows")
        rows = dict(legacy_rows) if isinstance(legacy_rows, dict) else {}
        rows.update(claude.get("rows") or {})
        platforms["claude"] = {**legacy, **claude, "rows": rows}
    engine["platforms"] = platforms
    engine.setdefault("platform", DEFAULT_PLATFORM)
    return engine


def _platform_settings(engine: dict, platform: str) -> dict[str, Any]:
    raw = engine["platforms"].get(platform)
    raw = raw if isinstance(raw, dict) else {}
    rows_raw = raw.get("rows")
    rows_raw = rows_raw if isinstance(rows_raw, dict) else {}
    rows: dict[str, Any] = {}
    for tier in ENGINE_ROWS:
        row = rows_raw.get(tier)
        row = row if isinstance(row, dict) else {}
        rows[tier] = {"alias": row.get("alias") or None,
                      "pinned": bool(row.get("pinned")),
                      # None means "follow the adapter", exactly as a null
                      # alias does. A separate axis from the pin: the pin
                      # guards the alias from the auto-mapper, which never
                      # writes an effort at all.
                      "effort": row.get("effort") or None}
    return {
        "platform": platform,
        "rows": rows,
        "cli_version": raw.get("cli_version") or "",
        "mapped_at": raw.get("mapped_at") or None,
    }


#: The worker engine sub-table only edits these — same three rows as
#: `ENGINE_TIERS`, one platform choice apiece; empty means "inherit".
WORKER_ENGINE_TIERS = ENGINE_TIERS


def _worker_data(engine: dict[str, Any]) -> dict[str, Any]:
    raw = engine.get("worker")
    raw = raw if isinstance(raw, dict) else {}
    tiers_raw = raw.get("tiers")
    tiers_raw = tiers_raw if isinstance(tiers_raw, dict) else {}
    tiers = {tier: str(tiers_raw.get(tier) or "") for tier in WORKER_ENGINE_TIERS}
    return {"override": bool(raw.get("override")), "tiers": tiers}


def worker_engine_settings() -> dict[str, Any]:
    """The worker engine sub-table (Settings > Engine > Workers): whether
    workers override the CLI platform at all, and if so, which platform
    each tier picks. `override: False` — the default — is what makes
    inheritance the actual default behaviour rather than a UI label over a
    copy of the same values; `platform_for_worker` is where that default is
    made real."""
    with _settings_lock:
        return _worker_data(_engine_data(_read_full_settings()))


def write_worker_engine_settings(*, override: bool | None = None,
                                 tiers: dict[str, str] | None = None,
                                 ) -> dict[str, Any]:
    """Merge-write `engine.worker`. `override=None` keeps the stored flag;
    `tiers` merges tier by tier, and a tier mapped to `""` clears that
    tier's override back to inherited."""
    with _settings_lock:
        data = _read_full_settings()
        engine = _engine_data(data)
        current = _worker_data(engine)
        new_tiers = dict(current["tiers"])
        if tiers:
            for tier, platform in tiers.items():
                if tier in WORKER_ENGINE_TIERS:
                    new_tiers[tier] = (platform or "").strip().lower()
        engine["worker"] = {
            "override": bool(override) if override is not None else current["override"],
            "tiers": new_tiers,
        }
        data["engine"] = engine
        import yaml
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        _settings_path().write_text(text, encoding="utf-8")
        return _worker_data(engine)


def platform_for_worker(tier: str) -> tuple[str, str | None]:
    """Which platform a worker at this tier lands on, and — when the
    configured choice can't actually run — the fallback note explaining why
    (exactly the two-tuple shape `_resolve_platform` returns for the main
    session, so the two can never disagree about what "fell back" means).

    Inheritance is the default: with `override` off, or with it on but this
    tier's row left blank, a worker runs on exactly the platform the
    conversation is on right now — not a frozen copy of it, a live read, so
    flipping the CLI engine setting moves un-overridden workers with it.
    Only a tier with its own row set diverges from the brain.
    """
    engine = _engine_data(_read_full_settings())
    main_platform, main_fallback = _resolve_platform(engine)
    worker = _worker_data(engine)
    if not worker["override"]:
        return main_platform, main_fallback
    chosen = worker["tiers"].get(tier) or ""
    if not chosen:
        return main_platform, main_fallback
    if chosen not in REGISTRY:
        return DEFAULT_PLATFORM, (f"worker engine names unknown platform "
                                  f"{chosen!r} for {tier} — falling back to "
                                  f"{DEFAULT_PLATFORM!r}")
    reason = bridge_unavailable_reason(chosen)
    if reason:
        return DEFAULT_PLATFORM, f"{reason} — falling back to {DEFAULT_PLATFORM!r}"
    return chosen, None


def read_engine_settings(*, for_platform: str | None = None) -> dict[str, Any]:
    """Project one platform's rows for existing consumers without sharing them.

    ``for_platform`` reads another registry entry without switching engines.
    Reads do not mutate disk. Any later write persists the legacy migration.
    """
    with _settings_lock:
        engine = _engine_data(_read_full_settings())
        platform = for_platform if for_platform is not None else engine["platform"]
        # Preserve the historical unknown-id fallback and its status message,
        # while resolving only Claude's rows in that case.
        view = _platform_settings(engine, platform if platform in REGISTRY else DEFAULT_PLATFORM)
        view["platform"] = platform
        return view


def write_engine_settings(*, platform: str | None = None,
                          for_platform: str | None = None,
                          rows: dict[str, Any] | None = None,
                          cli_version: str | None = None,
                          mapped_at: float | None = None,
                          overwrite_pinned: bool = False) -> dict[str, Any]:
    """Merge-write the `engine:` key. Any field left `None` keeps its
    stored value. `rows` is merged tier by tier: a pinned row is left
    untouched unless `overwrite_pinned=True` — AG-14's "a pinned row is
    never touched", the property an auto-mapping pass (tasks.md §1.4) and
    an explicit user pin (tasks.md §1.2) need opposite defaults for.

    This writes the file directly — no vault commit. The settings acts
    that expose this to a person (§1.2) are what wrap it in the vault's
    one-commit-per-edit writer, the same as every other settings field.
    """
    with _settings_lock:
        return _write_engine_settings(platform=platform, for_platform=for_platform,
                                      rows=rows, cli_version=cli_version,
                                      mapped_at=mapped_at, overwrite_pinned=overwrite_pinned)


def _write_engine_settings(*, platform, for_platform, rows, cli_version,
                           mapped_at, overwrite_pinned) -> dict[str, Any]:
    data = _read_full_settings()
    engine = _engine_data(data)
    selected = platform if platform is not None else engine["platform"]
    target = for_platform if for_platform is not None else selected
    current = _platform_settings(engine, target)
    new_rows = {tier: dict(row) for tier, row in current["rows"].items()}
    if rows:
        for tier, incoming in rows.items():
            if tier not in ENGINE_ROWS or not isinstance(incoming, dict):
                continue
            existing = new_rows[tier]
            if existing["pinned"] and not overwrite_pinned:
                continue
            new_rows[tier] = {
                "alias": incoming.get("alias", existing["alias"]),
                "pinned": bool(incoming.get("pinned", existing["pinned"])),
                "effort": incoming.get("effort", existing["effort"]) or None,
            }
    engine["platform"] = selected
    engine["platforms"][target] = {
        **(engine["platforms"].get(target) or {}),
        "rows": new_rows,
        "cli_version": cli_version if cli_version is not None else current["cli_version"],
        "mapped_at": mapped_at if mapped_at is not None else current["mapped_at"],
    }
    data["engine"] = engine
    import yaml
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    _settings_path().write_text(text, encoding="utf-8")
    return _platform_settings(engine, target)


def _resolve_platform(engine: dict[str, Any]) -> tuple[str, str | None]:
    """The platform in effect, and — when the stored id isn't registered —
    the fallback message rather than a raise (tasks.md §1.1: "falls back to
    Claude and says so")."""
    platform = engine.get("platform") or DEFAULT_PLATFORM
    if platform in REGISTRY:
        reason = bridge_unavailable_reason(platform)
        if reason is None:
            return platform, None
        return DEFAULT_PLATFORM, f"{reason} — falling back to {DEFAULT_PLATFORM!r}"
    return DEFAULT_PLATFORM, (
        f"engine settings name unknown platform {platform!r} — "
        f"falling back to {DEFAULT_PLATFORM!r}")


def engine_status() -> dict[str, Any]:
    """What `resolve`/`for_worker` are actually using right now: the
    platform in effect and, when the stored platform id isn't registered,
    the fallback message that was applied instead of raising."""
    engine = read_engine_settings()
    platform, fallback = _resolve_platform(engine)
    return {"platform": platform, "fallback": fallback}


def engine_slice_view() -> dict[str, Any]:
    """The Settings slice's `engine` field (tasks.md §1.2): the persisted
    rows reshaped for a screen — each with a `source` a person reads at a
    glance (`default`: nothing stored; `user`: a pinned override; `auto`:
    a stored-but-unpinned row, the auto-mapping fallback of tasks.md §1.4)
    — plus the platform list and the CLI version the mapping was made
    against. The one function the settings pen (seed and every act that
    touches the engine table) and the auto-mapper read this shape through,
    so the `source` rule lives in exactly one place.

    `mapping` is the auto-mapper's last *attempt* —
    `never`/`running`/`ok`/`failed`, with the line the engine page shows.
    It comes from memory rather than the vault on purpose: it is a fact
    about this session's last look at the CLI, not a decision of the
    user's that should outlive the process (tasks.md §1.4).
    """
    from . import agent_models, engine_automap, engine_models
    engine = read_engine_settings()
    platform, fallback = _resolve_platform(engine)
    stored_platform = engine["platform"]
    if platform != stored_platform:
        engine = read_engine_settings(for_platform=platform)
    adapter = REGISTRY[platform]
    effective = _effective_adapter(platform)
    rows: dict[str, Any] = {}
    for tier, row in engine["rows"].items():
        alias = row["alias"]
        source = "default" if not alias else ("user" if row["pinned"] else "auto")
        if tier == CONVERSATION:
            default_model = adapter.roles.get(MAIN)
            default_effort = adapter.effort_for_role(MAIN)
            running = effective.roles.get(MAIN)
        else:
            default_model = adapter.model_for_tier(tier)
            default_effort = adapter.effort_for_tier(tier)
            running = effective.tiers.get(tier)
        rows[tier] = {"alias": alias, "pinned": row["pinned"], "source": source,
                      "default_model": default_model,
                      # The model this row actually runs right now — the
                      # alias, unless the CLI's own list no longer has it,
                      # in which case the recommendation (`missing`).
                      "model": running,
                      "missing": bool(alias) and engine_models.is_missing(platform, alias),
                      # The second axis. `effort` is the override or None;
                      # `default_effort` is what the adapter declares, so the
                      # screen can show the real value either way. Both are
                      # "" for a CLI with no such axis, which is how the row
                      # knows not to draw the control at all.
                      "effort": row["effort"],
                      "default_effort": default_effort}
    from . import cli_discovery
    availability = cli_discovery.snapshot()
    return {
        "platform": platform,
        "stored_platform": stored_platform,
        "fallback": fallback,
        "platforms": list(REGISTRY),
        # What the effort control may offer, per platform — empty where the
        # CLI has no reasoning-effort axis.
        "effort_choices": {name: list(a.effort_choices)
                           for name, a in REGISTRY.items()},
        "platform_reasons": {name: bridge_unavailable_reason(name) for name in REGISTRY},
        "platform_models": {
            name: {"single_model": next(iter(values)) if len(values) == 1 else None,
                   "apex": adapter.tiers.get(APEX)}
            for name, adapter in REGISTRY.items()
            for values in [set(adapter.tiers.values()) | set(adapter.roles.values())]
        },
        # Runtime facts are separate from the registry.  An installed CLI can
        # be signed out; a supported CLI can be absent; neither changes the
        # user's persisted platform decision.
        "availability": [availability[name] if name in availability
                         else _hosted_availability(name) for name in REGISTRY],
        "discovery": cli_discovery.refresh_state(),
        "rows": rows,
        "cli_version": engine["cli_version"],
        "mapped_at": engine["mapped_at"],
        "mapping": engine_automap.last_attempt(),
        "worker": _worker_slice(main_platform=platform),
        # Every model each engine offers, tiered (vori/engine_models.py) —
        # the dropdowns' options. All platforms, not just this one, so a
        # surface choosing per worker or per agent needs nothing new.
        "catalogs": engine_models.views(),
        # Per-agent model overrides (vori/agent_models.py), keyed by agent
        # slug — the Agents page's "Model override" and the per-tier
        # "N agents override this" line both read this.
        "agent_overrides": agent_models.views(),
        # A Settings change the live conversation has not moved onto yet:
        # `{"from": "claude", "to": "codex"}` from the click until the
        # context swap lands (or gives up), else None. In memory, like
        # `mapping`: a fact about this session, not a stored decision.
        "switching": dict(_SWITCHING) if _SWITCHING else None,
        # The last switch that gave up: `{"to", "live", "reason"}`, shown
        # on the Settings page until the next switch starts or it is
        # dismissed. None otherwise.
        "switch_failed": dict(_SWITCH_FAILED) if _SWITCH_FAILED else None,
    }


#: The engine switch in flight, if any (`note_engine_switch`).
_SWITCHING: dict[str, str] = {}


#: The last switch that gave up (`note_engine_switch_failed`).
_SWITCH_FAILED: dict[str, str] = {}

#: Stages of a switch in flight, in order — what the Settings banner says.
SWITCH_STAGES = ("preparing", "handover", "starting", "waiting")


def note_engine_switch(switch: dict[str, str] | None) -> None:
    """The session says a live engine switch is pending (`{"from", "to"}`)
    or is over (None). Read by `engine_slice_view` for the Settings page.
    Starting one clears any earlier failure; the stage starts at
    "preparing"."""
    _SWITCHING.clear()
    if switch:
        _SWITCH_FAILED.clear()
        _SWITCHING.update({"from": str(switch.get("from") or ""),
                           "to": str(switch.get("to") or ""),
                           "stage": SWITCH_STAGES[0]})


def note_engine_switch_stage(stage: str) -> bool:
    """The swap controller moved to a new stage of the switch in flight.
    No-op (False) when no switch is pending or the stage is unchanged;
    otherwise the Settings slice is re-sent."""
    if not _SWITCHING or stage not in SWITCH_STAGES \
            or _SWITCHING.get("stage") == stage:
        return False
    _SWITCHING["stage"] = stage
    try:
        from .state import settingspen
        settingspen.note_engine()
    except Exception:      # noqa: BLE001 — a banner must never break a swap
        pass
    return True


def note_engine_switch_failed(target: str, live: str, reason: str) -> None:
    """A switch gave up; the next switch clears it (the page lets the
    person dismiss it locally)."""
    _SWITCHING.clear()
    _SWITCH_FAILED.clear()
    _SWITCH_FAILED.update({"to": target, "live": live, "reason": reason})


def _worker_slice(*, main_platform: str) -> dict[str, Any]:
    """The Workers tab's own section (the user's revision of tasks.md §1.2):
    inherits the CLI platform above by default, with an optional per-tier
    override — same tiers, same shape as `rows` above, deliberately, so the
    two controls read as one system rather than two screens that happen to
    be near each other.

    `resolved` is what a worker at each tier actually lands on RIGHT NOW —
    read fresh rather than derived client-side, so the screen never has to
    re-implement `platform_for_worker`'s inheritance-plus-fallback chain to
    show it honestly.
    """
    worker = worker_engine_settings()
    resolved = {}
    for tier in WORKER_ENGINE_TIERS:
        plat, fallback = platform_for_worker(tier)
        resolved[tier] = {"platform": plat, "fallback": fallback}
    return {
        "override": worker["override"],
        "tiers": worker["tiers"],
        "resolved": resolved,
        "inherits_from": main_platform,
    }


def _effective_adapter(platform: str | None = None) -> Adapter:
    """The declared adapter for `platform` — the session's own platform when
    none is given — with any stored per-tier alias overlaid — pinned or
    auto-mapped, either way the stored row wins over the adapter's own
    default (resolution order, tasks.md §1.1). Recomputed on every call: the
    engine table is meant to take effect without a restart, and the
    settings file is small.

    `platform` is how a worker's own platform (`platform_for_worker`, or an
    explicit `--engine` at spawn) reaches model/effort resolution without
    ever touching the session-wide setting this reads by default — the seam
    `bridge_for`'s `platform=` param mirrors on the process-construction
    side.
    """
    engine = read_engine_settings()
    session_platform, _fallback = _resolve_platform(engine)
    target = platform or session_platform
    if target not in REGISTRY:
        target = DEFAULT_PLATFORM
    if target != engine["platform"]:
        engine = read_engine_settings(for_platform=target)
    from . import engine_models
    base = REGISTRY[target]
    tiers = dict(base.tiers)
    efforts = dict(base.efforts)
    roles = dict(base.roles)
    # Taken from the declaration BEFORE any tier is overlaid: a role's
    # effort is found by looking its model up among the tiers, so pinning
    # `deep` to another model used to hand the conversation `apex`'s effort.
    role_efforts = {role: base.effort_for_role(role) for role in base.roles}
    changed = False
    for tier, row in engine["rows"].items():
        alias = row.get("alias")
        # A stored model the CLI's own list no longer offers is skipped,
        # not sent: the row falls back to the recommendation and keeps
        # running, and the person is told once (`engine_models
        # .announce_missing`). The pin itself stays stored, so the model
        # coming back puts it straight back in force.
        if alias and engine_models.is_missing(target, alias):
            alias = None
        effort = row.get("effort")
        if tier == CONVERSATION:
            if alias:
                roles[MAIN] = alias
                changed = True
            if effort and base.efforts:
                role_efforts[MAIN] = effort
                changed = True
            continue
        if alias:
            tiers[tier] = alias
            changed = True
        # Only honoured where the adapter has the axis at all — a stale
        # Codex effort left in a Claude row must not invent one.
        if effort and base.efforts:
            efforts[tier] = effort
            changed = True
    # The declared conversation model itself gone from the account's list:
    # run on whatever `deep` resolves to rather than ask for a model the
    # CLI will refuse.
    main = roles.get(MAIN)
    if main and engine_models.is_missing(target, main) and tiers.get(DEEP) \
            and not engine_models.is_missing(target, tiers[DEEP]):
        roles[MAIN] = tiers[DEEP]
        changed = True
    if not changed:
        return base
    return replace(base, tiers=tiers, efforts=efforts, roles=roles,
                   role_efforts=role_efforts)


def platform_unavailable_reason(platform: str) -> str | None:
    """Why `platform` can't run a conversation right now, or None. The
    registry's answer first (no key, no bridge), then what `cli_discovery`
    last saw of the CLI — the two things the Settings engine page shows."""
    reason = bridge_unavailable_reason(platform)
    if reason:
        return reason
    from . import cli_discovery
    row = cli_discovery.snapshot().get(platform)
    if row is None:
        return None
    if row.get("installed") is False:
        return f"{platform} is not installed"
    if row.get("auth") in ("unauthenticated", "signed_out"):
        return f"{platform} is signed out"
    return None


def picker_options() -> list[dict[str, Any]]:
    """Every model a conversation may run on, generated from `REGISTRY`.

    Per platform, one entry per distinct `(model, effort)` among its tier and
    role models, resolved through `_effective_adapter` so a tier alias changed
    in Settings shows here too. Nothing here names a model: a fifth adapter in
    `REGISTRY` appears with no other change. Bare aliases that are no tier's
    or role's model are not listed.

    Each entry: `{platform, tier, tiers, model, effort, roles, available,
    reason}`. `tier` is the cheapest tier the entry serves ("" for a model only
    a role names); `reason` is "" when `available`.
    """
    out: list[dict[str, Any]] = []
    for platform in REGISTRY:
        adapter = _effective_adapter(platform)
        reason = platform_unavailable_reason(platform) or ""
        seen: dict[tuple[str, str], dict[str, Any]] = {}

        def entry(model: str, effort: str) -> dict[str, Any]:
            return seen.setdefault((model, effort), {
                "platform": platform, "tier": "", "tiers": [], "model": model,
                "effort": effort, "roles": [], "available": not reason,
                "reason": reason})

        for tier in TIERS:
            model = adapter.tiers.get(tier)
            if model:
                e = entry(model, adapter.effort_for_tier(tier))
                e["tiers"].append(tier)
        for role in (MAIN, WORKER, SUMMARY):
            if role in adapter.roles:
                e = entry(adapter.roles[role], adapter.effort_for_role(role))
                e["roles"].append(role)
        for e in seen.values():
            e["tier"] = e["tiers"][0] if e["tiers"] else ""
        out.extend(seen.values())
    return out


def find_option(model: str, effort: str | None = None,
                platform: str | None = None) -> dict[str, Any] | None:
    """The picker entry for `model` — on `platform` when given, and at
    `effort` when given (the same model at two efforts is two entries)."""
    for opt in picker_options():
        if opt["model"] != model:
            continue
        if platform and opt["platform"] != platform:
            continue
        if effort is not None and opt["effort"] != effort:
            continue
        return opt
    return None


def resolve(role: str, *, platform: str | None = None) -> str:
    """The model for a role: user override, else the adapter's declaration.

    Never empty and never the CLI's account default — *somebody always
    picked*, which is the whole of decision 0016. `platform` resolves
    against another registry entry's adapter without touching the session's
    own platform setting — see `_effective_adapter`.
    """
    adapter = _effective_adapter(platform)
    if role == JUDGE:
        model = adapter.model_for_tier(JUDGE_TIER)
        if not model:
            raise ValueError(f"adapter {adapter.name!r} declares no "
                             f"{JUDGE_TIER} tier for the judge")
        return model
    override = _OVERRIDES.get(role, lambda: "")()
    if override:
        return adapter.model_for_tier(override) or override
    return adapter.model_for_role(role)


def override_portable(spec: str, platform: str) -> bool:
    """Does a `/model` choice (`CFG.MODEL` and friends) mean something on
    `platform`? A tier name does on every engine. A model id or alias does
    only on the engine that declares it: `resolve` would otherwise hand the
    raw string through (`model_for_tier` returns any `claude-` id as-is on
    every adapter), and an engine switch would start Codex on `opus`."""
    spec = (spec or "").strip()
    if not spec or spec in TIERS:
        return True
    adapter = _effective_adapter(platform)
    if spec in adapter.aliases or spec in adapter.tiers.values() \
            or spec in adapter.roles.values():
        return True
    return platform == CLAUDE.name and spec.startswith("claude-")


def switch_model(role: str, *, platform: str) -> tuple[str, str]:
    """`(model, effort)` for `role` on an engine the conversation is being
    switched to: `resolve`/`resolve_effort` on `platform`, with the
    session's override honoured only where it is portable — otherwise the
    target's own declaration. The engine and the model move together."""
    override = _OVERRIDES.get(role, lambda: "")()
    if override_portable(override, platform):
        return (resolve(role, platform=platform),
                resolve_effort(role, platform=platform))
    adapter = _effective_adapter(platform)
    return adapter.model_for_role(role), adapter.effort_for_role(role)


def resolve_declared(role: str, *, platform: str | None = None) -> str:
    """`resolve` without the session's own override (`CFG.MODEL` and
    friends): what the stored settings alone pick for `role`. How a
    settings change that a `/model` choice is outranking finds out it was
    outranked, rather than appearing to do nothing."""
    return _effective_adapter(platform).model_for_role(role)


def resolve_effort(role: str, *, platform: str | None = None) -> str:
    """`resolve`'s second half: how hard to think, for the same role.

    Resolved through exactly the same chain — user override first, else the
    adapter's declaration — so a `/model deep` moves both axes together and
    they can never disagree about which tier is in effect. `""` means this
    CLI has no such axis and nothing should be sent.
    """
    adapter = _effective_adapter(platform)
    if role == JUDGE:
        return JUDGE_EFFORT.get(adapter.name,
                                adapter.effort_for_tier(JUDGE_TIER))
    override = _OVERRIDES.get(role, lambda: "")()
    if override:
        return adapter.effort_for_tier(override)
    return adapter.effort_for_role(role)


def effort_for(spec: str, *, platform: str | None = None) -> str:
    """`for_worker`'s second half: the effort for a spawn-time spec, against
    `platform`'s adapter when one is named — a worker's platform, not
    necessarily the session's."""
    spec = (spec or "").strip()
    if not spec:
        return resolve_effort(WORKER, platform=platform)
    return _effective_adapter(platform).effort_for_tier(spec)


def for_worker(spec: str, *, platform: str | None = None) -> str:
    """A spawn-time spec — tier, adapter alias, full id, or empty — to a
    model, resolved against `platform`'s adapter when one is named.

    Empty means nobody escalated: the worker role's resolved default on
    that platform.
    """
    spec = (spec or "").strip()
    if not spec:
        return resolve(WORKER, platform=platform)
    return _effective_adapter(platform).model_for_tier(spec) or spec


def tier_for_spec(spec: str, *, platform: str | None = None) -> str:
    """The tier a spawn-time `model` spec resolves to, under `platform`'s
    adapter (the session's, if none is named). An unrecognised spec reads
    as STANDARD — the safest guess, not a raise: this drives which worker
    tier a platform choice is looked up under, and a record with a stale or
    hand-edited `model` must still land somewhere rather than block a spawn.
    """
    spec = (spec or "").strip()
    if not spec:
        spec = resolve(WORKER, platform=platform)
    if spec in TIERS:
        return spec
    adapter = _effective_adapter(platform)
    for tier, name in adapter.tiers.items():
        if name == spec:
            return tier
    return STANDARD


def reports_usage() -> bool:
    """Does the live adapter say how much context it is holding?

    The one caller is the context-swap trigger, which uses the token count
    where there is one and falls back to the stopwatch where there isn't —
    you can always time your own wait, whatever the CLI chooses to tell you.
    """
    return _effective_adapter().reports_usage


def known_spec(spec: str) -> bool:
    """Would `for_worker`/retier treat this as a deliberate choice?"""
    spec = (spec or "").strip()
    return bool(spec) and _effective_adapter().model_for_tier(spec) is not None


def __getattr__(name: str) -> Any:
    """`models.ADAPTER` used to be a frozen module constant; it is now the
    effective adapter for whatever platform the vault's engine settings
    name, computed fresh on each access so the two existing call sites
    (`roles.py`, `workers.py`) that read it directly stay untouched and
    correct without a restart."""
    if name == "ADAPTER":
        return _effective_adapter()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
