"""The slices, as shapes with rules.

Field marks carry the two laws every slice must obey:

- ``redact=True`` — never serialized: not into snapshots, not into relay
  frames, not into server payloads. Remote pairing credentials and lease
  ids live only in memory (spec rulings 3 and §6.3).
- ``clock="mono"`` — a `clock.now()` value, meaningless across a restart;
  excluded from serialization the same way. Anything persisted must be
  ``clock="wall"``.

`to_json` applies both laws mechanically; `from_json` tolerates unknown
keys (old snapshots load forever) and defaults missing ones (new fields
cost nothing). Nested structures stay plain dicts/lists — the fixtures in
`vori/state/fixtures.py` are the worked examples of each shape, and the
tests hold them to it.

SCHEMA_VERSION bumps only on a change an old reader would misread, not on
additive fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields as dc_fields
from typing import Any

SCHEMA_VERSION = 1


def sfield(default: Any = None, *, redact: bool = False, clock: str = "wall",
           factory: Any = None) -> Any:
    md = {"redact": redact, "clock": clock}
    if factory is not None:
        return field(default_factory=factory, metadata=md)
    return field(default=default, metadata=md)


def to_json(obj: Any) -> dict:
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    for f in dc_fields(obj):
        if f.metadata.get("redact") or f.metadata.get("clock") == "mono":
            continue
        out[f.name] = getattr(obj, f.name)
    return out


def from_json(cls: type, data: dict) -> Any:
    known = {f.name for f in dc_fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class SessionSlice:
    mode: str = sfield("normal")               # normal | incognito | walking
    mic_attention: str = sfield("voice")       # voice | text (named-only)
    incognito: bool = sfield(False)
    activity: str = sfield("listening")        # listening|hearing|thinking|tool|speaking|muted|paused
    activity_detail: str = sfield("")
    transport: str = sfield("local")           # local | remote
    remote: dict = sfield(factory=lambda: {"state": "off", "capability": "",
                                           "remaining_s": 0,
                                           "relay_health": {"state": "unchecked",
                                                             "reason": None}})
    started_at: float = sfield(0.0)            # wall
    duration_s: int = sfield(0)
    model: str = sfield("")
    permission_mode: str = sfield("")
    cpu_pct: float = sfield(0.0)
    mem_pct: float = sfield(0.0)
    # GPU utilisation, macOS only (vori/gpu_util.py). None = unreadable here
    # (other OS, read failure): the overview hides the row. Additive.
    gpu_pct: float | None = sfield(None)
    speaker_muted: bool = sfield(False)        # R1: the real output gate
    # The mic gate, as a fact rather than something to infer (mutefix).
    # state/micflag gave the mic its own door and published nothing for it:
    # `mic_attention` names the MODE, not whether the mic is open, so a mic
    # reopened for dictation inside text mode — and the phone's tap that
    # reopened it — were invisible to every client. True means ordinary speech
    # does NOT become a turn right now, whatever the mode. Additive: a client
    # that predates it derives the old way.
    mic_muted: bool = sfield(False)
    # Who closed the mic or the speaker. "" when
    # neither is shut, "user" when the user did (a button, a key, a command, their
    # own boot flag — anything not provably automatic), "auto" when the
    # system did (the absence park). Clients make a sound ONLY for "auto":
    # a mute the user chose is silent, always.
    mute_by: str = sfield("")
    # Bumped once per automatic-mute episode when the user's voice has gone on
    # for MUTED_SPEECH_NUDGE_S into it; the phone plays one nudge per bump.
    muted_speech_nudge: int = sfield(0)
    # 2: the manual pause, its own fact beside
    # mic_attention and speaker_muted — never derived from either, pushed
    # by its own `pause_changed` update. `paused_since` is wall time, for
    # the elapsed string beside the button.
    paused: bool = sfield(False)
    paused_since: float = sfield(0.0)
    # storage spec §13: {head, schema, status: ok|recovered|needs_attention,
    # last_commit_at}. Empty until a vault-backed session populates it.
    # status: unavailable + error is a deliberate addition (memory §4/step
    # 13): the boot lock or another failure means there is no vault this
    # session, and the screen must say why rather than fall back silently.
    vault: dict = sfield(factory=dict)
    # {status: unavailable, error} from `_publish_ears_unavailable` when no
    # working input device loaded — same shape and reason as `vault` above.
    # Empty when the mic loaded, or on a deliberate no-ears/text session.
    ears: dict = sfield(factory=dict)
    # {status: unavailable, error} from `_publish_voice_unavailable` when no
    # TTS backend loaded — `ears`'s sibling, for the output leg. Empty when
    # the mouth loaded; typing and reading replies still work either way.
    mouth: dict = sfield(factory=dict)
    # {status: unavailable, error} from `_publish_brain_unavailable` when the
    # engine CLI (claude/codex/...) never came up — `ears`/`mouth`'s third
    # sibling (graceful-failure audit G1): a missing brain used to take the
    # whole session down with it; now it degrades the same way a missing
    # microphone or speaker does. Empty once the bridge is alive.
    # {status: reconnecting, held: N} while turns are parked behind a bridge
    # restart, {status: down, held: N} after 30 min of failed retries
    # (zombiefix).
    brain: dict = sfield(factory=dict)
    # {input: "dead", workers: [...]} when a message went unanswered for 10 s
    # and an input worker thread turned out to be gone (zombiefix) — so a
    # client can show a banner, not just the echo.
    health: dict = sfield(factory=dict)
    # True from boot until the first door opens the
    # session (Start, a typed message, the wake word); the written greeting
    # the landing page paints, {heading, body}, read from disk at start
    landing: bool = sfield(False)
    greeting: dict = sfield(factory=lambda: {"heading": "", "body": ""})
    # guided tours (vori/tours.py): the one
    # tour slot the browser's engine adopts — {active, id, nonce, step,
    # seq, seen, first_run_declined, offer}. Additive; empty until a
    # session publishes it.
    tour: dict = sfield(factory=dict)
    # recorded explainer (htmlpad design 14.3, vori/pages/player.py): {id,
    # version, state, reason, i, t0, t, duration, chapter, seq}. Empty until
    # a recording is loaded; published on a change of state or sentence.
    player: dict = sfield(factory=dict)
    pairing: dict = sfield(factory=dict, redact=True)   # never serialized
    # browser-audio design.md §3.3, Step 4a: additive per
    # frontend-must-tolerate-old-backend. `backend` is "native" — always,
    # now: the local-desktop browser backend was rejected
    # (decision 0036) and `VoiceSession._audio_fact()` no longer has a
    # second branch to answer from. The browser variant of this dict is
    # still legal here so an older Python on the same machine, or a client
    # built against the removed backend, still parses; `client` is "ready"
    # and `engine` "unknown" on the one path there is.
    audio: dict = sfield(factory=lambda: {
        "backend": "native", "client": "none",
        "posture": "unknown", "engine": "unknown"})
    # onboarding design §1.4. `step` is the one question the page asks —
    # which screen am I on — answered from the first-run record:
    # "gate" | "prereqs" | "engine" | "import" | "finish", and "" once the
    # first run is over, which is when the page renders home. Additive,
    # and read guarded: an older page ignores it and shows home as today.
    onboarding: dict = sfield(factory=lambda: {
        "step": "", "steps": {}, "prereqs": [], "clis": [], "engine": "",
        "agreement": {"version": "", "accepted_at": ""},
        "scan": {"state": "idle", "groups": [], "roots": []},
        "import": {"state": "idle", "done": 0, "total": 0, "errors": []}})
    # app-owns-session step 1 / D7: socket-ready and voice-ready are two
    # different moments. The socket gates the app; this gates the Start
    # button's loader. True at once under `no_ears`.
    models_ready: bool = sfield(False)
    # Weight downloads (ON-9), filled by `vori/inference/weights.py`.
    # Named here rather than in that module so platform-independence can
    # replace the fetcher's body without the screen changing.
    weights: dict = sfield(factory=lambda: {
        "stage": "idle", "file": "", "done": 0, "total": 0, "eta_s": 0,
        "total_bytes": 0, "error": ""})


#: `ConversationSlice.lines` bound (`_state_conv_event`, session.py).
CONVERSATION_LINE_BOUND = 200

#: `MachineChannelSlice.lines` bound — a work burst is denser than dialogue,
#: hence wider than the conversation's (`machine-channel.md` §4.2).
MACHINE_CHANNEL_LINE_BOUND = 300


@dataclass
class ConversationSlice:
    lines: list = sfield(factory=list)         # [{kind, text, markdown?, at?, seq?}], bounded by writer
    pending: list = sfield(factory=list)       # sentences queued to speak
    speaking: dict = sfield(factory=dict)      # {text, cues, spoken_chars, n, marks?} — htmlpad §4.4: n = sentence serial; marks = [[s, anchor id]…], only when any
    partial: str = sfield("")                  # live transcript-in-progress
    turn_active: bool = sfield(False)
    turn_tools: list = sfield(factory=list)
    turn_count: int = sfield(0)
    # resume design §7.5 (T5): shape only, snapshot-safe — no words, so the
    # `_CONTENT_FIELDS` exclusion below stays unchanged. {id, started_at,
    # resumed_at|0, previous: {id, started_at, ended_at, ended_how}|null}.
    conversation: dict = sfield(factory=dict)


#: `IdeSlice` per-tab `lines` bound (`WorkerPool._ide_publish`).
IDE_LINE_BOUND = 200


@dataclass
class IdeSlice:
    """The VS Code chat tabs (design §12, T13). One entry per open tab, keyed
    by the tab's id — the record label, minted once and never reused
    (decision 0035). A closed tab leaves the map; its CLI transcript and
    `sessions` rows stay where they were.

    Each entry: {id, label, folder, title, status, connected, touching[],
    model, opened_at(wall), lines[]}. `lines` is the tab's own bounded
    conversation — `{kind, text, at?, path?, line?}` — never the main
    `ConversationSlice`, because nothing a tab says enters the main
    conversation. `touching` is the paths its current turn has written.

    `models` is the picker (`models.picker_options()`, design §3.5): every
    model vori supports, `{platform, tier, tiers, model, effort, roles,
    available, reason}`. A client renders it and holds no model names."""
    tabs: dict = sfield(factory=dict)
    models: list = sfield(factory=list)


@dataclass
class MachineChannelSlice:
    """The ops-log channel (`machine-channel.md` §4.2) — vori's account of
    its own work, kept apart from `ConversationSlice` so a work burst never
    buries the exchange. Named `MachineChannelSlice` rather than the more
    obvious `MachineSlice` because that name is already `MachineSlice`
    below — device/hardware state (input/output device, AEC health), a
    different `machine` entirely. Claimed under the `machine_channel` pen
    (D3, `session.py:start`) — the SLICES key can't be `machine` for the
    same reason the class isn't."""
    lines: list = sfield(factory=list)         # [{kind, text}], bounded by writer
    # A4 (machine-channel.md §4.2): the wall time of the newest entry the
    # model has *fetched*, so a client can draw "new since vori last
    # looked". 0 until the first fetch. Only `ack` (A6) moves it — this
    # field is otherwise inert.
    cursor: float = sfield(0.0)
    # A4: the wall time of the open pause marker, or 0 when not paused.
    # Mirrors `session._pause_started_at`, itself read from and written to
    # the pause sentinel (`pause.py`) at the same instant — not a second
    # source of truth, just this slice's copy of the one that exists.
    pause_at: float = sfield(0.0)


