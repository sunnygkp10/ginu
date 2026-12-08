"""One append-only line per handshake, so the next sync failure is
evidence instead of inference.

the state-resync study had to establish what the
server was doing to a reconnecting page by reading code paths and then
reproducing them in-process, because nothing on this machine wrote the
handshake down. Every log under `~/.vori/` — drop, turn, addressing,
context, permission, remote — is voice, turn-taking or remote
signalling. There was no browser-side or state-socket log anywhere in
the repo, which is why a protocol bug that had been silently freezing
the tasks board took a day to find and would have taken five minutes
with this file: the row says what the client claimed, what the server
held, and which slices the comparison decided not to send.

Same shape as `vori/remote/log.py` and for the same reason (its cause 8
is this one's twin): append-only JSONL, never raises, and a sibling file
for anything launched out of `scripts/` so a test's handshakes never mix
into the file the next investigation reads.

Nothing here is slice CONTENT. A row is slice names, integers and a
boolean — the handshake's bookkeeping, not the state it moves. That is
deliberate: the file has to be readable by eye and cheap to keep
forever, and the questions it exists to answer ("was I sent `agents`,
and if not, why not") are all answerable from the bookkeeping alone.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

_lock = threading.Lock()


def _path() -> str:
    """The live log, or a sibling for anything launched out of `scripts/`
    — the rule the drop log settled on and the remote log copied."""
    from ..config import CFG

    path = os.path.expanduser(CFG.STATE_LOG_PATH)
    if os.environ.get("VORI_STATE_LOG_PATH"):
        return path             # named on purpose; nobody second-guesses it
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def event(what: str, **fields) -> None:
    """One row. `what` is the event name — `hello` is the only one so far."""
    from ..config import CFG

    if CFG.INCOGNITO or not CFG.STATE_LOG:
        return
    row = {"ts": round(time.time(), 3), "event": what}
    row.update(fields)
    try:
        path = _path()
        with _lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, mode=0o700, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass                    # bookkeeping never breaks a handshake


#: A single frame this big is worth a row of its own, whatever the
#: per-minute totals say: it is the shape that stalls SCTP for seconds
#: (design §4.1 — a message is chunked whole before anything behind it
#: moves), and an average hides it completely.
BIG_FRAME_BYTES = 64 * 1024

#: How often a client's running totals are written down. One row per
#: minute per client is readable by eye over a day and still fine enough
#: to answer "how many KB/s was `conversation` while the user was speaking".
COUNTER_PERIOD_S = 60.0


class ByteMeter:
    """What one attached client is actually being sent, by slice.

    Every number in the state-sync design's §2.2 and §6 that is marked
    INFERRED is inferred because nothing counted this. The relay knows
    which slice a frame belongs to and the transport knows how many bytes
    it weighs, and until now neither told anyone.

    Cheap by construction: one dict update per frame, one JSONL row per
    minute, and the flush is lazy (checked on the next frame) so there is
    no timer thread and an idle client writes nothing at all.

    Never raises into a send path — the same posture `event` takes.
    """

    def __init__(self, label: str, remote: bool = False,
                 period_s: float | None = None, prefix: str = "bulk",
                 over_limit: int | None = None) -> None:
        self.label = label
        self.remote = remote
        self._period = COUNTER_PERIOD_S if period_s is None else period_s
        #: `bulk` counts what was OFFERED to a client (`send_frame`); a
        #: second meter with prefix `wire` counts what a `PeerSender`
        #: actually put on the channel (`_emit`), after collapsing and
        #: dropping. Two meters, two row names, one class.
        self._prefix = prefix
        #: Frames heavier than this are counted in the totals row
        #: (`over_limit`, `max_frame`) — for the wire meter, PART_MAX, so
        #: "no frame over the ceiling" is checkable from the log.
        self._over_limit = over_limit
        self._bytes: dict[str, int] = {}
        self._frames: dict[str, int] = {}
        self._lanes: dict[str, int] = {}
        self._over = 0
        self._max = 0
        self._sec = 0               # the second being filled: start, bytes
        self._sec_bytes = 0
        self._peak = 0              # busiest whole second of the period
        self._since = time.time()

    def frame(self, key: str, nbytes: int, lane: str | None = None,
              **big) -> None:
        """One frame out. `key` is the slice name for a patch and the frame
        type for everything else, so a row reads as the mix it was. `lane`,
        when the caller has one, is counted on its own."""
        try:
            now = time.time()
            nbytes = int(nbytes)
            self._bytes[key] = self._bytes.get(key, 0) + nbytes
            self._frames[key] = self._frames.get(key, 0) + 1
            if lane is not None:
                self._lanes[lane] = self._lanes.get(lane, 0) + nbytes
            self._max = max(self._max, nbytes)
            if self._over_limit is not None and nbytes > self._over_limit:
                self._over += 1
            if int(now) != self._sec:       # aggregate per second
                self._peak = max(self._peak, self._sec_bytes)
                self._sec, self._sec_bytes = int(now), 0
            self._sec_bytes += nbytes
            if nbytes >= BIG_FRAME_BYTES:
                event(self._prefix, client=self.label, remote=self.remote,
                      slice=key, bytes=nbytes, **big)
            if now - self._since >= self._period:
                self.flush()
        except Exception:
            pass

    def flush(self) -> None:
        """Write the period's totals, if there are any, and start a new
        one. Called on the minute boundary and once more when the client
        goes, so the last partial minute is never lost."""
        try:
            if not self._bytes:
                self._since = time.time()
                return
            span = max(time.time() - self._since, 0.001)
            total = sum(self._bytes.values())
            extra: dict = {}
            if self._lanes:
                extra["lanes"] = dict(sorted(self._lanes.items()))
            if self._over_limit is not None:
                extra["over_limit"] = self._over
            peak = max(self._peak, self._sec_bytes)
            event(self._prefix + "_total", client=self.label, remote=self.remote,
                  span_s=round(span, 1),
                  bytes=dict(sorted(self._bytes.items())),
                  frames=dict(sorted(self._frames.items())),
                  total=total, max_frame=self._max,
                  kbps=round(total / 1024 / span, 2),
                  peak_kbps=round(peak / 1024, 2), **extra)
            self._bytes = {}
            self._frames = {}
            self._lanes = {}
            self._over = 0
            self._max = 0
            self._peak = 0
            self._sec_bytes = 0
            self._since = time.time()
        except Exception:
            pass


def frame_bytes(frame: dict) -> int | None:
    """What a frame weighs on the wire, or None when nothing is logging —
    so a disabled log costs no serialization at all."""
    from ..config import CFG

    if CFG.INCOGNITO or not CFG.STATE_LOG:
        return None
    try:
        return len(json.dumps(frame))
    except Exception:
        return None


def meter_key(frame: dict) -> str:
    """Which counter a frame lands in: the slice for a patch (the whole
    point of the exercise), the kind for a stream, the type otherwise."""
    try:
        kind = frame.get("type")
        if kind == "patch":
            return str(frame.get("slice", "patch"))
        if kind == "stream":
            return f"stream:{frame.get('kind', '?')}"
        return str(kind or "?")
    except Exception:
        return "?"


def hello(claimed: dict, root: dict, sent: dict, boot_match: bool,
          resync: bool = False, remote: bool = False,
          nbytes: int | None = None, follows: dict | None = None) -> None:
    """The one row that matters: what the client claimed to hold, what
    this process holds, what went out, and — the field the diagnosis
    needed and did not have — which slices the version comparison
    decided to SUPPRESS, and whether the claim was even about this
    process."""
    event("hello",
          boot_match=boot_match,
          resync=resync,
          remote=remote,
          claimed=dict(claimed),
          root=dict(root),
          sent=sorted(sent),
          suppressed=sorted(n for n in root
                            if n not in sent and n not in (follows or {})),
          # What the hello WEIGHED, and which slices it promised rather
          # than carried. The suppression list above answers "why is my
          # board stale"; these two answer "why did the phone go quiet
          # for thirty seconds when it came back" — the 1.45 MB frame is
          # the whole of that story and nothing recorded its size.
          bytes=nbytes,
          follows=dict(follows or {}))


def read(path: str | None = None) -> list[dict]:
    """Every row — for diagnosis and for tests. A corrupt line hides only
    itself, the same rule the remote log and the task log follow."""
    out: list[dict] = []
    try:
        with open(os.path.expanduser(path or _path()), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out
