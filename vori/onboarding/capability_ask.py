"""The just-in-time ask: "To do this I need to install …, OK?" (tool-readiness
brief §4, task 5).

**The model decides the need; the harness decides the ask.** The model
reads one prompt line naming what is missing on this machine and, when a
request needs one of those, runs

    python -m vori.taskctl capability ensure <id> [--again]

where `<id>` is any manifest capability (`browse`) or installable tool
(`codex`, `node`). Everything said to the user, and everything run, is built
here from the manifest and fresh detection — never from model text.

Consent rides the existing spoken permission flow, in one of two ways:

- **The gate saw the call** (a worker, or the main session in `vori`
  permission mode). `permissions._classify_segment` asks `decision_for`,
  which returns an `ASK`/`session` decision whose `obj` is the manifest
  sentence ("install Node.js, then Playwright's own Chromium for browsing,
  a download of unknown size"). The parked Bash call is spoken as "Quick
  check — may I …?" by `_on_main_permission_ask` (main) or surfaces as the
  worker's parked ask. A yes leaves a one-shot approval here
  (`note_answer`) that the verb spends; a no answers the tool call with
  `deny_message` — the manifest `fallback` — and is remembered.
- **The gate never saw it** (the main session's default
  `bypassPermissions` mode runs Bash unasked). The verb finds no approval
  and asks through the same main-session flow itself (`Session.
  _ask_capability`, a local park on the main gate): same sentence, same
  yes/no/`/approve`/`/deny`, same phone path. So consent never depends on
  which permission mode the session happens to be in.
**A "no" is not re-asked** until the user asks for it themselves (the model passes
`--again`, which only re-opens the question — it still has to be answered
yes) or presses Re-check (`clear_refusals`). In-process: a restart forgets
it, which costs at most one repeat question.

On yes the verb runs the task-3 installer chain with progress into
`session.onboarding.install`, then tells the model the tools load on the
next turn. Restarting the CLI and replaying the request is task 6.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import capabilities

#: How long a gate yes waits for its taskctl call to arrive. The two are
#: one tool call apart — milliseconds — so this only bounds a yes whose
#: call never came (the CLI died in between).
APPROVAL_TTL_S = 120.0

#: How long the verb waits for a spoken answer when it has to ask itself.
#: Matches taskctl's own budget for this verb; past it the ask is withdrawn
#: and read as "no answer", never as a yes.
ASK_TIMEOUT_S = 1800.0

_lock = threading.Lock()
_refused: dict[str, float] = {}
_approved: dict[str, float] = {}
_line_cache: dict[tuple, tuple[float, str]] = {}
_LINE_TTL_S = 30.0


# ── what the model typed ─────────────────────────────────────────────────

def parse_tokens(tokens: list[str]) -> tuple[str, str, bool] | None:
    """`(action, id, again)` for `… taskctl capability <action> <id>
    [--again]`; None when this segment is not a `capability` call at all.
    Literal in the same way `commands.taskctl_command_name` is."""
    from ..commands import _TASKCTL_HEADS
    for i, tok in enumerate(tokens):
        if tok.rsplit("/", 1)[-1] in _TASKCTL_HEADS:
            tail = tokens[i + 1:]
            if not tail or tail[0] != "capability":
                return None
            rest = tail[1:]
            again = "--again" in rest
            words = [t for t in rest if not t.startswith("--")]
            action = words[0] if words else ""
            target = words[1] if len(words) > 1 else ""
            return action, target, again
    return None


# ── what the id names ────────────────────────────────────────────────────

def _manifest(manifest: capabilities.Manifest | None) -> capabilities.Manifest:
    return manifest or capabilities.default()


def subject(target: str, manifest: capabilities.Manifest | None = None) -> dict | None:
    """How to talk about `target`: `{"spoken", "fallback", "capability"}`.
    None for an id the manifest does not know, or a tool vori never
    installs (detect-only). A tool id that is also a capability (`node`)
    speaks with the capability's words."""
    m = _manifest(manifest)
    cap = next((c for c in m.capabilities if c.id == target), None)
    tool = next((t for t in m.tools if t.id == target), None)
    if tool is not None and tool.detect_only:
        tool = None
    if cap is None and tool is None:
        return None
    if cap is not None:
        return {"spoken": cap.spoken, "fallback": cap.fallback, "capability": cap}
    # A bare tool: borrow the fallback of an optional capability that is
    # exactly this tool, if one exists; otherwise there is nothing to offer.
    owner = next((c for c in m.capabilities if c.optional and c.needs == (tool.id,)), None)
    return {"spoken": tool.ask_text or tool.label,
            "fallback": owner.fallback if owner else "", "capability": owner}