@dataclass
class AgentsSlice:
    # label -> record; mirrors TaskRecord plus pid/base_branch/base_commit
    # and a bounded tail excerpt (the full tail rides STREAM events).
    agents: dict = sfield(factory=dict)
    # state/29: the one agent panel `show` most recently put in front of
    # the user — {} or {agent, opened_at(wall)}. Single-slot, mirroring
    # ReviewSlice.active and the browser's own single scratchpad surface.
    scratchpad: dict = sfield(factory=dict)


@dataclass
class AgentsLiveSlice:
    """Home's projection of `agents` (option 1): the same `_record_view` rows,
    only those Home draws — a lane spawned, running or blocked, or an open VS
    Code tab (`is_live_view` below). A handful on a normal day where `agents`
    holds four hundred, so Home is drawn from a few KB over a relay instead of
    waiting out the whole registry. Written by the `workers` pen in the same
    save handler as `agents`, so the two cannot disagree about a record's liveness."""
    agents: dict = sfield(factory=dict)


#: `AgentsLiveSlice`'s membership, from the two things Home reads off
#: `agents` (vori-web `components/Orbital.tsx`): `ringOf` draws a record
#: spawned, running or blocked, and the VS Code dock reads an OPEN tab's
#: `updated_at` (the same open states `workers.py` seeds the `ide` slice
#: with). Strings, not `tasks` constants: this module is imported by
#: clients that never load the task store.
LIVE_RING_STATUSES = frozenset({"spawned", "running", "blocked"})
OPEN_TAB_STATUSES = frozenset({"queued", "spawned", "running", "blocked",
                               "idle", "parked"})


