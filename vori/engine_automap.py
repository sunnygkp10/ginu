"""The engine table's auto-mapping fallback (tasks.md §1.4, design.md §7).

**Auto-mapping is the fallback, not the mechanism** (AG-13). The mechanism
is `models.CLAUDE`'s stable aliases — `haiku`/`sonnet`/`opus`, declared in
code, reviewable, unchanged by model churn. This module exists for the one
case those cannot cover: the platform reports a model or a whole tier vori
has never heard of. Everything below is shaped by that sentence, and two
rules fall straight out of it:

- **A pass only ever writes an alias vori does not already recognise.** If
  the CLI's own answer names `sonnet` for standard, nothing is written:
  the adapter already says that, and storing it would shadow a reviewed
  declaration behind a cached answer. A row is written only when the
  winning model is absent from the adapter's declared aliases — and a row
  written by an earlier pass is *cleared* the moment the adapter covers it
  again. So a fresh vault with a familiar CLI stays entirely `default`
  after a pass, and `source: auto` on the engine page means exactly "vori's
  own vocabulary did not cover this one".
- **A pinned row is never touched** (AG-14), twice over: skipped here, and
  skipped again by `models.write_engine_settings`'s `overwrite_pinned`
  default.

## The three triggers, and the one that is not here

`remap()` takes a reason and refuses anything that is not one of
`REASONS` — there is no zero-argument entry point and no `boot` reason to
pass. The three:

- `platform` — the platform was chosen or changed (`session._set_engine_platform`)
- `version`  — the stored `cli_version` differs from the live one
- `manual`   — the refresh button on the engine page

**Never on a plain restart**, which is a hard requirement and not a
preference.
Nothing in vori's boot path imports this module, and
`scripts/test_engine_automap.py` walks the tree with `ast` and fails if a
call ever appears outside the two act handlers it allowlists.
That is also why the `version` reason is noticed **when a person opens the
engine page**, not at startup. Measured: `claude doctor` reports
auto-updates enabled and this machine on 2.1.261 — the CLI bumps its patch
version on its own, often. A version check at boot would therefore fire a
pass on most restarts, which is the thing the user refused, wearing a different
hat. Opening Settings › Engine is a person asking about the mapping; that
is when it is polite to look.

## What the classifier is fed, and why it is a prose question

`claude` 2.1.261 exposes **no machine-readable model list** (design.md §11
assumption 33, which said nobody had tried):
there is no `models` subcommand in `--help`'s command list, no `--json`
listing flag, `claude doctor` reports install health only, and the
`system:init` event of `--output-format stream-json` enumerates tools,
agents and skills but only the *active* `model`. The one hint that an
internal catalog exists at all is an error string on an unrecognised
model — not an interface.

So the input is the CLI's own answer to a question asked in prose, with
the evidence gathered locally and handed to it: the `--model` lines of its
own `--help` output, plus the aliases the adapter declares. Asked with
`--json-schema`, so the answer comes back schema-shaped rather than as
prose to be regexed. Asked with `--tools ""`, because a classifier has no
business touching this machine.

## Failure is a no-op

If the CLI cannot be asked — not installed, not logged in, timed out,
answered with something unparseable — **nothing is written at all**,
including `cli_version`. Writing the version on a failed pass would eat the
trigger: the next look would believe the mapping was made against this
version and never retry. The previous mapping stands untouched and the
attempt leaves a line on the engine page.

That line lives in memory, not in the vault. It is a fact about this
laptop's last attempt, not a decision the user made — the same boundary
`extensions/update_check.py` draws for its own probe results, and the one
`models.py`'s docstring draws for the engine key itself.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from typing import Any

from . import cli_discovery, engine_models, models, winproc

# The three reasons a pass may run. There is deliberately no fourth, and in
# particular no `boot` — see the module docstring.
PLATFORM = "platform"
VERSION = "version"
MANUAL = "manual"
REASONS = (PLATFORM, VERSION, MANUAL)

_VERSION_TIMEOUT_S = 15
_HELP_TIMEOUT_S = 15
_CLASSIFY_TIMEOUT_S = 240

#: The classifier's answer shape. One row per model: the tier the CLI's own
#: model puts it in (its own word, if it has one we don't), a rank starting
#: at 1 for the cheapest, and the alias itself.
_SCHEMA = json.dumps({
    "type": "object",
    "properties": {
        "tiers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "rank": {"type": "integer"},
                    "model": {"type": "string"},
                },
                "required": ["name", "rank", "model"],
            },
        },
    },
    "required": ["tiers"],
})

_lock = threading.Lock()
_running = False
_attempt: dict[str, Any] = {"state": "never", "note": None, "at": None}


# -- what the page is told ----------------------------------------------------

def last_attempt() -> dict[str, Any]:
    """The last pass's outcome, for the engine page's line:
    `{state: never|running|ok|failed, note, at}`. In memory on purpose —
    a fact about this session's last look, not a stored decision."""
    with _lock:
        return dict(_attempt)


