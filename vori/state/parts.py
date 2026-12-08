"""Splitting a full slice across frames (state-sync design §3.3).

Why this exists, one level below "the messages are too big": in aiortc a
data-channel message is chunked WHOLE into the SCTP outbound queue, and
`_data_channel_flush` only takes the next message off the queue when that
one's chunks have all been transmitted once. A 1.45 MB hello is 1,210
chunks of 1,200 bytes; at 40 KB/s that is 36 seconds during which a pong
queued behind it cannot leave the Mac, whichever channel it is on. It is
not a fairness problem the sender can solve — it is the message size.

So no frame on the bulk channel exceeds `PART_MAX`. The client stages
parts and commits the slice on the last one, so a board never paints half
a registry, and the sender's window (`vori/remote/sender.py`) can bound
how long a control frame waits behind bulk, because the longest it can
ever wait is one part.

Splitting happens at level 2 — the entries of a level-1 dict, or the
items of a level-1 list — because that is where the weight is (462
records of `agents`, 1500+ rows of `projects`) and, for a dict, because
it is the same seam the diff cuts along. A list has no keyed seam to
diff along, so a chunked list is tagged with the index range it covers
(the `lists` key) rather than merged key-wise; see `split()`. A level-1
field that is neither a dict nor a list goes whole into whichever part
is open when it is reached.

`split_reply()` (remote-state-transport design §6.2, build L3) applies the
same chunking to an oversized `ack`/`result` frame's `data`, because those
reach `PeerSender` unsplit — an `archived_list` reply was the 1.88 MB
message that caused the 24th's stalls (§6.1's L1 only stopped it skipping
the window; it did not stop it being one frame).
"""

from __future__ import annotations

import json

#: The ceiling for one frame, chosen against the sender window of the same
#: size (design §4.3): with no frame larger than the window, a control
#: frame queued behind bulk waits for at most one frame's chunks to
#: transmit.
#:
#: Lowered from 48 KB to 8 KB by the remote audio starvation analysis
#: (brief B1): one 48 KB part is
#: one `channel.send()` call, which aiortc fragments into ~41 SCTP chunks
#: and hands to DTLS with nothing pacing them — on a TURN relay pair
#: policing at `max-bps=64000`, that is three-quarters of a second's
#: allowance arriving as one wall, and the 20 ms Opus RTP packets
#: interleaved into that window are what the policer evicts.
#:
#: Global, not conditioned on the recipient's candidate pair, on purpose:
#: `vori/state/relay.py` computes `split()` output once per attach/resolve
#: call and is the module every client shares its diff ring through — it
#: has no notion of a client's transport (relay vs. direct) and giving it
#: one would mean threading a WebRTC concept into state-sync's diff layer
#: for a saving that only matters on the path that already has a policer.
#: A direct pair pays a few more small frames for slices that need
#: splitting at all (`too_big()` is still false for the vast majority of
#: slices); it has no policer, so that costs nothing that matters.
#: `vori/config.py`'s `REMOTE_BULK_WINDOW_BYTES` reasons from this value —
#: change one, change both.
PART_MAX = 8 * 1024

#: Rough per-entry envelope cost (the key, two quotes, a colon, a comma).
_ENTRY_OVERHEAD = 8

#: What an empty frame's own scaffolding weighs — type, slice, version,
#: part, parts and the braces around them. Deliberately generous: the
#: point of the limit is that nothing exceeds it, so an estimate that errs
#: high costs one more part and an estimate that errs low costs the whole
#: reason the limit exists.
_FRAME_OVERHEAD = 120


def too_big(data: dict, limit: int = PART_MAX) -> bool:
    """Would this slice need splitting? Serializes once — callers that
    then split pay for it twice, which is the cheaper way round: almost
    every slice is small and answers this without ever being split."""
    try:
        return len(json.dumps(data)) + _FRAME_OVERHEAD > limit
    except (TypeError, ValueError):
        return False


def _focus(data: dict, entity: str) -> dict:
    """Reorder `data`'s level-1 fields so `entity`'s record leads —
    BEFORE chunking, never after (remote-state-transport design §5.3):
    reordering `split()`'s numbered OUTPUT could move a record across a
    part boundary the client has already committed, which is exactly the
    corruption `design-remote-priority.md` §4.3 named. Sizes are
    unaffected either way, so doing it on the input is free.

    A level-1 DICT is keyed by the entity itself (the agent-label case:
    `AgentsSlice.agents`) — moved to the front by key. A level-1 LIST has
    no such key; its records carry their own identity field instead (the
    project-slug, shell-id cases), so the first item whose `id`, `slug`
    or `label` equals `entity` is moved to index 0.
    """
    out: dict = {}
    for field, value in data.items():
        if isinstance(value, dict) and entity in value:
            reordered = {entity: value[entity]}
            reordered.update((k, v) for k, v in value.items() if k != entity)
            out[field] = reordered
        elif isinstance(value, list):
            idx = next((i for i, item in enumerate(value)
                        if isinstance(item, dict)
                        and entity in (item.get("id"), item.get("slug"),
                                       item.get("label"))),
                       None)
            out[field] = (value if idx is None
                          else [value[idx], *value[:idx], *value[idx + 1:]])
        else:
            out[field] = value
    return out