def is_live_view(view: dict) -> bool:
    """Does this `_record_view` row belong in `agents_live`? Exactly what
    Home draws: a lane on the ring, or a VS Code tab still open on the
    dock (`kind` `ide`, which the ring itself never draws)."""
    if view.get("kind") == "ide":
        return view.get("status") in OPEN_TAB_STATUSES
    return view.get("status") in LIVE_RING_STATUSES


@dataclass
class AgentsNewsSlice:
    """The bell's projection of `agents`: only lanes blocked on a person, cut to the
    fields `deriveBlocked` reads (vori-web `taskNews.ts`). Lets a
    remote phone feed the bell without holding the whole registry. Written
    by the `workers` pen in the same save as `agents`."""
    agents: dict = sfield(factory=dict)


#: What `AgentsNewsSlice` keeps of a `_record_view` row — exactly the fields
#: the bell derivations read, and nothing else.
NEWS_FIELDS = ("label", "run_id", "spawned_at", "title", "status",
               "terminal_at", "updated_at", "seen_at", "closed_at",
               "needs_you", "question", "blocked_since", "follow_up")


def news_view(view: dict) -> dict | None:
    """The slim `agents_news` row for a `_record_view` row, or None when the
    bell is not owed anything for it. Only a lane stopped on a question is:
    a finished, failed or cancelled lane reaches the bell as an attention
    item someone raised, never as a record (4.7)."""
    if view.get("needs_you") is not True or view.get("status") != "blocked":
        return None
    return {k: view[k] for k in NEWS_FIELDS if k in view}


