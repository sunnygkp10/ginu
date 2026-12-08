"""Session commands as a reachable surface, not a terminal-only one.

The registry itself already existed — `ui.Command` records, one per slash
command, carrying the name, the one-line description and the argument
shape, filled by `UI._register_builtins` and `VoiceSession._register_commands`
through `UI.register`. What it had no notion of was WHO is allowed to run
one, because until now the answer was always "the person at the keyboard".

Two more doors change that: the browser (a command input in vori-web) and
the assistant (`taskctl command`). The person at the keyboard is still the
person, so the browser door is ungated. The assistant is not, so every
command now carries a tier:

  HARMLESS       read-only, status, meters, display-only toggles. The
                 assistant may run these without asking.
  CONSEQUENTIAL  swaps or rebuilds the session, restarts the bridge,
                 changes what is recorded, closes the mic, answers a
                 permission ask, or ends the session. The assistant's
                 attempt parks in the ordinary permission gate and waits
                 for a spoken or typed yes — see `permissions._classify_segment`.

The tier lives HERE and nowhere else, in `TIERS` below, for one reason:
`vori.permissions` has to be able to read it while classifying a `Bash`
call, and it cannot import the session to do that. Descriptions stay at
their `register()` call sites (they are about what the command does, which
is the handler's business); tiers are one table anyone can import.

**Unlisted means CONSEQUENTIAL.** A command added later shows up in the
browser's menu and in `taskctl commands` with no second edit — and until
someone deliberately writes it into the table below, the assistant has to
ask before running it. That is the safe direction to be wrong in.
"""
from __future__ import annotations

from typing import Any

HARMLESS = "harmless"
CONSEQUENTIAL = "consequential"

#: Every command registered anywhere in the program, with the tier the
#: ASSISTANT is held to. The comment on each is the reason, not a restating
#: of the description — a tier without a reason is a tier nobody can argue
#: with later.
TIERS: dict[str, str] = {
    # -- harmless: nothing here survives the next keystroke ----------------
    "help": HARMLESS,            # prints the registry
    "verbose": HARMLESS,         # how much the terminal prints; display only
    "diagnostics": HARMLESS,     # timings in the transcript, on or off
    "show": HARMLESS,            # opens a worker's panel — a view, undone by /hide
    "hide": HARMLESS,            # closes panels; opening them again is one word
    "ui": HARMLESS,              # the display layer, and it has its own `reset`
    "dump": HARMLESS,            # writes ~/.vori/log/panel-<label>.txt and nothing else
    # Starts/stops an audio side-channel only (CORPUS_RETAIN, SESSION_TAP) —
    # never the transcript, notes or logs `/incognito` gates, and incognito
    # always wins over it regardless of which way this is set. Neither
    # restarts nor ends the session.
    "recording": HARMLESS,
    # A guided tour: moves the user's screen between pages, which ADR 0038 allows
    # only for a tour they asked for — so the start itself refuses on the
    # assistant's door unless the turn in flight began with them (see
    # `tours.Tours.start`). Everything else here (next, back, skip, end,
    # status) is undone by one word or one click.
    "tour": HARMLESS,

    # -- consequential: each one costs something to undo -------------------
    # The bridge restarts (--resume carries the conversation, but the
    # process the turn was running on does not survive).
    "model": CONSEQUENTIAL,
    "permission": CONSEQUENTIAL,
    # Rebuilds the conversation from a written handover. The brief's
    # named example, and the reason this tiering exists at all.
    "swap": CONSEQUENTIAL,
    # Replaces the bridge with a genuinely blank one — nothing carried
    # over, not even a handover. The model's own door onto the same
    # behaviour is the dedicated `taskctl conversation fresh` verb, which
    # this table never gates (see `_conversation_verb`); `/new` here is
    # the keyboard/browser door, and it costs undoing a whole
    # conversation's worth of context the way `swap` costs a handover's.
    "new": CONSEQUENTIAL,
    # Writes standing grants. An assistant that can widen its own
    # permissions is not gated at all.
    "permissions": CONSEQUENTIAL,
    # Answers a parked ask. Consent is the user's to give; the assistant
    # may only relay it, and relaying it costs a yes of its own.
    "approve": CONSEQUENTIAL,
    "deny": CONSEQUENTIAL,
    "always": CONSEQUENTIAL,
    # Mute is a one-way door by construction — the mic that would carry
    # "unmute" is the thing that just went deaf (see the /unmute comment in
    # session._register_commands). Assistant-initiated deafness is the
    # worst failure this file can prevent.
    "mute": CONSEQUENTIAL,
    "unmute": CONSEQUENTIAL,
    # Worse than mute: pause is fully deaf, with no wake-word way out at
    # all. The assistant has no legitimate reason
    # to ever put itself there; the entry documents that on purpose.
    "pause": CONSEQUENTIAL,
    "unpause": CONSEQUENTIAL,
    # Holds driving-item news (a finished task, narration) rather than the
    # whole conversation — the mic stays live, so this is a much smaller
    # claim than /pause. Still consequential: it decides what the user does and
    # doesn't hear about, and that is their call, not the assistant's to make
    # for itself unasked.
    "pausereports": CONSEQUENTIAL,
    "resumereports": CONSEQUENTIAL,
    "owner": CONSEQUENTIAL,      # whose voice is acted on at all
    # Plays an audible probe through the speakers and re-derives the
    # barge-in gates from it. A meter, but not a silent one.
    "remeasure": CONSEQUENTIAL,
    "rate": CONSEQUENTIAL,       # persists to disk; the user's voice, their setting
    "volume": CONSEQUENTIAL,     # same shape as rate — persists, the user's setting
    # Raises how many tasks may run at once — more tokens spent from the
    # same budget as this conversation, and more than the user can track past a
    # handful. An assistant that could raise its own spawn ceiling unasked
    # is not gated at all.
    "workercap": CONSEQUENTIAL,
    "remote": CONSEQUENTIAL,     # opens this machine to the network
    # Turning it OFF starts recording a session the user believed was private.
    "incognito": CONSEQUENTIAL,
    # The user is voice-first: in text mode speaking stops creating turns, and
    # nothing announces that it happened.
    "voice": CONSEQUENTIAL,
    "text": CONSEQUENTIAL,
    "quit": CONSEQUENTIAL,       # ends the session
}