def split(slice_name: str, version: int, data: dict,
          limit: int = PART_MAX, entity: str | None = None) -> list[dict]:
    """The frames for one full-slice replacement.

    One frame with no `part`/`parts` keys when it fits — which is the
    ordinary case for every slice but `agents`, `projects` and `profile`,
    and keeps the wire identical to today for them.

    A level-1 dict is split by key, same as ever. A level-1 LIST (e.g.
    `ProjectsSlice.projects`) is split by position: consecutive items are
    packed into a part until the budget is spent, and that part carries a
    `lists` entry for the field — `{"from": i, "to": j, "total": n}`,
    a half-open index range into the full list, `total` items long. The
    client MUST concatenate ranges in part order, never replace, and must
    treat a `lists`-tagged field differently from an ordinary dict/scalar
    field in `data` (`vori-web/src/connection/connection.ts` `stagePart`).
    Contiguous index ranges rather than e.g. per-item ids because the
    items have no key to diff or address by — `agents` splits along its
    dict keys for the same reason a list can't: there isn't one here.

    A single level-2 entry (a dict value, or one list item) larger than
    the limit cannot be split further — the diff never reaches inside a
    record, and neither does this — so it gets a part of its own and that
    part is over the limit. That is a real, occasionally-hit case, not a
    hypothetical one: `projects` alone has shipped a single 185,743-byte
    frame in production because nothing above this function bounded it
    before lists were split too.

    `entity`, when given (remote-state-transport design §5.3, build L6),
    is the level-2 key the caller most wants first — the record the phone
    is actually looking at — so it lands in part 1 rather than wherever
    dict/list order happens to put it.
    """
    if entity:
        data = _focus(data, entity)
    if not too_big(data, limit):
        return [{"type": "patch", "slice": slice_name, "version": version,
                 "data": dict(data)}]

    chunks, chunk_lists = _chunk_fields(data, limit - _FRAME_OVERHEAD)
    total = len(chunks)
    frames = []
    for i, (chunk, lists) in enumerate(zip(chunks, chunk_lists)):
        frame = {"type": "patch", "slice": slice_name, "version": version,
                 "part": i + 1, "parts": total, "data": chunk}
        if lists:
            frame["lists"] = lists
        frames.append(frame)
    return frames


def _chunk_fields(data: dict, budget: int) -> tuple[list[dict], list[dict]]:
    """The chunking core shared by `split()` and `split_reply()`: a level-1
    dict split by key, a level-1 list split by position (tagged with the
    index range it covers), everything else whole. Returns parallel lists
    of `(chunk, lists)` where `lists` is already the wire shape
    (`{field: {"from", "to", "total"}}`), empty when the chunk has no
    list-tagged field.
    """
    chunks: list[dict] = []
    chunk_lists: list[dict[str, list[int]]] = []
    current: dict = {}
    current_lists: dict[str, list[int]] = {}
    used = 0

    def close() -> None:
        nonlocal current, current_lists, used
        if current:
            chunks.append(current)
            chunk_lists.append(current_lists)
        current = {}
        current_lists = {}
        used = 0

    for field, value in data.items():
        if isinstance(value, dict) and value:
            for key, entry in value.items():
                cost = len(json.dumps(entry)) + len(key) + _ENTRY_OVERHEAD
                if used and used + cost > budget:
                    close()
                bucket = current.setdefault(field, {})
                bucket[key] = entry
                used += cost
            continue
        if isinstance(value, list) and value:
            total_len = len(value)
            for idx, item in enumerate(value):
                cost = len(json.dumps(item)) + _ENTRY_OVERHEAD
                if used and used + cost > budget:
                    close()
                bucket = current.get(field)
                if bucket is None:
                    bucket = current[field] = []
                    current_lists[field] = [idx, idx, total_len]
                bucket.append(item)
                current_lists[field][1] = idx + 1
                used += cost
            continue
        cost = len(json.dumps(value)) + len(field) + _ENTRY_OVERHEAD
        if used and used + cost > budget:
            close()
        current[field] = value
        used += cost
    close()

    if not chunks:              # an empty dict: one empty part, not zero
        chunks = [{}]
        chunk_lists = [{}]
    wire_lists = [{field: {"from": r[0], "to": r[1], "total": r[2]}
                   for field, r in lists.items()}
                  for lists in chunk_lists]
    return chunks, wire_lists


def split_reply(frame: dict, limit: int = PART_MAX) -> list[dict]:
    """The `ack`/`result` half of the size-discipline design (§6.2): same
    mechanism as `split()`, applied to the frame's own `data` rather than a
    slice, because a reply has no `slice`/`version` to split along.

    Only a dict-shaped `data` can be split — chunked by key exactly as a
    full slice replacement is, which is what turns `archived_list`'s
    `{"rows": [...], "page", "size", "total"}` into parts along `rows`.
    Everything else in `frame` (the correlation id, `ok`, `why`/`error`,
    `act`) is repeated on every part, the same way `split()` repeats
    `slice`/`version`, so the client can stage by `rid`/`id` alone
    (`connection.ts` `stageReplyPart`). A `data` that is not a dict (a bare
    list, a scalar, or absent) cannot be split further — same edge case
    `split()` accepts for one oversized level-2 entry — so it goes out as
    a single frame over the limit rather than being silently truncated.
    """
    data = frame.get("data")
    if not isinstance(data, dict):
        return [frame]
    envelope = {k: v for k, v in frame.items() if k != "data"}
    try:
        envelope_cost = len(json.dumps(envelope))
        whole = envelope_cost + len(json.dumps(data))
    except (TypeError, ValueError):
        return [frame]
    if whole + _FRAME_OVERHEAD <= limit:
        return [frame]
    budget = max(limit - envelope_cost - _FRAME_OVERHEAD, 512)
    chunks, chunk_lists = _chunk_fields(data, budget)
    total = len(chunks)
    frames = []
    for i, (chunk, lists) in enumerate(zip(chunks, chunk_lists)):
        part = {**envelope, "part": i + 1, "parts": total, "data": chunk}
        if lists:
            part["lists"] = lists
        frames.append(part)
    return frames