@dataclass
class AttentionSlice:
    queue: list = sfield(factory=list)         # [{text, source, priority, tag, ref,
                                               #   queued_at(wall), expires_at(wall)|None}]
    awaiting_answer: bool = sfield(False)
    pending_consent: dict = sfield(factory=dict)  # {label, obj} or {}
    pacing: dict = sfield(factory=lambda: {"gap_s": 0.0, "nudge_gap_s": 0.0,
                                           "unanswered": 0, "muted": False,
                                           "silent_until": 0.0})
    # 7: everything the user owes, already ranked and
    # in one shape whether stored (vori/attention.py) or adapted from a live
    # gate (vori/attention_live.py). The browser is handed the verdict and
    # never re-derives it. Rows: see `AttentionRow` in vori-types.
    items: list = sfield(factory=list)
    # §4.4 / D6: what Ginu closed for the user in the last 24 hours, newest first,
    # so they can audit it. Rows: `ClosedForYou` in vori-types.
    closed_for_you: list = sfield(factory=list)


@dataclass
class PermissionsSlice:
    pending: list = sfield(factory=list)       # [{agent, action_class, obj,
                                               #   irreversible, asked_at(wall),
                                               #   tool_input, tool, can_always,
                                               #   tool_label, server,
                                               #   can_always_server,
                                               #   origin?, fallback? (an
                                               #   `ide:<tab>` ask: false =
                                               #   waiting in VS Code),
                                               #   restorable: false}]
    standing_grants: list = sfield(factory=list)   # action classes
    server_grants: list = sfield(factory=list)     # whole MCP servers
    tool_grants: list = sfield(factory=list)       # single tools ("always allow")
    grant_origins: dict = sfield(factory=dict)     # `<tier>:<name>` -> `ide:<tab>` | `app`
    mode: str = sfield("")
    # permission modes: the last 100
    # showable decisions (newest last; `free` rows stay in the file), the
    # serious list, per-engine availability of each mode, the main engine,
    # and each mode's label and one-line description.
    recent: list = sfield(factory=list)
    serious: list = sfield(factory=list)
    modes: dict = sfield(factory=dict)             # {engine: {mode: {available, reason}}}
    engine: str = sfield("")
    mode_labels: dict = sfield(factory=dict)
    mode_descriptions: dict = sfield(factory=dict)


@dataclass
class ReviewSlice:
    active: dict = sfield(factory=dict)        # {} or {id, agent, files, selection,
                                               #   base_version, opened_at(wall)}
    lease_paths: list = sfield(factory=list)   # what is locked, visible
    lease_id: str = sfield("", redact=True)    # never in prompts or payloads
    # reviewdefer: parked reviews (vori/review_queue.py is the durable
    # source; this is that file mirrored for the browser). [{key, kind:
    # "review-pending", label, display, target, deferred_at(wall)}] — the
    # scratchpad's chip row reads ONLY this field, never AttentionSlice.
    pending: list = sfield(factory=list)


@dataclass
class MemoryMetaSlice:
    files: list = sfield(factory=list)         # [{name, kind, lines, updated_at(wall),
                                               #   provenance}] — the old flat-file
                                               # index; stays until the tab reads
                                               # the vault queries (memory spec §9.6)
    incognito: bool = sfield(False)
    # §9.6 — the vault-backed shape. Nothing here is unbounded: counts
    # are numbers, dreamer.recent caps at 20.
    counts: dict = sfield(factory=dict)        # {about-me, products, projects{slug:n},
                                               #   conventions, decisions}
    assumptions_unconfirmed: int = sfield(0)
    unreconciled: int = sfield(0)
    embedding: dict = sfield(factory=dict)     # {model, status, count}
    last_write: dict = sfield(factory=dict)    # {at, actor, reason, path}
    dreamer: dict = sfield(factory=dict)       # {status, current, scheduled, recent[≤20]}


