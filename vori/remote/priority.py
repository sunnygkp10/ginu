"""The Mac's one table of what a declared `view` means for tiering
(remote-state-transport design §5.2, build L4).

The client declares what it is showing — `{"type": "view", "surface":
"agents", "entity": "pi-t17", "visible": true}` — rather than the Mac
trying to know which slices each screen renders and keep that in step as
the UI changes. `surface` is the fixed vocabulary of `App.tsx`'s route
table (`vori-web/src/app/App.tsx`, the `section` a path resolves to):
`home, agents, tasks, work, memory, extensions, shell, settings,
gate`. This module names, for each surface, which tier-2 slices belong to
it — the one piece of UI knowledge the sender needs, and the one place
it is allowed to drift (a stale row costs a slice a tier, not
correctness).

`tier_for` is `PeerSender`'s only caller: given a slice name and the
connection's current view (or None, before any `view` has arrived), it
answers 1 (always live, unconditional on what is shown), 2 (the declared
view's own slices) or 3 (everything else, paced and starvation-guarded —
see `PeerSender._select_bulk_item`). Tier 0 (urgent patches, `hello`,
`pong` …) and the `ctl`-channel lossy streams are decided elsewhere
(`sender.CONTROL_TYPES`/`LOSSY_STREAMS`) — this module only ever answers
for the two tiers that depend on the view, plus which slices ride the
live lane ahead of all of them (`LIVE_SLICES`).
"""

from __future__ import annotations

#: Small, screen-independent state every surface shows something of: the
#: face and mute state, the typed/spoken transcript, the attention queue.
#: None of these wait on a `view` ever arriving — a phone that has not
#: declared one yet (a proto-2 client, or one that has not gotten around
#: to it) still gets these promptly.
TIER1_SLICES = frozenset({"session", "conversation", "attention", "permissions",
                          "notices"})

#: The live lane (phone UI lag, fix F1): the slices whose
#: diffs never queue behind bulk at all. `session` draws the mic, speaker
#: and pause icons and `conversation` carries the transcript and partial
#: words — the two things a person is watching while they talk. Their
#: diffs skip the window and the bucket (`PeerSender._drain_live`) and
#: drain before any bulk item, promoted or not. A subset of TIER1_SLICES
#: on purpose: anything that falls back to bulk still ranks tier 1.
LIVE_SLICES = frozenset({"session", "conversation"})

#: design §5.2's table, `state-push-priority-design.md`'s
#: `SURFACE_SLICES` plus `ext_activity`, `account` and `avatar` (added
#: after re-reading the settings and extensions screens). Not
#: lint-enforced: read this beside `vori-web/src/app/App.tsx`'s route
#: table when either changes.
SURFACE_SLICES: dict[str, tuple[str, ...]] = {
    # Home draws two live agent records and the streams register, not the
    # 419-record `agents` slice or the whole Work tree: `agents_live` and
    # `streams` are the projections it renders from. The full slices ride
    # SURFACE_BACKGROUND.
    "home": ("machine_channel", "agents_live", "streams"),
    "agents": ("agents",),
    "tasks": ("agents",),
    "work": ("projects",),
    "memory": ("memory_meta",),
    "extensions": ("extensions", "ext_activity"),
    "shell": ("shells",),
    "settings": ("settings", "profile", "updates", "machine", "account", "avatar"),
    "gate": (),
    # The four phone-only hub surfaces (mobile-nav-redesign v2 §3.1). Without
    # a row every slice they draw would be tier 3: paced and late on a fresh
    # phone. `attention` is empty on purpose: its slices are TIER1_SLICES.
    "live": ("agents", "shells"),
    "library": ("projects", "memory_meta"),
    "profile": ("settings", "account", "avatar", "machine", "updates"),
    "attention": (),
}