def _note(state: str, note: str | None) -> None:
    global _attempt
    with _lock:
        _attempt = {"state": state, "note": note, "at": time.time()}
    try:
        from .state import settingspen as _sp
        _sp.note_engine()
    except Exception:
        pass                       # no state runtime (tests, headless) — fine


def reset_for_tests() -> None:
    global _attempt, _running
    with _lock:
        _attempt = {"state": "never", "note": None, "at": None}
        _running = False


# -- asking the CLI -----------------------------------------------------------

def _run(args: list[str], timeout: float) -> tuple[int, str]:
    """Ask the CLI of the platform in effect, not always Claude's. The
    mapping is per-platform (§1.1), so the version and the `--help`
    evidence must come from the binary that platform actually runs."""
    binary = models.REGISTRY[models.engine_status()["platform"]].binary
    try:
        proc = subprocess.run([cli_discovery.resolve_binary(binary) or binary, *args],
                              capture_output=True,
                              text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL,
                              creationflags=winproc.creationflags())
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    return proc.returncode, (proc.stdout or "")


def cli_version() -> str:
    """`<cli> --version`, reduced to the version itself. Empty when the CLI
    cannot be run at all — which every caller must read as "don't touch
    anything", never as "no version, so remap"."""
    code, out = _run(["--version"], _VERSION_TIMEOUT_S)
    if code != 0:
        return ""
    match = re.search(r"\d+\.\d+\.\d+(?:[-.\w]*)?", out)
    return match.group(0) if match else out.strip().splitlines()[0][:40]


def _evidence() -> str:
    """What this installed CLI says about models in its own `--help` — the
    only machine-readable thing it offers on the subject. Best effort: an
    empty string still leaves the declared aliases to reason from."""
    code, out = _run(["--help"], _HELP_TIMEOUT_S)
    if code != 0:
        return ""
    lines = [ln.rstrip() for ln in out.splitlines() if "model" in ln.lower()]
    return "\n".join(lines)[:2000]


def _prompt(adapter: models.Adapter, evidence: str) -> str:
    known = ", ".join(sorted(adapter.aliases)) or "(none declared)"
    return f"""Sort this CLI's own models into Ginu's three tiers.

Ginu names three working tiers: `light` (mechanical work — renames, applying
diffs, known test runs), `standard` (normal coding) and `deep` (genuinely
hard: subtle debugging, design).

Here is what this installed version's `--help` says about models:

{evidence or "(nothing — the help output named no models)"}

Aliases Ginu already knows this CLI accepts: {known}

Rules for your answer:
- One entry per model alias this version accepts for `--model`. Use short
  stable aliases, never dated ids.
- `rank` starts at 1 for the cheapest and fastest, and rises with capability
  and cost. No two entries share a rank.
- `name` is the tier. Use `light`, `standard` and `deep` for the three above.
  If this CLI has a tier beyond those — something above `deep`, or below
  `light` — give it the CLI's own word for it rather than forcing it into
  one of the three.
- Answer from what is written above and what you know of this CLI. Run
  nothing, ask nothing.
"""