@dataclass
class SettingsSlice:
    voice: str = sfield("af_heart")
    speed: dict = sfield(factory=lambda: {"current": 1.2, "default": 1.2,
                                          "min": 0.7, "max": 1.6, "step": 0.1})
    volume: dict = sfield(factory=lambda: {"current": 1.0, "default": 1.0,
                                           "min": 0.2, "max": 2.0, "step": 0.1})
    tone: str = sfield("warm")                 # warm | professional | eager (R5)
    verbosity: str = sfield("normal")
    diagnostics: bool = sfield(False)
    ui: dict = sfield(factory=lambda: {"components": False, "panels": True})
    keyboard: list = sfield(factory=list)      # [{keys, action, advertised}]
    # Settings > Shortcuts: what the person changed from the defaults, by
    # action id and platform (vori/keybindings.py). `dropped` lists stored ids
    # that no longer resolve — reported, never applied to something else.
    keybindings: dict = sfield(factory=lambda: {"version": 1, "overrides": {}, "dropped": []})
    model: str = sfield("")
    worker_model: str = sfield("")
    adaptive: dict = sfield(factory=lambda: {"eagerness": 0.8,
                                             "eagerness_offset": 0.0,
                                             "eagerness_bar": 0.8,
                                             "pause_floor_ms": 0.0,
                                             "pause_floor_prior_ms": 0.0})
    # how many tasks may run at once (workercap) — CFG.WORKER_CAP/_DEFAULT/
    # _MAX, seeded here so the settings screen and `/workercap` never guess
    # the bounds
    worker_cap: dict = sfield(factory=lambda: {
        "current": 4, "default": 4, "min": 1, "max": 20,
    })
    # which of these the user *asked for* vs vori *learned* — load-bearing
    # distinction (rate.py vs rhythm.py); static classification, not state
    provenance: dict = sfield(factory=lambda: {
        "voice": "instructable", "speed": "instructable", "volume": "instructable",
        "tone": "instructable",
        "worker_cap": "instructable",
        # `adaptive.eagerness` used to be labelled adaptive and was not —
        # settingspen.py's own docstring called it out as "a field that
        # isn't", sharing a dict with one that is. Design §2.12.4 splits it
        # rather than papering over it: the centre is the number the user sets and
        # nothing else writes, the offset is the number vori learned, and
        # the two carry opposite labels because they mean opposite things.
        "adaptive.eagerness": "instructable",
        "adaptive.eagerness_offset": "adaptive",
        "adaptive.pause_floor_ms": "adaptive",
    })
    # the web scratchpad's own idle-close (padclose §2) — CFG.SCRATCHPAD_*,
    # seeded so the balance is tunable without a frontend rebuild
    scratchpad: dict = sfield(factory=lambda: {
        "autoclose": False,
        "idle_floor_s": 60, "idle_per_chars": 400, "idle_per_chars_s": 1,
        "idle_ceiling_s": 120, "countdown_s": 15,
    })
    # the engine table (tasks.md §1.2, design.md §7) — which platform is
    # active, its per-tier rows (alias, pin state, and `source`: default |
    # auto | user), the platforms a person could switch to, and the CLI
    # version the mapping was made against. Seeded from `models.py`'s
    # vault-backed engine settings (settingspen._seed), not guessed here —
    # an empty vault resolves to every row `default`, unpinned.
    # `mapping` is the auto-mapper's last attempt (tasks.md §1.4):
    # never | running | ok | failed, with the line the page shows. In
    # memory, not the vault — it describes this session's last look at the
    # CLI, and a failed pass writes nothing at all.
    engine: dict = sfield(factory=lambda: {
        "platform": "claude", "platforms": ["claude"], "availability": [],
        "rows": {
            "light": {"alias": None, "pinned": False, "source": "default"},
            "standard": {"alias": None, "pinned": False, "source": "default"},
            "deep": {"alias": None, "pinned": False, "source": "default"},
        },
        "cli_version": "", "mapped_at": None,
        "mapping": {"state": "never", "note": None, "at": None},
    })
    # ON-5, onboarding design §12.2 — the basic-usage reporting choice as
    # the user last made it, seeded from the machine-local first-run
    # record (never the vault: it is a fact about this installation).
    # `decided_at` is when it was answered at the gate; the record also
    # keeps a `changed_at` for later flips, which the screen does not need.
    # Additive: an older page ignores it. `enabled` reads False until the
    # gate has been answered, because no report may precede the
    # disclosure.
    # Owner detection — the
    # session's `_owner_view()`, pushed whole by settingspen.note_owner.
    # Seeded "nothing known yet": inactive, no print, nothing running.
    owner: dict = sfield(factory=lambda: {
        "available": False, "active": False, "protecting": False,
        "preference": "default", "env_override": None, "guest_open": False,
        "can_record": False, "record_blocker": None,
        "print": {"status": "none", "recorded_at": None, "samples": 0},
        "enrolment": None, "notice": None,
    })
    reporting: dict = sfield(factory=lambda: {
        "enabled": False, "disclosure_version": "", "decided_at": ""})
    # The theme choice, one per install (vori/appearance.py): a palette id,
    # 'system', or 'system:<family>'; None = nothing stored yet. Additive:
    # an older backend omits the key and the page keeps its local choice.
    appearance: dict = sfield(factory=lambda: {"theme": None})