#: Slices a surface does not draw from but still needs ATTACHED at connect
#: — tier 3, so they arrive after the surface is drawn, but never left
#: unsent by lazy attach (design §9.2). Home's nav badge and the attention
#: stage read the full `agents` slice on every screen, and search and the
#: Work links read `projects`; leaving those at -1 until some record
#: happened to change would empty the bell on a fresh phone.
SURFACE_BACKGROUND: dict[str, tuple[str, ...]] = {
    "home": ("agents", "projects"),
}

#: Slices that become tier 2 when the view names an entity on that surface.
#: On Home the entity is a tapped task (`/?task=<label>`), whose detail
#: popup needs the full record and not just the live projection.
SURFACE_ENTITY_SLICES: dict[str, tuple[str, ...]] = {
    "home": ("agents",),
}


#: On-demand remote (design §2.1): what a scoped client is always sent,
#: whatever its `want` names. `TIER1_SLICES` plus the surfaces every screen
#: reads — the system overview, the nav running count, the Home register,
#: the bell's projection and failing-trigger cards, the shell badge.
ALWAYS_ON_SLICES = frozenset(TIER1_SLICES | {
    "machine_channel", "agents_live", "streams", "agents_news",
    "ext_activity", "shells"})

#: What a hidden page (tab in the background, phone locked) drops: the two
#: big overview slices only a visible screen draws.
HIDDEN_DROPS = frozenset({"machine_channel", "streams"})


def interest_for(slices, visible: bool = True) -> frozenset[str]:
    """A scoped client's slice interest: the always-on set, plus whatever
    its `want` names. A hidden client (`visible` false) shrinks to the
    always-on set minus `HIDDEN_DROPS` and names nothing else."""
    if not visible:
        return ALWAYS_ON_SLICES - HIDDEN_DROPS
    return ALWAYS_ON_SLICES | frozenset(slices)


def trim_tails(tails, cap: int | None = None):
    """`(kept, dropped)` from a want's `[(label, prio)]`: at most
    `REMOTE_TAIL_SUBS_MAX`, the focus entries first and then the prefetch
    entries in the order the client listed them (nearest neighbour first).
    Duplicate labels count once, the stronger prio winning."""
    from ..config import CFG
    cap = CFG.REMOTE_TAIL_SUBS_MAX if cap is None else cap
    best: dict[str, str] = {}
    order: list[str] = []
    for label, prio in tails:
        if label not in best:
            order.append(label)
            best[label] = prio
        elif prio == "focus":
            best[label] = "focus"
    ranked = ([l for l in order if best[l] == "focus"]
              + [l for l in order if best[l] != "focus"])
    kept = [(l, best[l]) for l in ranked[:max(cap, 0)]]
    dropped = ranked[max(cap, 0):]
    return kept, dropped


def tail_tier(prio: str | None) -> int:
    """A scoped client's tail (and the `agent.tail` reply for it) is tier 2
    when its pane is the focus and tier 3 for a prefetched neighbour — the
    prefetch rides under the existing starvation promotion."""
    return 2 if prio == "focus" else 3


def attached_for(surface: str | None) -> tuple[str, ...]:
    """Every slice a client showing `surface` must be sent: its tier-2
    set, then its background set. Lazy attach (`Relay.attach_for_hello`)
    and the `view` handler's pull both read this, never the two tables
    separately."""
    return (SURFACE_SLICES.get(surface, ())
            + SURFACE_BACKGROUND.get(surface, ()))


def tier_for(slice_name: str, view: dict | None) -> int:
    """1, 2 or 3 for a slice-patch mark, given the connection's current
    `view` (`{"surface", "entity", "visible"}` or None before one has
    arrived). Streams and un-sliced frames are not this table's business
    (they keep their own priority in `sender.py`, unchanged by L4)."""
    if slice_name in TIER1_SLICES:
        return 1
    if view is not None:
        surface = view.get("surface")
        if slice_name in SURFACE_SLICES.get(surface, ()):
            return 2
        if view.get("entity") and \
                slice_name in SURFACE_ENTITY_SLICES.get(surface, ()):
            return 2
    return 3