def known_ids(manifest: capabilities.Manifest | None = None) -> list[str]:
    m = _manifest(manifest)
    ids = [c.id for c in m.capabilities if c.needs]
    ids += [t.id for t in m.tools if not t.detect_only and t.id not in ids]
    return ids


# ── what is missing ──────────────────────────────────────────────────────

def launchable(detector: capabilities.Detector,
               manifest: capabilities.Manifest | None = None,
               platform: str | None = None) -> capabilities.Detector:
    """`detector`, except an MCP server counts as present when vori can
    launch it itself — its own `needs` are here — because then vori's MCP
    file carries it (`mcp_config.servers`). Without this, browsing would
    read "missing" forever on any box whose user scope has no
    `playwright` server, which is every box vori sets up itself."""
    m = _manifest(manifest)
    key = platform or capabilities.platform_key()

    def answer(tool_id: str, probe: capabilities.Probe) -> bool:
        if detector(tool_id, probe):
            return True
        if probe.kind != "mcp-present":
            return False
        tool = m.tool(tool_id)
        return all(isinstance(m.evaluate_tool(dep, detector, key), capabilities.Ready)
                   for dep in tool.needs)
    return answer


def _real_detector() -> capabilities.Detector:
    from .capability_detect import RealDetector
    return RealDetector()


def ready(target: str, detector: capabilities.Detector | None = None, *,
          manifest: capabilities.Manifest | None = None,
          platform: str | None = None) -> bool:
    m = _manifest(manifest)
    key = platform or capabilities.platform_key()
    det = launchable(detector or _real_detector(), m, key)
    if any(c.id == target for c in m.capabilities):
        return isinstance(m.evaluate(target, det, key), capabilities.Ready)
    return isinstance(m.evaluate_tool(target, det, key), capabilities.Ready)


def missing(engine: str, detector: capabilities.Detector | None = None, *,
            manifest: capabilities.Manifest | None = None,
            platform: str | None = None) -> list[capabilities.Capability]:
    """The capabilities worth naming in the prompt: offered just in time,
    usable on `engine`, and not ready here."""
    m = _manifest(manifest)
    key = platform or capabilities.platform_key()
    offer = [c for c in m.capabilities if c.offer_just_in_time and c.usable_on(engine)]
    if not offer:
        return []
    det = launchable(detector or _real_detector(), m, key)
    return [c for c in offer
            if not isinstance(m.evaluate(c.id, det, key), capabilities.Ready)]


def prompt_line(engine: str, python_bin: str, *,
                detector: capabilities.Detector | None = None,
                manifest: capabilities.Manifest | None = None,
                platform: str | None = None) -> str:
    """The one system-prompt line, or "" when nothing is missing — a ready
    machine pays zero tokens for this feature. Never raises: a failure here
    reads as "nothing to say", so a spawn always goes ahead."""
    # Detection is ~100 ms of real probing and every spawn and resume asks;
    # the default-detector answer is reused for a short while. Injected
    # detectors (tests, callers with their own view) are never cached.
    cacheable = detector is None and manifest is None and platform is None
    key = (engine, python_bin, _real_detector, capabilities.platform_key)
    if cacheable:
        with _lock:
            hit = _line_cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < _LINE_TTL_S:
            return hit[1]
    try:
        gone = missing(engine, detector, manifest=manifest, platform=platform)
    except Exception:       # noqa: BLE001 — never block a spawn on detection
        return ""
    line = _line_for(gone, python_bin)
    if cacheable:
        with _lock:
            _line_cache[key] = (time.monotonic(), line)
    return line