def tier_of(name: str) -> str:
    """The tier for a command name. Unknown names are CONSEQUENTIAL."""
    return TIERS.get((name or "").strip().lstrip("/").lower(), CONSEQUENTIAL)


#: How long `taskctl.request()` should wait for a command to answer, for the
#: few that cannot finish inside the default. Seconds, keyed the same way
#: `TIERS` is — the verb declares its own budget beside its own tier, and one
#: blanket number for every verb stops being a lie about hardware.
#:
#: `/remeasure`
#: over the socket once reported a `TimeoutError` on a run that SUCCEEDED. The
#: handler kept going — the client giving up does not cancel it — and the
#: audio came back 75 s after the caller had been told it had failed, while
#: an investigation was reading that timeout as evidence of a wedge.
#:
#: The right number is not a bigger guess. It is the one the session already
#: reasons about for the same span: `CFG.DEVICE_REPROBE_WATCHDOG_PAUSE_S` is
#: 120 s because `_start_aec` goes through the platform selector, which gives
#: the audio candidate `VERIFY_ATTEMPTS` (2) goes at `coreaudio_vpio.start`,
#: each of which is 3 internal attempts of up to 15 s with 2 s and 4 s
#: backoffs. Add the bounded quiet-wait (`DEVICE_REPROBE_MAX_WAIT_MS`), a
#: PortAudio terminate/initialise and a chime played into the room and
#: recorded back, and 180 s is that worst case with room left over. A client
#: that gives up before then is giving up on work that is still running.
TIMEOUTS: dict[str, float] = {
    "remeasure": 180.0,
}

#: What a verb gets when it declares nothing — every verb but the ones above.
#: Unchanged from the single blanket number this replaced, deliberately: the
#: fix is that a verb CAN say it needs longer, not that everything now waits.
DEFAULT_TIMEOUT_S = 15.0


def timeout_of(name: str) -> float:
    """Seconds a caller should wait for this command, before concluding
    anything at all about whether it worked."""
    return TIMEOUTS.get((name or "").strip().lstrip("/").lower(),
                        DEFAULT_TIMEOUT_S)


# -- the registry's own notion of consequence (memory design §2) -------------
#
# `vori.state.registry` commands (memory, storage, work, docs — around forty
# today) are a different population from the session commands in TIERS
# above: every one of them is already reachable ungated from the browser,
# and most of them are reads or corrections the whole memory project exists
# to enable. Declaring the unlisted ones consequential, the way TIERS does,
# would gate the whole Work section — a decision for whoever owns
# Work, not a side effect of this project. So this table is OPT-IN, the
# inverse of TIERS' rule: unlisted means free, not dangerous. It feeds the
# SAME gate `_classify_segment` uses below, and the SAME confirm door
# `state.server._command_adapter` enforces for the browser.