def _classify(adapter: models.Adapter, evidence: str) -> tuple[list[dict], str | None]:
    """Ask the CLI's own model. Returns `(rows, error)` — one of the two is
    always empty.

    Tried with the standard tier first (the classification is rare, and one
    bad answer silently mis-tiers every worker, so it is not the place to
    save a cent), then once more letting the CLI pick its own model — which
    is the case that matters when the reason we are here at all is that the
    name we hold no longer exists.
    """
    prompt = _prompt(adapter, evidence)
    base = ["-p", prompt, "--output-format", "json", "--json-schema", _SCHEMA,
            "--tools", "", "--permission-mode", "dontAsk"]
    attempts: list[list[str]] = []
    standard = models.for_worker(models.STANDARD)
    if standard:
        attempts.append(["--model", standard, *base])
    attempts.append(list(base))

    last_error = "the CLI could not be asked"
    for args in attempts:
        code, out = _run(args, _CLASSIFY_TIMEOUT_S)
        if code != 0 or not out.strip():
            last_error = (out.strip().splitlines() or ["no output"])[-1][:160] \
                if out.strip() else f"the CLI exited {code}"
            continue
        rows, err = _parse(out)
        if rows:
            return rows, None
        last_error = err or "the CLI's answer had no models in it"
    return [], last_error