def _line_for(gone: list, python_bin: str) -> str:
    if not gone:
        return ""
    names = ", ".join(f"{c.spoken} (`{c.id}`)" for c in gone)
    return (f"\n\nNot installed on this machine: {names}. If a request needs "
            f"one, first run `{python_bin} -m vori.taskctl capability ensure "
            f"<id>` with a 600000 ms Bash timeout — it asks the user and installs; "
            f"never install these any other way.\n")


# ── the sentence ─────────────────────────────────────────────────────────

def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _what(target: str, plans: tuple, m: capabilities.Manifest) -> str:
    """`Node.js, then Playwright's own Chromium for browsing`."""
    tools = [m.tool(p.id) for p in plans]
    first = [t for t in tools if any(t.id in o.needs for o in tools if o.id != t.id)]
    rest = [t for t in tools if t not in first]
    phrase = lambda ts: _join([t.ask_text or t.label for t in ts])  # noqa: E731
    what = f"{phrase(first)}, then {phrase(rest)}" if first and rest else phrase(tools)
    cap = next((c for c in m.capabilities if c.id == target), None)
    if cap is not None and target not in {t.id for t in tools}:
        what += f" for {cap.spoken}"
    return what


def _size(plans: tuple, m: capabilities.Manifest) -> str:
    sizes = [m.tool(p.id).size_mb for p in plans]
    if any(s is None for s in sizes):
        return "a download of unknown size"
    return (f"about {int(round(sum(sizes)))} MB"
            + (" in total" if len(sizes) > 1 else ""))


def ask_object(target: str, plans: tuple, manifest: capabilities.Manifest | None = None) -> str:
    """The `Decision.obj` for installing `plans` (an installer chain), said
    after "may I": `install Node.js, then Playwright's own Chromium for
    browsing, about 230 MB in total`. Every word is from the manifest:
    `ask_text` per step, the capability's `spoken` word, `size_mb` summed —
    and one unknown size makes the whole thing "a download of unknown size",
    never a partial figure. Steps another step needs go first ("…, then")."""
    m = _manifest(manifest)
    return f"install {_what(target, plans, m)}, {_size(plans, m)}"


# ── the messages the model sees ──────────────────────────────────────────

def _cmd(target: str) -> str:
    return f"python -m vori.taskctl capability ensure {target} --again"


def deny_message(target: str, *, earlier: bool = False,
                 manifest: capabilities.Manifest | None = None) -> str:
    """What the model reads when the user said no: the manifest `fallback` as the
    thing to offer instead, and the rule about not asking again."""
    subj = subject(target, manifest) or {"spoken": target, "fallback": ""}
    head = (f"The user already said no to installing {subj['spoken']}."
            if earlier else f"The user said no to installing {subj['spoken']}.")
    offer = (f" Tell the user what you can do instead: {subj['fallback']}."
             if subj["fallback"] else " Carry on without it.")
    return (head + offer + " Don't ask again unless the user asks for it themselves; "
            f"then run `{_cmd(target)}`.")


# ── refusals and approvals ───────────────────────────────────────────────

def refuse(target: str) -> None:
    with _lock:
        _refused[target] = time.time()
        _approved.pop(target, None)


def refused(target: str) -> bool:
    with _lock:
        return target in _refused


def clear_refusals(target: str | None = None) -> None:
    """Re-check (or an explicit "yes, install it after all") lifts a no."""
    with _lock:
        if target is None:
            _refused.clear()
        else:
            _refused.pop(target, None)


def approve(target: str) -> None:
    with _lock:
        _approved[target] = time.time()


def take_approval(target: str) -> bool:
    """Spend a gate yes for `target`, once. A stale one is discarded."""
    with _lock:
        at = _approved.pop(target, None)
    return at is not None and time.time() - at <= APPROVAL_TTL_S


def note_answer(target: str, allow: bool, *, answered: bool, local: bool) -> None:
    """The gate resolved a capability ask. A yes through the gate becomes
    an approval for the verb (a local ask's yes goes straight back to the
    waiting verb, so it leaves none). A no the user actually gave is remembered;
    a deny nobody gave ("the user moved on", a mode change) is not a refusal."""
    if allow:
        if not local:
            approve(target)
    elif answered:
        refuse(target)