@dataclass
class ProfileSlice:
    fields: list = sfield(factory=list)        # [{key, value, learned}]
    # Additive: older servers omit this. Derived from state/usage.json at
    # boot; rows are [{session, started_ms, ended_ms, turns}].
    usage: list = sfield(factory=list)
    # Additive: the profile-ask register as Settings shows it,
    # {mode: on|later|never, deferred_until}. Older servers omit it.
    ask: dict = sfield(factory=dict)


@dataclass
class ProjectsSlice:
    """The Work section: products and
    projects as the screen renders them — computed from the vault on
    every write, never stored. Rows carry one fact each (D16); a project
    carries its four stage states (D3) and its task counts (D5)."""
    products: list = sfield(factory=list)      # [{slug, name, description, status,
                                               #   artifacts[{kind, identity, promise, path}],
                                               #   build_test, guidelines, projects_open,
                                               #   projects[slug], learned{decisions,
                                               #   conventions, total}, updated_at(wall)}]
    projects: list = sfield(factory=list)      # [{slug, name, product, status, problem,
                                               #   stage, stage_label, stages{research…tasks:
                                               #   {exists, state, fact, updated_at}},
                                               #   tasks{open, done, board_open,
                                               #   rows[{n, title, done, heading, line_from,
                                               #   line_to, board}]},
                                               #   learned{…}, updated_at(wall)}]
    active: str = sfield("")                   # D10: this machine's active project slug
    streams: list = sfield(factory=list)       # [{slug, name, kind, project, state,
                                               #   done, remaining, unresolved}] — derived
                                               #   fresh from vori/streams.py `all()` on
                                               #   every read, never stored; done/remaining
                                               #   blank (None) for kind:loose, and
                                               #   unresolved=True rather than a guessed
                                               #   count when a kind:project stream's
                                               #   project slug doesn't resolve


@dataclass
class StreamsSlice:
    """`ProjectsSlice.streams`, on its own (option 1): the register Home draws
    above the instrument, ~18 KB where the whole Work tree is ~230 KB. Same
    rows, same writer (`work`), written in the same sync; `projects.streams` stays for a
    client that predates this slice."""
    streams: list = sfield(factory=list)


@dataclass
class ShellsSlice:
    """A projection of `~/.vori/shells.json` plus what tmux says is true
    right now (design.md §4): `cmd`, `activity_at` and the live half of
    `status` come from `list-sessions`, refreshed on change and on a slow
    poll; the rest comes from the registry file. Claimed once by
    `ShellManager` — the single-writer rule the registry's own docstring
    names."""
    shells: list = sfield(factory=list)  # [{id, name, group, cwd, cmd, status,
                                         #   attached_by, activity_at,
                                         #   last_input_at, cols, rows, sort_key}]
    groups: list = sfield(factory=list)  # [{id, name, kind, path, sort_key}]
    tmux: dict = sfield(factory=dict)    # {present, version, hint} — preflight (§6)