def _parse(out: str) -> tuple[list[dict], str | None]:
    """`--output-format json` wraps the answer; `--json-schema` shapes it.
    Both are the CLI's promises, not ours, so every layer is optional and a
    surprise is an error rather than a crash."""
    try:
        envelope = json.loads(out)
    except ValueError:
        return [], "the CLI's output was not JSON"
    if isinstance(envelope, dict):
        body: Any = envelope.get("structured_output") or envelope.get("result")
    else:
        body = envelope
    if isinstance(body, str):
        text = body.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-z]*\n|\n```$", "", text).strip()
        try:
            body = json.loads(text)
        except ValueError:
            return [], "the CLI answered in prose, not JSON"
    if not isinstance(body, dict):
        return [], "the CLI's answer was not an object"
    rows = []
    for raw in body.get("tiers") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip().lower()
        model = str(raw.get("model") or "").strip()
        try:
            rank = int(raw.get("rank"))
        except (TypeError, ValueError):
            continue
        if name and model:
            rows.append({"name": name, "rank": rank, "model": model})
    return rows, None


# -- folding the answer into three rows ---------------------------------------

def fold(rows: list[dict]) -> tuple[dict[str, str], list[dict]]:
    """The classifier's answer → `{tier: model}` for vori's three, plus the
    extras it found and where each went.

    Two rules, both load-bearing:

    - **A tier name vori knows maps to itself.** Anything else — a new tier
      the CLI grew, which must not require shipping a vori update — maps to
      the *nearest* of the three by rank, never dropped, and is reported.
    - **Within a tier, the cheapest claimant wins.** Two models in one tier
      is an ordinary answer (the classifier is judging, not reading a
      table), and picking the cheaper is the same posture as decision
      0016's: nobody silently spends more.
    """
    known = {tier: [] for tier in models.ENGINE_TIERS}
    extras: list[dict] = []
    anchors = {}                   # tier -> the rank a recognised name sat at
    for row in sorted(rows, key=lambda r: r["rank"]):
        if row["name"] in known:
            known[row["name"]].append(row)
            anchors.setdefault(row["name"], row["rank"])
    for row in sorted(rows, key=lambda r: r["rank"]):
        if row["name"] in known:
            continue
        nearest = _nearest(row["rank"], anchors)
        known[nearest].append(row)
        extras.append({"name": row["name"], "model": row["model"],
                       "tier": nearest})
    winners = {tier: sorted(rs, key=lambda r: r["rank"])[0]["model"]
               for tier, rs in known.items() if rs}
    return winners, extras


def _nearest(rank: int, anchors: dict[str, int]) -> str:
    """Where an unrecognised tier belongs on vori's ladder of three.

    Between two recognised tiers it takes the nearer by rank, ties going to
    the cheaper. Above everything recognised — the interesting case, a CLI
    growing a tier above its old top — it takes **one step up the ladder**
    rather than the top anchor itself, so a CLI whose tiers are
    light/standard/ultrathink puts `ultrathink` in `deep` instead of
    crowding into `standard` and being dropped for being dearer. Below
    everything, the mirror. Both steps clamp: vori has three rows and no
    fourth.
    """
    tiers = models.ENGINE_TIERS
    if not anchors:
        return tiers[min(max(rank - 1, 0), len(tiers) - 1)]
    below = {t: r for t, r in anchors.items() if r < rank}
    above = {t: r for t, r in anchors.items() if r > rank}
    if below and not above:
        top = max(below, key=lambda t: below[t])
        return tiers[min(tiers.index(top) + 1, len(tiers) - 1)]
    if above and not below:
        bottom = min(above, key=lambda t: above[t])
        return tiers[max(tiers.index(bottom) - 1, 0)]
    if not below and not above:            # a rank collision: cheapest wins
        return min(anchors, key=lambda t: tiers.index(t))
    return min(anchors, key=lambda tier: (abs(anchors[tier] - rank),
                                          tiers.index(tier)))


# -- the pass -----------------------------------------------------------------

def remap(reason: str, *, force: bool = False) -> dict[str, Any]:
    """One mapping pass, synchronously. `reason` must be one of `REASONS`;
    anything else raises, which is what keeps a later "just call it at
    boot" from compiling into a working feature.

    `force` is for the manual refresh: it skips the up-to-date check so the
    button does something even when nothing changed.
    """
    if reason not in REASONS:
        raise ValueError(
            f"unknown auto-mapping reason {reason!r} — must be one of "
            f"{', '.join(REASONS)}. Auto-mapping runs on exactly those "
            "three events and never on a plain restart (tasks.md §1.4).")

    stored = models.read_engine_settings()
    reason_unavailable = models.bridge_unavailable_reason(stored["platform"])
    if reason_unavailable:
        _note("failed", reason_unavailable)
        return last_attempt()
    live = cli_version()
    if not live:
        _note("failed", "couldn't ask the CLI for its version — the previous "
                        "mapping stands, untouched")
        return last_attempt()
    if reason == VERSION and not force and live == stored["cli_version"]:
        # The whole point of the version trigger: same version, no pass, no
        # model call. This is the branch a restart would land in if anyone
        # ever wired one here.
        return last_attempt()

    _note("running", None)
    platform, _fallback = models._resolve_platform(stored)   # noqa: SLF001
    adapter = models.REGISTRY[platform]
    listed = None
    if adapter.lister in engine_models.LISTERS:
        # The CLI lists its own models: read the list, ask no model.
        cat = engine_models.refresh(platform)
        if cat.error or not cat.authoritative:
            _note("failed", f"{cat.error or 'the CLI listed no models'} — the "
                            "previous mapping stands, untouched")
            return last_attempt()
        winners, extras = from_catalog(adapter, cat), []
        listed = len(cat.models)
    else:
        evidence = _evidence()
        rows, error = _classify(adapter, evidence)
        if not error:
            rows = _validated(rows, adapter, evidence)
            if not rows:
                error = "every model it named was one this CLI doesn't show"
        if error:
            _note("failed", f"couldn't map against the CLI ({error}) — the "
                            "previous mapping stands, untouched")
            return last_attempt()
        winners, extras = fold(rows)
    new_rows, changed = _apply(adapter, stored, winners)
    try:
        # One write, so a pass is all-or-nothing on disk — and
        # `overwrite_pinned` left at its default is the second of the two
        # guards on a pinned row.
        models.write_engine_settings(for_platform=platform, rows=new_rows, cli_version=live,
                                     mapped_at=time.time())
    except OSError as exc:
        _note("failed", f"couldn't write the mapping ({exc}) — the previous "
                        "mapping stands, untouched")
        return last_attempt()
    summary = _summary(changed, extras)
    if listed is not None:
        summary = f"the CLI lists {listed} models; {summary}"
    _note("ok", summary)
    return last_attempt()


def from_catalog(adapter: models.Adapter, cat) -> dict[str, str]:
    """The recommendation per tier from a CLI's own list: the declared
    model while the list still has it, else the first listed model the
    adapter's families put in that tier (the CLI's order — newest first).
    A tier the list has nothing for is left out, so its row stands."""
    winners: dict[str, str] = {}
    for tier in models.ENGINE_TIERS:
        declared = adapter.tiers.get(tier)
        if declared and cat.has(declared):
            winners[tier] = declared
            continue
        for m in cat.models:
            if m.tier == tier:
                winners[tier] = m.id
                break
    return winners


def _validated(rows: list[dict], adapter: models.Adapter, evidence: str) -> list[dict]:
    """The classifier's answer, minus every model name it may have made up.

    Asking a model what models exist is the last resort for exactly this
    reason — it will name plausible models that do not exist. A name
    survives only if the adapter already declares it or the CLI's own
    `--help` text contains it as a whole word."""
    known = set(engine_models.registry_catalog(adapter.name).ids()) | set(adapter.aliases)
    kept = []
    for row in rows:
        model = row["model"]
        if model in known or re.search(rf"(?<![\w.-]){re.escape(model)}(?![\w.-])", evidence):
            kept.append(row)
    return kept


def _apply(adapter: models.Adapter, stored: dict,
           winners: dict[str, str]) -> tuple[dict[str, dict], list[str]]:
    """Write only what vori's own vocabulary does not already cover, and
    only into rows nobody pinned. Returns the rows to write and the tiers
    that actually moved."""
    new_rows: dict[str, dict] = {}
    changed: list[str] = []
    for tier, model in winners.items():
        row = stored["rows"][tier]
        if row["pinned"]:
            continue                       # AG-14, and again in the writer
        recognised = model in adapter.aliases or model == adapter.tiers.get(tier)
        desired = None if recognised else model
        if desired == row["alias"]:
            continue
        new_rows[tier] = {"alias": desired, "pinned": False}
        changed.append(f"{tier} → {desired}" if desired
                       else f"{tier} back to its default")
    return new_rows, changed


def _summary(changed: list[str], extras: list[dict]) -> str | None:
    parts = []
    if changed:
        parts.append("mapped " + ", ".join(changed))
    else:
        parts.append("nothing to change — Ginu's own aliases still cover "
                     "every tier")
    for extra in extras:
        parts.append(f"the CLI also reports a {extra['name']!r} tier "
                     f"({extra['model']}) — folded into {extra['tier']}")
    return "; ".join(parts)


def remap_async(reason: str) -> tuple[bool, str]:
    """Start a pass on its own thread. Acts run on the connection's reader
    thread and a pass takes tens of seconds, so the door hands off and the
    page watches `mapping.state` instead of holding a socket open."""
    global _running
    if reason not in REASONS:
        raise ValueError(f"unknown auto-mapping reason {reason!r}")
    with _lock:
        if _running:
            return False, "a mapping pass is already running"
        _running = True

    def run():
        global _running
        try:
            remap(reason, force=(reason == MANUAL))
        except Exception as exc:                        # never kill the thread
            _note("failed", f"the mapping pass raised {exc!r} — the previous "
                            "mapping stands, untouched")
        finally:
            with _lock:
                _running = False

    threading.Thread(target=run, name="engine-automap", daemon=True).start()
    if reason == VERSION:
        return True, "checking whether the CLI has moved on"
    return True, "mapping against the CLI now — this takes a moment"


def is_running() -> bool:
    with _lock:
        return _running