# ── the gate's half ──────────────────────────────────────────────────────

def decision_for(target: str, again: bool = False):
    """The gate's decision for `capability ensure <target>`: an `ASK` of
    class `session` (never grantable — no "always yes" for installing
    software) with the manifest sentence, or None when there is nothing to
    ask — unknown id, already ready, refused and not re-opened, or no
    automatic install here. None classifies FREE, and the verb answers
    those itself; it still asks through the main session if it then finds
    something to install, so FREE never means unconsented."""
    from .. import permissions
    from . import installer
    if not target or subject(target) is None:
        return None
    if refused(target) and not again:
        return None
    if ready(target):
        return None
    chain = installer.plan_chain(target)
    if chain is None or chain.blocked or not chain.plans:
        return None
    return permissions.Decision(permissions.ASK, "session",
                                ask_object(target, chain.plans), False,
                                capability=target)


# ── the verb ─────────────────────────────────────────────────────────────

def ensure(session: Any, req: dict, *,
           ask: Callable[[Any], tuple[bool, str]] | None = None,
           install: Callable[..., tuple[bool, str]] | None = None,
           detector: capabilities.Detector | None = None) -> dict:
    """`capability ensure <id> [--again]`, the session side. Blocks until
    the install ends (or the user answers no). `ask(decision) -> (allow, msg)`
    and `install(session, target, chain) -> (ok, why)` are seams; they
    default to the session's spoken ask and `install_acts.run_install`."""
    from .. import permissions
    from . import install_acts, installer
    action = str(req.get("action") or "")
    target = str(req.get("id") or "")
    again = bool(req.get("again"))
    if action != "ensure" or not target:
        return {"ok": False, "error": "capability wants: ensure <id> [--again]"}
    subj = subject(target)
    if subj is None:
        return {"ok": False, "error": f"no capability or tool called {target!r}; "
                                      f"known: {', '.join(known_ids())}"}
    spoken, fallback = subj["spoken"], subj["fallback"]
    offer = f" What you can do meanwhile: {fallback}." if fallback else ""
    if refused(target) and not again:
        return {"ok": False, "error": deny_message(target, earlier=True)}
    if again:
        clear_refusals(target)
    if ready(target, detector):
        take_approval(target)
        return {"ok": True, "status": "ready",
                "detail": f"{spoken} is already installed here — go ahead."}
    chain = installer.plan_chain(target)
    if chain is None:
        return {"ok": False, "error": f"{target} is a choice, not one install — name the tool"}
    if chain.blocked:
        take_approval(target)
        return {"ok": False, "error": f"I can't install {spoken} on this machine by "
                                      f"myself: {chain.blocked}. Tell the user that.{offer}"}
    if not chain.plans:
        return {"ok": True, "status": "ready",
                "detail": f"{spoken} is already installed here — go ahead."}
    if getattr(session, "_onboarding_installing", False):
        return {"ok": False, "error": "another install is running — try again "
                                      "when it finishes"}
    obj = ask_object(target, chain.plans)
    if not take_approval(target):
        decision = permissions.Decision(permissions.ASK, "session", obj, False,
                                        tool="Bash", capability=target)
        allow, msg = (ask or session._ask_capability)(decision)
        if not allow:
            return {"ok": False, "error": msg or deny_message(target)}
    ok, why = (install or install_acts.run_install)(session, target, chain)
    with _lock:
        _line_cache.clear()          # what is missing just changed
    what = _what(target, chain.plans, capabilities.default())
    if not ok:
        return {"ok": False, "error": f"couldn't install {what}: {why}. Tell the user "
                                      f"plainly, in one line.{offer}"}
    last = chain.plans[-1]
    if last.visible:
        return {"ok": True, "status": "installing",
                "detail": f"{last.label or last.id} is installing in its own window. "
                          "Tell the user to finish it there; it is picked up on the next "
                          "Re-check."}
    return {"ok": True, "status": "installed",
            "detail": f"Installed {what}; the tools load on the next turn — "
                      "finish this turn by telling the user so."}