#: Registry commands that change something the user would want a say in.
CONSEQUENTIAL_ACTS: frozenset[str] = frozenset({
    "dreamer.run",     # rewrites memory: merges, supersedes, retires
    "shell.close",     # kills the tmux session — whatever is running in it
                       # (a build, a repl, an unsaved $EDITOR buffer) dies
                       # with no undo; create/rename/group/reorder only
                       # ever touch a row in shells.json, which a person
                       # can undo in a few clicks, so they stay FREE.
})


def act_is_consequential(name: str) -> bool:
    """Is this registry command name one the user should confirm first?"""
    return (name or "") in CONSEQUENTIAL_ACTS


def resolve(ui_obj: Any, name: str) -> str:
    """A typed name through the registry's aliases (`/exit` → `quit`)."""
    name = (name or "").strip().lstrip("/").lower()
    aliases = getattr(ui_obj, "_aliases", {}) or {}
    return aliases.get(name, name)


def listing(ui_obj: Any) -> list[dict]:
    """Every registered command, in registration order, as plain dicts.

    The one shape both new doors render from: the browser's `/` menu and
    `taskctl commands`. Registration order is deliberate — builtins first,
    then the session's — because it is the order `/help` already prints and
    two orderings of the same list is exactly the drift the registry
    exists to prevent.
    """
    out: list[dict] = []
    for cmd in getattr(ui_obj, "commands", {}).values():
        name = getattr(cmd, "name", "")
        if not name:
            continue
        out.append({
            "name": name,
            "what": getattr(cmd, "what", ""),
            "args": getattr(cmd, "args", ""),
            "group": getattr(cmd, "group", "session"),
            "aliases": list(getattr(cmd, "aliases", ()) or ()),
            "tier": getattr(cmd, "tier", "") or tier_of(name),
            # How long a caller should wait for it; the browser bar sizes
            # its own wait from this, or `/remeasure` "times out" at 15 s
            # while still running.
            "timeout_s": timeout_of(name),
        })
    return out


def run(ui_obj: Any, name: str, arg: str = "") -> dict:
    """Run one command and hand back whatever it printed.

    Output capture is a window over `ui.lines`, not a redirect: handlers
    print through `UI.event` like everything else, so the terminal, the
    transcript tap and the browser's conversation slice all still see the
    line at the moment it is written. This only reads the same lines back
    for a caller that has no screen — the ack the browser's command bar
    renders, and the JSON `taskctl command` prints.

    A handler that defers its work (`/model` restarts the bridge at the
    turn boundary) legitimately returns nothing here. Empty output is not
    an error, and this never invents a line to fill the gap.
    A handler that RAISES is reported on the screen channel as well as in
    the return value. Returning it alone was the silent door in the wedge: four
    `/remeasure` calls arrived over this seam, each one died part-way through
    the audio rebuild, and every traceback went into a JSON blob on the
    caller's stdout while the session's own log — the record the next
    investigation actually reads — showed the command starting and nothing
    else. Whether the caller reads its return value is the caller's business;
    whether this session can account for what it ran is not.
    """
    resolved = resolve(ui_obj, name)
    entry = getattr(ui_obj, "commands", {}).get(resolved)
    if entry is None:
        return {"ok": False, "command": resolved,
                "error": f"no such command: /{resolved}"}
    before = _emitted(ui_obj)
    try:
        entry((arg or "").strip())
    except Exception as e:              # noqa: BLE001 — the caller is remote
        detail = f"{e.__class__.__name__}: {e}"
        # Read the handler's own output BEFORE adding a line of our own —
        # `error` already carries the failure, and a caller that sees it in
        # both fields has to work out whether that is one failure or two.
        printed = _since(ui_obj, before)
        try:
            from . import ui as ui_mod
            ui_obj.event("error", f"   /{resolved} failed — {detail}",
                         ui_mod.QUIET)
        except Exception:
            pass                        # reporting a failure must not add one
        return {"ok": False, "command": resolved,
                "tier": tier_of(resolved),
                "error": detail,
                "output": printed}
    return {"ok": True, "command": resolved, "tier": tier_of(resolved),
            "output": _since(ui_obj, before)}