@dataclass
class MachineSlice:
    input_device: str = sfield("")
    output_device: str = sfield("")
    device_pair: str = sfield("")
    coupled: bool = sfield(False)
    audio_health: dict = sfield(factory=lambda: {"watchdog": "ok", "aec": ""})
    wakelock_reasons: list = sfield(factory=list)
    # The microphone permission, as a state with a path out of it (onboarding
    # design §7.2). Additive; the page reads it guarded.
    #
    # `audio_health` already carries "browser: mic-denied" — but that is a
    # diagnosis written for a log, and a person who has denied the microphone
    # needs a named state and a button, not a string to interpret. Onboarding
    # adds no new detection: today the session fills this from the page's own
    # report and nothing else. `undetermined` and `no_prompt` are the two
    # states only an OS query can distinguish, and that query is
    # platform-independence's `MicPermission.state()`; the shape is fixed here
    # so that project fills it rather than redesigning it.
    #
    # state: unknown | granted | denied | undetermined | no_prompt
    mic_permission: dict = sfield(
        factory=lambda: {"state": "unknown", "hint": ""})
    # platform-independence T1.9, design §2.10. One row per inference role
    # (stt, tts, vad, turn, addressing, fingerprint, embedding), from
    # `vori/inference/report.py`'s `Report.roles_as_dict()`. Additive per
    # the old-backend rule: an older backend never sends this key at all,
    # so the Machine panel and Settings must read it guarded rather than
    # assume the key exists.
    roles: dict = sfield(factory=dict)
    # Every OS service (platform-independence T2.10, design §2.10/§2.11),
    # from `vori/inference/report.py`'s `Report.services` — keyed by
    # `platform.services.SERVICES`'s eight names, audio included. Same
    # additive contract as `roles` above: an older backend never sends
    # this key at all.
    services: dict = sfield(factory=dict)
    # T3.7, design §2.9's last paragraph — `vori/inference/tier.py`'s
    # `TierState.as_dict()`, or `{}` before a decision has ever been
    # persisted (a fresh VORI_HOME, or an older backend that predates this
    # row). Additive, same rule as `roles` above: read it guarded.
    model_tier: dict = sfield(factory=dict)
    # Settings › Voice › Audio devices — `vori/audio_devices.py`'s `rows()`:
    # `{enabled, rows: [...]}` read off the existing coupling cache, or `{}`
    # before the session has published once (an older backend never sends
    # this key). Read it guarded.
    audio_devices: dict = sfield(factory=dict)
    # Settings › Voice › Devices picker — `audio_choice.slice_body()`: the
    # device lists, the stored pick, what is in use and why, `switching`,
    # `blocked` and `audio_home`. `{}` before the session publishes once and
    # from an older backend. Read it guarded.
    audio_choice: dict = sfield(factory=dict)
    # The echo re-check offer (`machinepen.note_echo_recheck`): `{state:
    # "asking" | "checking", pair}` while one is open, None otherwise.
    echo_recheck: dict | None = sfield(None)


@dataclass
class ExtensionsSlice:
    """Extensions' definitions (Extensions design §2.9). Changes only when
    the vault changes.

    Split from `ext_activity` by **volatility, not by area**: the relay
    pushes the whole slice body on any change to it
    (`vori/state/relay.py:37-43`), so one slice holding both the definitions
    and a trigger's countdown would re-broadcast every agent, skill,
    workflow and surface row three times per fire.

    Every list/dict is present and empty until the area that owns it lands.
    Rows are envelope plus display fields and **never a body** — a body is a
    query. `vori/extensions/__init__.py` composes this from each area's
    `view()`; no area writes here directly.
    """
    agents: list = sfield(factory=list)        # Agents owns
    skills: list = sfield(factory=list)        # Skills owns
    triggers: list = sfield(factory=list)      # Triggers owns — definition fields only
    integrations: list = sfield(factory=list)  # Integrations owns
    workflows: list = sfield(factory=list)     # Workflows owns — definition fields only
    surfaces: list = sfield(factory=list)      # Surfaces owns
    # {entries, in_prompt, budget_chars, used_chars, dropped}
    vocabulary: dict = sfield(factory=dict)
    packs: list = sfield(factory=list)         # installed pack receipts
    counts: dict = sfield(factory=dict)        # {agent: n, …, index_chars: n}
    # {auto_update, auto_migrate, check_interval_s, check_on_startup,
    #  last_check_at, next_check_at, updatable, modified, schema_version,
    #  unmigrated}
    policy: dict = sfield(factory=dict)


@dataclass
class ExtActivitySlice:
    """Everything in Extensions that changes without a human doing anything
    (design §2.9) — the half that fires on its own, kept apart so a trigger
    countdown never re-broadcasts the definitions above."""
    # [{slug, status, next_due_at, last_fired_at, last_outcome, last_error,
    #   consecutive_errors, current_interval_s,
    #   spent_outcome, spent_at, spent_detail}]   # spent_*: `at` one-shots only
    triggers: list = sfield(factory=list)
    runs: list = sfield(factory=list)          # live + suspended runs only, never history
    awaiting: dict = sfield(factory=dict)      # the at-most-one checkpoint in front of the user
    pending_install: dict = sfield(factory=dict)  # the at-most-one install plan awaiting answers
    probing: list = sfield(factory=list)       # integration slugs being probed right now
    # a runtime fact — the dispatcher started — not a "hooks are configured" fact
    hooks_wired: bool = sfield(False)