def _emitted(ui_obj: Any) -> int:
    """A monotonic count of lines recorded, so the window survives the
    trim `UI._record` does at 2000 lines — an index into `lines` would
    silently slide."""
    return int(getattr(ui_obj, "emitted", 0))


def _since(ui_obj: Any, before: int) -> list[str]:
    n = _emitted(ui_obj) - before
    if n <= 0:
        return []
    lines = list(getattr(ui_obj, "lines", ()))[-n:]
    return [text.rstrip() for _kind, text in lines if str(text).strip()]


# -- the assistant's spelling, for the permission classifier -------------------
#
# `permissions._classify_segment` sees the assistant's shell call as tokens
# and has to answer "is this a session command, and which one" without
# importing anything that knows what a session is. Kept beside the table it
# is asked about so a rename of the verb cannot leave the classifier
# matching the old one.

_TASKCTL_HEADS = frozenset({"vori.taskctl", "taskctl", "taskctl.py"})


def taskctl_command_name(tokens: list[str]) -> str | None:
    """The command name in `python -m vori.taskctl command <name> ...`.

    `""` for the bare `commands` listing, None when this segment is not a
    session-command invocation at all.
    Deliberately literal — it reads the two tokens immediately after the
    module name and nothing else. An invocation it cannot read is not a
    session command as far as the classifier is concerned, and falls
    through to the ordinary shell rules, which are NOTIFY at best and
    never FREE. Erring that way costs a notification; erring the other way
    would let a spelling this never anticipated run unasked.
    """
    for i, tok in enumerate(tokens):
        if tok.rsplit("/", 1)[-1] in _TASKCTL_HEADS:
            tail = tokens[i + 1:]
            if not tail:
                return None
            # The listing itself reads the registry and changes nothing —
            # free, so the assistant can look a name up without spending
            # an ask on the lookup. Asking about `commands` would teach it
            # to guess names instead, which is the failure this feature
            # exists to end.
            if tail[0] == "commands":
                return ""
            if len(tail) >= 2 and tail[0] == "command":
                return tail[1].lstrip("/").lower()
            return None
    return None


def taskctl_command_args(tokens: list[str]) -> list[str]:
    """The arguments after `taskctl command <name>`, as literally as the
    name is read; [] when there are none or this is not one."""
    for i, tok in enumerate(tokens):
        if tok.rsplit("/", 1)[-1] in _TASKCTL_HEADS:
            tail = tokens[i + 1:]
            if len(tail) >= 2 and tail[0] == "command":
                return tail[2:]
            return []
    return []


#: `python -m vori.taskctl memory <action> ...` → the registry act it
#: reaches. The parallel table to `taskctl_command_name`'s aliasing: the
#: memory verb (vori/session.py `_memory_verb`) dispatches these actions
#: onto exactly these registry commands.
_MEMORY_ACTS: dict[str, str] = {
    "search": "memory.search",
    "read": "memory.note",
    "history": "memory.note.history",
    "remember": "memory.remember",
    "edit": "memory.edit",
    "forget": "memory.forget",
    "confirm": "memory.confirm",
    # Closing a personal thread: a correction, not a rewrite — one note's
    # frontmatter, reversible by saying so again. FREE like forget and
    # confirm. It is here rather than left unmapped because an action this
    # table does not know falls out of the memory branch entirely and is
    # classified by the generic rules, which is the hole the branch was
    # added to close.
    "thread": "memory.thread",
    "reindex": "memory.reindex",
    "dreamer": "dreamer.run",
}


def taskctl_act_name(tokens: list[str]) -> str | None:
    """The registry act reached by `python -m vori.taskctl memory
    <action> ...`. None when this segment is not a `taskctl memory`
    invocation, or names an action this table does not know.

    The parallel of `taskctl_command_name` above, in the same deliberately
    literal shape: it reads the two tokens right after the module name and
    nothing else. Today only `memory dreamer` maps to a name in
    `CONSEQUENTIAL_ACTS`; every other memory action classifies FREE.
    """
    for i, tok in enumerate(tokens):
        if tok.rsplit("/", 1)[-1] in _TASKCTL_HEADS:
            tail = tokens[i + 1:]
            if len(tail) >= 2 and tail[0] == "memory":
                return _MEMORY_ACTS.get(tail[1].lstrip("/").lower())
            return None
    return None