@dataclass
class UpdatesSlice:
    """Whether a newer vori exists, and how far along taking it we are
    (updates-and-distribution design §4.1).

    The whole slice is derived from one static JSON object fetched once a
    day (`vori/updates/check.py`) plus two local facts — the dismissal in
    `~/.vori/local.json` and the setting in the vault. Nothing here is
    ever spoken: the chip and the settings group read it, and that is the
    entire indication (§4.2).
    """
    current: str = sfield("")              # vori.__version__
    latest: str = sfield("")               # manifest `latest`; "" when never fetched
    available: bool = sfield(False)        # SemVer(latest) > SemVer(current)
    notes: str = sfield("")                # markdown for `latest`
    pub_date: str = sfield("")             # RFC 3339
    size: int = sfield(0)                  # update artefact bytes, for "fetch 806 MB?"
    min_os: str = sfield("")
    checked_at: str | None = sfield(None)  # last *successful* check, ISO-8601
    # Set ONLY by a user-initiated check (§2.5). A background check that
    # fails leaves this exactly as it was — FR-5's silence is about the
    # check nobody asked for, not about the button they just pressed.
    check_error: str | None = sfield(None)
    dismissed: str = sfield("")            # version dismissed, mirrored from local.json
    auto_update: bool = sfield(False)      # mirrored from the vault setting
    stage: str = sfield("idle")            # idle | fetching | ready | failed
    stage_error: str | None = sfield(None)


@dataclass
class NoticesSlice:
    """What the operator has asked every install to be told
    (service-notice plan). One small static JSON file fetched at launch and
    every half hour (`vori/notices/check.py`), validated in Python, plus the
    ids this install has acknowledged from `~/.vori/local.json`.

    `items` are notices live at the last fetch — the client drops one the
    moment its `ends` passes, since the next fetch can be half an hour off.
    Never spoken, never in the transcript: the Attention panel and, for
    `outage`, a thin banner are the whole indication.
    """
    items: list[dict] = sfield(factory=list)       # {id, severity, title, body, starts, ends, url?}
    dismissed: list[str] = sfield(factory=list)    # acknowledged ids, oldest first
    checked_at: str | None = sfield(None)          # last *successful* fetch, ISO-8601


@dataclass
class AccountSlice:
    """Whether this Mac is signed in, whether vori's backend answered, and
    the doors it signed in through (identity design §5 item 1).

    The pushed copy of `account.status`'s answer and nothing else: the query
    is the reading, this is what tells a row that is already open that the
    reading moved. `vori-web/src/connection/query.ts` maps an `account` patch
    back to the `account.status` family — a sign-in finished in the browser
    is exactly the case `staleTime` cannot cover, and §2.2's poll resolving is
    the push.

    `reachable` starts true because *unknown is not unreachable*: §5's third
    state is a claim about a host, and a question nobody has asked is not
    evidence for it. Only a probe that actually failed moves this to false.
    `doors` is this Mac's own record of the sign-ins that happened here —
    §9.1 publishes no route that would let the app's credential read the
    backend's link.
    """
    signed_in: bool = sfield(False)
    reachable: bool = sfield(True)
    doors: list = sfield(factory=list)     # [{door: str, email: str | null}]
    # Both `None` until a sign-in gives them; once given, kept even if a
    # later sign-in's provider is silent about it (account.py's `_write_link`
    # is where that's enforced, the Apple trap, avatar brief).
    name: str | None = sfield(None)
    picture: str | None = sfield(None)


@dataclass
class AvatarSlice:
    """The avatar picker's choice, pushed so an open Profile screen or the
    nav rail's dot re-reads the moment it changes (avatar brief).

    The photo itself is deliberately NOT here: this slice patches the
    relay and gets snapshotted to disk like every other, and a fifty-line
    metadata dataclass is the wrong place for a few hundred KB of base64.
    `avatar.status` (the query, not this push) is where the picker's `<img>`
    actually gets its bytes — the push only says "the choice moved, go
    re-read it," same division of labour `account`'s `picture` URL and
    `AccountRow`'s doors already draw between query and slice.
    """
    choice: str | None = sfield(None)      # "preset" | "custom" | None
    preset_id: str | None = sfield(None)


SLICES: dict[str, type] = {
    "session": SessionSlice,
    "conversation": ConversationSlice,
    "agents": AgentsSlice,
    "agents_live": AgentsLiveSlice,
    "agents_news": AgentsNewsSlice,
    "ide": IdeSlice,
    "attention": AttentionSlice,
    "permissions": PermissionsSlice,
    "review": ReviewSlice,
    "memory_meta": MemoryMetaSlice,
    "settings": SettingsSlice,
    "profile": ProfileSlice,
    "machine": MachineSlice,
    "machine_channel": MachineChannelSlice,
    "projects": ProjectsSlice,
    "streams": StreamsSlice,
    "shells": ShellsSlice,
    "extensions": ExtensionsSlice,
    "ext_activity": ExtActivitySlice,
    "updates": UpdatesSlice,
    "notices": NoticesSlice,
    "account": AccountSlice,
    "avatar": AvatarSlice,
}
