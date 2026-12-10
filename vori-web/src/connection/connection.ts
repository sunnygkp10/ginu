/**
 * The one Connection object (frontend-arch §6, adjusted to the protocol the
 * server actually speaks).
 *
 * Lifecycle: connecting → syncing (socket open, `have` sent) → live (hello
 * applied) → reconnecting (socket closed) → … → unreachable (backoff
 * exhausted, ~60 s) → connecting again on user retry / tab visibility.
 *
 * There is no audio channel in pass one — the server has no WebRTC
 * signalling and the old client had no audio path either (questions.md §4);
 * capture and playback live in the Python process on the host.
 *
 * Acts: flat frames `{type:'act', act, ...params, rid}`. Acts dispatched
 * while not live are queued (except `say` — a voice/typed turn into a dead
 * connection is discarded and the user is told, §6.4) and re-sent once with
 * their original rid on resume. The server does not deduplicate; that is
 * recorded pass-two work.
 */

import type {
  ActName, ActParams, LevelPayload, PairingPayload, PatchMsg, ServerMsg,
} from 'vori-types';
import {
  applyPatch, applySliceDiff, gappedSlices, markEmptyReceived, resetVersions,
  setSliceGap, sliceGap, sliceVersion, sliceVersions, subscribeSlices,
} from '../store/slices';
import { sectionsOf } from '../store/diff';
import { loadPersisted, persistBoot, persistSlice } from '../store/persist';
// The one reach from this layer into remote/: a leaf module with no imports
// of its own, drained here because this is where the first frames of a
// healthy connection are written and ordering against `have` matters.
import { drainPeerStates } from '../remote/postmortem';
// A second, narrower reach into remote/ for the same reason as the one
// above: build L7's persistence key has to be the pairing credential on
// the phone, and `isRemoteClient`/`storedCredential` are already the one
// place that identity is computed (connect.ts's own comment).
import { isRemoteClient, storedCredential } from '../remote/connect';
import { onKey, refreshKey, withKey } from './launchKey';
import { dispatchShellFrame, encodeShellFrame, ShellFrameKind } from './shellStream';
import { catchupNoteAck, catchupNoteReady, catchupNoteSent, catchupReset } from '../store/catchup';
import { WantSender, type WantSet } from './wantSender';
import { termOnFrame, termResetBoot } from '../store/agentTerm';
import { useLive } from '../store/live';
import { useView } from '../store/view';
import { selectedMachineUrl } from '../store/machines';
import { useWiredStore } from '../store/wired';
import { useFocused } from '../store/focused';
import { inDesktopShell } from '../app/desktop';
import { hostKind } from '../app/host';

type AckHandler = (ok: boolean, why: string, data: unknown) => void;

interface QueuedAct {
  frame: Record<string, unknown>;
  rid: string;
}

/** The shape `stagePart` and `stageReplyPart` both merge: a level-1 dict
 *  split by key, or a level-1 LIST field split by index range and tagged
 *  in `lists` (`parts.py` `split()`/`split_reply()`). `data` is `unknown`
 *  because `AckMsg`/`ResultMsg` type it that way (it is anything an act or
 *  query returns) — only a dict-shaped `data` is ever split, matching
 *  `split_reply()`'s own rule, so casting it to a record here is safe. */
interface PartedFields {
  data?: unknown;
  lists?: Record<string, { from: number; to: number; total: number }>;
}

/** One part's fields, merged into `target` in place. A list-tagged field
 *  concatenates ranges in part order; an ordinary dict field merges
 *  key-wise; anything else (a scalar, or a field's first appearance)
 *  replaces — safe because `parts.py` never puts the same non-list field
 *  in two parts. */
function mergePartedFields(target: Record<string, unknown>, msg: PartedFields): void {
  const data = (msg.data ?? {}) as Record<string, unknown>;
  for (const [field, value] of Object.entries(data)) {
    const range = msg.lists?.[field];
    if (range) {
      const held = target[field];
      const base = range.from > 0 && Array.isArray(held) ? held : [];
      target[field] = [...base, ...(value as unknown[])];
      continue;
    }
    const held = target[field];
    if (held && typeof held === 'object' && !Array.isArray(held)
        && value && typeof value === 'object' && !Array.isArray(value)) {
      target[field] = { ...(held as object), ...(value as object) };
    } else {
      target[field] = value;
    }
  }
}

/** A failed query, carrying the server's error code. `unavailable`
 *  (dropped socket) and `timeout` (no reply at all — this file's own
 *  default deadline) are the two retriable ones; the query cache
 *  re-issues those and nothing else. */
export class QueryError extends Error {
  constructor(public code: string, message: string) {
    super(message);
  }
}

interface PendingQuery {
  resolve: (data: unknown) => void;
  reject: (err: QueryError) => void;
}

/** Same-origin in a browser tab (localhost or a tunnel). Inside the Tauri
 *  shell the page origin is tauri://localhost, so the default is the local
 *  server — a saved machine in view state overrides it. */
export function defaultServerUrl(): string | null {
  const { machines, activeMachine } = useView.getState();
  if (activeMachine) {
    const url = selectedMachineUrl(machines, activeMachine);
    // A missing, ambiguous or malformed saved binding must never connect
    // to the same-origin host instead (decision 0035).
    return url ? url.replace(/^http/, 'ws').replace(/\/?$/, '/ws') : null;
  }
  if (location.protocol.startsWith('tauri') || location.hostname === 'tauri.localhost') {
    return 'ws://127.0.0.1:8765/ws';
  }
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${proto}://${location.host}/ws`;
}

/**
 * What `Connection` actually drives (remote-web-ui R1): the slice of the
 * WebSocket surface it calls — `send`, `close`, `readyState` in
 * WebSocket's own numeric constants, and the four assignable handlers.
 * A real `WebSocket` satisfies it as-is; `remote/transport.ts` wraps an
 * `RTCDataChannel` in the same shape, so the class below runs over
 * either without knowing which — same frames, same order, same dance.
 */
export interface Transport {
  readonly readyState: number;
  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void;
  /** Optional second door for small, idempotent, time-sensitive frames —
   *  ping, `rx`, `link` (state-sync T8). The remote transport routes them
   *  down an unreliable `vori-ctl` channel so they cannot be stuck behind
   *  a bulk frame's SCTP chunks; a WebSocket has no such problem
   *  and does not implement it. Absent means "use `send`". */
  sendControl?(data: string): void;
  /** Optional: cumulative bytes received on the BULK path, for the `rx`
   *  report that is the Mac's only real ack. Absent on the desktop
   *  socket, where nothing is flow-controlling anything. */
  bytesReceived?(): number;
  close(): void;
  onopen: ((ev: Event) => void) | null;
  onmessage: ((ev: MessageEvent) => void) | null;
  onclose: ((ev: CloseEvent) => void) | null;
  onerror: ((ev: Event) => void) | null;
}

const BACKOFF_MS = [500, 1000, 2000, 4000, 8000];
const MAX_TOTAL_BACKOFF_MS = 60_000;
/** The DESKTOP socket's liveness: 20 s of silence and it closes itself.
 *  Its close costs a socket, so it can afford to be strict. */
const PING_INTERVAL_MS = 10_000;
const PING_MAX_MISSES = 2;

/**
 * The REMOTE transport's liveness (state-sync T10): 5 s x 6 = 30 s,
 * aligned with aioice's consent window (CONSENT_INTERVAL 5 x
 * CONSENT_FAILURES 6) so the two detectors agree instead of racing.
 *
 * Wider than the desktop's because a close means something else here. On
 * a phone it tore down ICE, the TURN allocation and both audio tracks,
 * and every ping-signature close in the remote log happened with ICE up
 * and audio flowing one way — the detector was catching the Mac's own
 * 36-second SCTP backlog, not a dead link. The backlog is gone (the
 * sender's window), the ping rides the control channel where it cannot be
 * stuck behind bulk, and a close no longer rebuilds anything (T11) — so
 * the window can go back to measuring what it was written to measure.
 */
export const REMOTE_PING_INTERVAL_MS = 5_000;
/** `rx` on receipt: not before this much has arrived, not more often than this. */
const RX_REPORT_MIN_BYTES = 2048;
const RX_REPORT_MIN_GAP_MS = 50;
export const REMOTE_PING_MAX_MISSES = 6;
/** F8: the Mac ticks on the live lane once a second; more than this late
 *  and the phone calls the link stale itself. */
export const LIVE_TICK_STALE_MS = 2_000;

/**
 * Whole seconds the link has been stale, or null. `lastTickAt` is null
 * until the FIRST tick arrives, which is what keeps an old backend (one
 * that never ticks) from reading stale forever.
 */
export function staleSeconds(now: number, lastTickAt: number | null): number | null {
  if (lastTickAt === null) return null;
  const age = now - lastTickAt;
  return age > LIVE_TICK_STALE_MS ? Math.round(age / 1000) : null;
}

/**
 * "This bundle understands diff patches, and stages `part`/`parts` on an
 * oversized `ack`/`result` too" (state-sync design §3.9, remote-state-
 * transport design §6.2 build L3). Sent on every `have`; a server that
 * does not know the key ignores it and keeps sending whole slices/replies,
 * which is exactly what this client did before either capability existed.
 * It is a capability, not a version negotiation — there is no proto 1 and
 * there never was. Proto 4 adds the `want` frame (on-demand remote): a
 * server only scopes a client that claimed it AND advertised `scoped`.
 */
const PROTO = 4;

/** How long a `sync` for one slice is left outstanding before it is asked
 *  for again. Long enough that a slow link is not spammed, short enough
 *  that a lost frame does not leave a board stale for a conversation. */
const SYNC_RETRY_MS = 5_000;
/** The longest the first `have` waits for the persisted-slice read (L7). */
const HYDRATE_WAIT_MS = 300;

/** The hello's `follows` promise has a deadline. After this the syncing
 *  status clears whatever has not arrived and the slices still missing
 *  are marked `gap`, which asks for them one at a time. The app was never
 *  blocked on it — this only stops a
 *  status line sitting there forever over a server that went quiet. */
const FOLLOWS_DEADLINE_MS = 15_000;

/** The socket goes quiet right after `have` and no `hello` ever comes back
 *  — an engine that accepted the connection and then wedged (graceful-
 *  failure audit §1 #11). Closing is enough: `onclose`/`transport.onclose`
 *  already run the ordinary drop dance — backoff and retry on the desktop
 *  socket, `onClosed` to the peer ladder on a bound transport — the same
 *  shape `startPing`'s own missed-pong close already uses on both paths.
 *  Without this the loader had nothing telling it the wait was ever over. */
const HELLO_DEADLINE_MS = 15_000;

/** No query or act waits forever on its reply either (same finding): a
 *  handler that hung before answering used to leave a button reading
 *  "Applying…"/"Opening…" forever, since nothing but a reply or a socket
 *  close ever settled the promise/ack. Both share one deadline, named in
 *  the rejection code / `why` string so a hang reads differently on
 *  screen than an ordinary refusal. */
const DEFAULT_REPLY_TIMEOUT_MS = 15_000;

/**
 * The declared view's tier-2 slices (design §5.2), mirrored from
 * `vori/remote/priority.py`'s `SURFACE_SLICES` for the loader-latency
 * measurement (§8.5, build L5) — the same "not lint-enforced, a stale row
 * costs a slice a tier" tolerance the Python table carries, not a second
 * source of truth for tiering itself (the Mac alone decides that).
 */
const SURFACE_TIER2: Readonly<Record<string, readonly string[]>> = {
  home: ['machine_channel', 'agents_live', 'streams'],
  agents: ['agents'],
  tasks: ['agents'],
  work: ['projects'],
  memory: ['memory_meta'],
  extensions: ['extensions', 'ext_activity'],
  shell: ['shells'],
  settings: ['settings', 'profile', 'updates', 'machine', 'account', 'avatar'],
  gate: [],
  live: ['agents', 'shells'],
  library: ['projects', 'memory_meta'],
  profile: ['settings', 'account', 'avatar', 'machine', 'updates'],
  attention: [],
};

/** What Home reads when a projection slice is not served (an older backend:
 *  `useWired` says so): the slice it was projected from. The view-latency
 *  measurement waits on the same slice the screen is actually drawing. */
const TIER2_FALLBACK: Readonly<Record<string, string>> = {
  agents_live: 'agents',
  streams: 'projects',
};

/** `SURFACE_TIER2[surface]`, with any slice the server does not serve
 *  swapped for its fallback. `served` null = no hello yet: as declared. */
function tier2For(surface: string, served: ReadonlySet<string> | null): string[] {
  const out = new Set<string>();
  for (const name of SURFACE_TIER2[surface] ?? []) {
    const fallback = TIER2_FALLBACK[name];
    out.add(served && !served.has(name) && fallback ? fallback : name);
  }
  return [...out];
}

// rids must be unique across reloads and clients: the server keeps a
// global replay cache keyed by rid (idempotent acts).
const RID_PREFIX = Math.random().toString(36).slice(2, 8);
let ridCounter = 0;

/**
 * The pairing this page's persisted slices are scoped to (build L7's own
 * requirement, not in the design note itself): the credential on the
 * remote/phone path, `null` everywhere else. Deliberately not the desktop
 * socket path — design §13 says none of this applies there, and unlike the
 * phone's one credential per pairing, a desktop tab can point `have` at a
 * different saved machine without its browser origin ever changing, which
 * this key is not built to track.
 */
function defaultPersistKey(): string | null {
  return isRemoteClient() ? storedCredential() : null;
}

export class Connection {
  private ws: Transport | null = null;
  private url: string | null;
  private backoffIdx = 0;
  private backoffSpent = 0;
  private queue: QueuedAct[] = [];
  private acks = new Map<string, AckHandler>();
  private queries = new Map<string, PendingQuery>();
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private pongSeen = false;    // old servers never answer — stay unarmed
  private pingMisses = 0;
  // The last `hello.server.boot` seen, in memory only — a fresh page has
  // no versions to protect anyway. Sent back with every `have` so the
  // server can tell "the versions you issued me" from "a dead process's
  // versions". null = we
  // have not been told one, which is also what an older server leaves it
  // at, and which reads on the wire as a first connect.
  private boot: string | null = null;
  /** One outstanding `sync` per slice, with the retry timer that re-asks
   *  if nothing answered. Never two for the same slice — a gap is one
   *  fact, however many patches arrive on top of it. The ask is kept
   *  beside the timer so a part arriving can re-arm it (`touchSync`). */
  private pendingSync = new Map<string, { timer: ReturnType<typeof setTimeout>;
                                          ask: () => void }>();
  /** Parts of a full replacement, staged until the last one lands so a
   *  board never paints half a registry (design §3.3). */
  private parts = new Map<string, { version: number; parts: number;
                                    seen: number; data: Record<string, unknown> }>();
  /** Parts of an oversized `ack`/`result` (design §6.2, build L3), keyed
   *  `ack:<rid>` / `result:<id>` so the two correlation spaces cannot
   *  collide. Only ever populated against a server that saw this
   *  connection's `proto: 3` — an older or proto-2 server sends the whole
   *  frame and this map never gets an entry for it. */
  private replyParts = new Map<string, { parts: number; data: Record<string, unknown> }>();
  /** What the hello promised would arrive behind it (design §3.6), and
   *  the deadline after which the promise stops being believed. */
  private follows = new Map<string, number>();
  private followsTimer: ReturnType<typeof setTimeout> | null = null;
  /** The last cumulative figure sent as `rx`, so an idle connection does
   *  not re-send the same number every ping. Starts at 0, not -1: a
   *  connection that has received nothing has nothing to report, and the
   *  Mac's window is already fully open at that point. */
  private rxReported = 0;
  /** When `rx` last went out on receipt, and the timer that sends the
   *  report a throttled burst still owes. */
  private rxSentAt = -Infinity;
  private rxTimer: ReturnType<typeof setTimeout> | null = null;
  /** F8: when the last `live` tick landed; null until the first (and again
   *  after every transport ends), which keeps the stale check disarmed. */
  private lastTickAt: number | null = null;
  private staleTimer: ReturnType<typeof setInterval> | null = null;
  private pingIntervalMs: number;
  private pingMaxMisses: number;
  /** What `setView` last declared (remote-state-transport design §5.1),
   *  kept so a fresh `have` — a reconnect, a resync — can re-send it
   *  without the caller (nav.tsx) having to know the connection just came
   *  back. null until the first route renders. */
  /** The interest set (`want`), its ack and its re-send; quiet unless the
   *  hello advertised `features: ["scoped"]`. */
  private wants = new WantSender((frame) => {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify(frame));
    return true;
  }, {
    onSent: (frame) => catchupNoteSent(frame.slices),
    onAck: (frame) => catchupNoteAck(
      frame.slices, (slice) => this.parts.has(slice) || this.pendingSync.has(slice)),
  });
  private currentView: { surface: string; entity?: string; visible: boolean } | null = null;
  /** The loader-latency measurement in flight (design §8.5, build L5): the
   *  view most recently sent, when it left, and which of that surface's
   *  tier-2 slices were still not `version >= 0` (or were `gap`) at that
   *  moment — the ones this measurement is waiting to hear settle. Armed
   *  fresh every time a `view` frame actually leaves (`sendCurrentView`);
   *  null when nothing is outstanding, including the ordinary case where
   *  every tier-2 slice was already caught up and there was nothing to time. */
  private viewLatency: { surface: string; sentAt: number; from_version: number;
                         pending: Set<string> } | null = null;
  /** Build L7 (design §9.1): the pairing this page's persisted slices
   *  belong to, `null` when persistence is off for this connection (the
   *  desktop path, or a phone with no pairing yet). Fixed for the whole
   *  life of the object — a re-pair to a different Mac reloads the page. */
  private readonly persistKey: string | null;
  private unsubscribePersist: (() => void) | null = null;
  private unsubscribeKey: (() => void) | null = null;
  /** Armed on every open, cleared the moment a `hello` actually lands. */
  private helloTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(url?: string,
              { pingIntervalMs = PING_INTERVAL_MS,
                pingMaxMisses = PING_MAX_MISSES,
                persistKey = defaultPersistKey() }: {
                pingIntervalMs?: number; pingMaxMisses?: number;
                /** Test seam — production callers never pass this and get
                 *  `defaultPersistKey()`'s real answer. */
                persistKey?: string | null } = {}) {
    this.pingIntervalMs = pingIntervalMs;
    this.pingMaxMisses = pingMaxMisses;
    this.url = url ?? defaultServerUrl();
    this.persistKey = persistKey;
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') this.wake();
    });
    if (this.persistKey) {
      const key = this.persistKey;
      // Fire-and-forget, started as early as this object exists — well
      // before a phone's pairing round trip finishes and `bindTransport`
      // is called, so in the overwhelmingly common case this has already
      // resolved by the time the first `have` goes out. Never awaited: a
      // page whose IndexedDB read is still in flight when `have` ships
      // just claims nothing, exactly like every reload before this build —
      // gating the send on this promise would turn the synchronous
      // already-open-transport case (`bindTransport`'s own contract) into
      // an async one.
      this.hydrating = this.hydrate(key);
      this.unsubscribePersist = subscribeSlices((name, data, version) => {
        if (version >= 0) persistSlice(key, name, data, version);
      });
    }
  }

  /** The read half of build L7: whatever this pairing held at the end of
   *  the last session, applied before (almost always) this page's first
   *  `have`. A slice already received by the time this resolves — a hello
   *  that raced it home — is left untouched: the live answer always beats
   *  a stored one, never the other way around. */
  private async hydrate(key: string): Promise<void> {
    const t0 = performance.now();
    let slices = 0;
    let boot: string | null = null;
    let error: string | undefined;
    try {
      const loaded = await loadPersisted(key);
      boot = loaded.boot;
      for (const [name, entry] of Object.entries(loaded.slices)) {
        if (sliceVersion(name) < 0) applyPatch(name, entry.data, entry.version);
      }
      slices = Object.keys(loaded.slices).length;
      if (boot !== null && this.boot === null) this.boot = boot;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
    // Reported once the link is up, so the next diagnosis can tell a lost
    // race, a changed key and missing IndexedDB apart (C5).
    this.hydrateReport = { kind: 'hydrate', slices, boot, ms: Math.round(performance.now() - t0), ...(error ? { error } : {}) };
    this.hydrating = null;
    this.flushHydrateReport();
  }

  private hydrating: Promise<void> | null = null;
  private handshaken = false;
  private hydrateReport: Record<string, unknown> | null = null;

  private flushHydrateReport(): void {
    const ws = this.ws;
    // Behind the `have`, never in front of it.
    if (!this.hydrateReport || !this.handshaken || !ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ type: 'clientlog', events: [this.hydrateReport] }));
    this.hydrateReport = null;
  }

  /** Runs `go` now, or — if the persisted read is still in flight — once it
   *  lands or HYDRATE_WAIT_MS passes, whichever is first, so the first `have`
   *  claims what this pairing held (L7) without a slow IndexedDB holding the
   *  handshake hostage. `alive` guards a transport replaced while waiting. */
  private afterHydrate(alive: () => boolean, go: () => void): void {
    const pending = this.hydrating;
    if (!pending) { this.handshaken = true; go(); return; }
    let done = false;
    const once = () => { if (!done && alive()) { done = true; this.handshaken = true; go(); } };
    void pending.then(once, once);
    setTimeout(once, HYDRATE_WAIT_MS);
  }

  start(): void {
    this.stopped = false;
    this.unsubscribeKey ??= onKey(() => this.useNewKey());
    this.open('connecting');
  }

  stop(): void {
    this.stopped = true;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.ws?.close();
    this.unsubscribePersist?.();
    this.unsubscribeKey?.();
    this.unsubscribeKey = null;
    useLive.getState().setConn('ended');
  }

  /** User retry, or the tab became visible: reset backoff, go now. */
  wake(): void {
    const conn = useLive.getState().conn;
    if (conn === 'unreachable' || conn === 'reconnecting') {
      this.backoffIdx = 0;
      this.backoffSpent = 0;
      if (this.retryTimer) clearTimeout(this.retryTimer);
      this.open('connecting');
    }
  }

  /** A key arrived: try it now, unless an attempt is already out. */
  private useNewKey(): void {
    if (!this.ws && !this.stopped) this.wake();
  }

  private open(state: 'connecting' | 'reconnecting'): void {
    if (this.stopped) return;
    if (this.url === null) { useLive.getState().setConn('unreachable'); return; }
    useLive.getState().setConn(state);
    let ws: WebSocket;
    let opened = false;
    try {
      ws = new WebSocket(withKey(this.url));
    } catch {
      this.scheduleRetry();
      return;
    }
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    ws.onopen = () => {
      opened = true;
      useLive.getState().setConn('syncing');
      this.afterHydrate(() => this.ws === ws && ws.readyState === WebSocket.OPEN, () => {
      ws.send(this.haveFrame());
      this.sendCurrentView();
      this.flushHydrateReport();
      this.startPing(ws);
      this.armHelloDeadline(ws);
      // `Loading` no longer unmounts the app on a reconnect (see its own
      // comment), so this is now the only signal a shell attachment has
      // that it must ask again — the same bump `bindTransport`'s `opened()`
      // already does for the remote path, for the same reason.
      useLive.getState().bumpBind();
      });
    };
    ws.onmessage = (ev) => {
      // shell bytes never take the JSON path (design.md §3) — branch
      // before the parse rather than inside it.
      if (ev.data instanceof ArrayBuffer) {
        dispatchShellFrame(ev.data);
        return;
      }
      let msg: ServerMsg;
      try {
        msg = JSON.parse(ev.data as string);
      } catch {
        return;
      }
      this.handle(msg);
    };
    ws.onclose = () => {
      this.stopPing();
      this.clearHelloDeadline();
      this.wants.closed();
      catchupReset();
      // pending queries fail and re-issue from the query cache; an act
      // still queued (never sent) replays by id on reconnect. Neither
      // story covers an act already handed to this socket with its ack
      // still outstanding — that one has no way back, so it is failed
      // here instead of leaving its caller waiting forever (§9.2).
      this.failPendingQueries();
      this.failOrphanedAcks();
      this.clearSyncState();
      if (this.stopped) return;
      this.ws = null;
      this.scheduleRetry();
      // Turned away at the door: the engine may have restarted with a new
      // key. The ordinary retry carries on either way.
      if (!opened) void refreshKey().then((ok) => { if (ok) this.useNewKey(); });
    };
    ws.onerror = () => {
      ws.close();
    };
  }

  /**
   * Run over a transport somebody else established (remote-web-ui R1):
   * the paired phone's `RTCDataChannel`, wrapped to this shape. Exactly
   * what `open()`'s success path does — handlers, `have` on open, the
   * ping — against the passed-in transport instead of a `new WebSocket`,
   * and it is what the remote path uses INSTEAD of `open()`; the desktop
   * keeps `start()`→`open()` untouched. Reconnection is not this class's
   * job here (design assumption 6): the peer-level ladder owns the drop
   * and calls this again with the next channel, so a close only cleans
   * up, marks the connection reconnecting, and never schedules a retry
   * of its own — two ladders on one drop would fight.
   * `{ fresh: true }` is a rebind after a freeze (D1): the gap it crosses is
   * not diffable with any confidence, so instead of trusting the versions held
   * from before the drop, it does exactly what `resync()` already does — drop
   * them and bump the resync key — before the `have` goes out, so that frame
   * claims nothing and the server sends the whole state back. `resync()`
   * itself can't do this: it sends on the socket that just died. `this.boot`
   * is untouched either way; it is how a process restart is detected, and a
   * fresh `have` gets answered with a `hello` carrying the current boot regardless.
   *
   * A successful open also bumps `useLive`'s `bindEpoch` (D2). `fresh`
   * is about the state the server holds; the epoch is about the things
   * the server holds ON THIS CONNECTION, which no `have` frame can ask
   * back. They move together on a rebind and are otherwise unrelated —
   * `resync()` bumps neither, because it runs on a connection whose
   * attachments are all still good.
   *
   * `onClosed` is how this transport's owner finds out it died (B3). It
   * fires only for the transport that is still the bound one, and only
   * where the close was not `stop()`'s doing. The remote path needs it
   * because a data channel can close while the peer connection it rides
   * stays perfectly healthy — `startPing` above closes one itself after
   * two missed pongs — and ICE would then report nothing at all. Without
   * this the gate would hold a frozen picture forever over a live but
   * useless peer, with nothing rebuilding underneath it. The desktop path
   * passes nothing and keeps its own ladder.
   */
  bindTransport(
    transport: Transport,
    { fresh = false, onClosed }: { fresh?: boolean; onClosed?: () => void } = {},
  ): void {
    this.stopped = false;
    if (this.retryTimer) clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.ws = transport;
    if (fresh) {
      resetVersions();
      useLive.getState().bumpResync();
    }
    const opened = () => {
      useLive.getState().setConn('syncing');
      this.afterHydrate(() => this.ws === transport, () => {
      transport.send(this.haveFrame());
      this.sendCurrentView();
      this.flushHydrateReport();
      // After `have`, so the handshake is never behind diagnostics. Empty
      // on the desktop socket (nothing records peer states there) and empty
      // on a first connect — it only carries anything when a PREVIOUS peer
      // connection died, which is the only time anyone wants to read it.
      const states = drainPeerStates();
      if (states.length) {
        transport.send(JSON.stringify({ type: 'clientlog', events: states }));
      }
      this.startPing(transport);
      this.armHelloDeadline(transport);
      // Last: the epoch is what makes per-connection subscriptions
      // re-register, and every one of
      // them answers by sending a frame, so it fires behind the
      // handshake rather than in front of it. The app no longer
      // unmounts on a drop, so this counter changing is the only signal
      // that a shell attachment — bound to the `_Client` that asked for
      // it, and torn down with it by the server's `client_gone` — has to
      // be asked for again.
      useLive.getState().bumpBind();
      });
    };
    transport.onopen = opened;
    transport.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        dispatchShellFrame(ev.data);
        return;
      }
      let msg: ServerMsg;
      try {
        msg = JSON.parse(ev.data as string);
      } catch {
        return;
      }
      this.handle(msg);
      this.reportRxOnReceipt(transport);
    };
    transport.onclose = () => {
      this.stopPing();
      this.clearHelloDeadline();
      this.wants.closed();
      catchupReset();
      this.failPendingQueries();
      this.failOrphanedAcks();
      this.clearSyncState();
      // Read before it is cleared: a transport that was already replaced by
      // a newer one is a ghost closing late, and nobody should be told a
      // connection dropped because the one before it finally let go.
      const wasBound = this.ws === transport;
      if (wasBound) this.ws = null;
      if (!this.stopped) useLive.getState().setConn('reconnecting');
      if (wasBound && !this.stopped) onClosed?.();
    };
    transport.onerror = () => {
      transport.close();
    };
    // a channel is usually already open by the time it is handed over
    if (transport.readyState === WebSocket.OPEN) opened();
    else useLive.getState().setConn('connecting');
  }

  /**
   * "Give me everything", on the connection that is already up. Slice
   * versions go back to -1 — `data` is untouched, so every screen keeps
   * painting what it has until the fresh snapshot lands — and the same
   * `have` frame goes out claiming nothing, which the server answers
   * with a hello and a re-attach.
   * No new message type, no page reload, no route churn: the voice bar
   * and the attention panel never blink, an attached shell is never
   * detached, and on the phone the peer connection and the mic are never
   * touched. That is the whole argument for resync over reload.
   *
   * Safe while disconnected: the versions are dropped either way, so the
   * reconnect's own `have` carries the empty claim.
   */
  resync(): void {
    resetVersions();
    this.clearSyncState();
    // every route boundary uses this as its reset key, so the one action
    // that re-fetches the state also clears a section a bad piece of it
    // crashed — the replacement is already on its way
    useLive.getState().bumpResync();
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(this.haveFrame());
      this.sendCurrentView();
    }
  }

  /** The one handshake frame, built in one place because every transport
   *  sends the same one. `boot` is omitted rather than sent as null when
   *  we have never been told one: absent is what an old client looks
   *  like, and the server already fails safe on absent. */
  private haveFrame(): string {
    const frame: Record<string, unknown> = {
      type: 'have', versions: sliceVersions(), proto: PROTO,
      // /health counts clients by this (design §2.5): the app's own page is
      // "window", anything else "browser". An old engine ignores the field;
      // a phone is told apart by transport, whatever it declares here.
      client: { kind: hostKind() === 'vscode' ? 'vscode' : inDesktopShell() ? 'window' : 'browser' } };
    if (this.boot) frame.boot = this.boot;
    // Lazy attach (L6) only engages if the Mac knows the view when it builds
    // the hello; a separate `view` frame lands after the world is queued.
    // Absent when unknown: an old Mac ignores the field either way.
    if (this.currentView) frame.view = this.currentView;
    const want = this.wants.forHave();
    if (want) frame.want = want;
    return JSON.stringify(frame);
  }

  private scheduleRetry(): void {
    if (this.backoffSpent >= MAX_TOTAL_BACKOFF_MS) {
      useLive.getState().setConn('unreachable');
      return;
    }
    useLive.getState().setConn('reconnecting');
    const delay = BACKOFF_MS[Math.min(this.backoffIdx, BACKOFF_MS.length - 1)];
    this.backoffIdx += 1;
    this.backoffSpent += delay;
    this.retryTimer = setTimeout(() => this.open('reconnecting'), delay);
  }

  /** A stale socket (sleep, dropped tunnel) closes itself when the server
   *  answers pings and the miss limit goes unanswered. Armed only after
   *  the first pong so an old server is never falsely declared dead.
   *
   *  The interval and the limit are per-connection (state-sync T10): the
   *  desktop's 10 s x 2 was written for a sleeping Mac or a dead tunnel,
   *  where a close costs a socket. On a phone the same close tears down
   *  ICE, the TURN allocation and both audio tracks, and every
   *  ping-signature close measured in the remote log happened with ICE up
   *  and audio flowing — the detector was catching the Mac's own backlog,
   *  not a dead link.
   *
   *  The ping rides the control channel where there is one, so it can
   *  never be the thing that is stuck behind bulk. */
  private startPing(ws: Transport): void {
    this.stopPing();
    this.pingMisses = 0;
    this.pongSeen = false;
    this.pingTimer = setInterval(() => {
      if (ws.readyState !== WebSocket.OPEN) return;
      if (this.pongSeen && this.pingMisses >= this.pingMaxMisses) {
        ws.close(); // onclose runs the normal reconnect path
        return;
      }
      this.pingMisses += 1;
      this.sendControl(ws, { type: 'ping', t: performance.now() });
      this.reportRx(ws);
    }, this.pingIntervalMs);
  }

  private stopPing(): void {
    this.lastTickAt = null;
    if (this.staleTimer) clearInterval(this.staleTimer);
    this.staleTimer = null;
    useLive.getState().setStaleS(null);
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.pingTimer = null;
    if (this.rxTimer) clearTimeout(this.rxTimer);
    this.rxTimer = null;
  }

  /** §1 #11: a socket that opened and then never got a `hello` back is
   *  indistinguishable from a healthy one still syncing unless something
   *  gives up on it. Closing hands the drop to the ordinary close path,
   *  which already knows how to back off and try again (or, on a bound
   *  transport, to tell the peer ladder). */
  private armHelloDeadline(ws: Transport): void {
    this.clearHelloDeadline();
    this.helloTimer = setTimeout(() => ws.close(), HELLO_DEADLINE_MS);
  }

  private clearHelloDeadline(): void {
    if (this.helloTimer) clearTimeout(this.helloTimer);
    this.helloTimer = null;
  }

  /** Down the unreliable channel when the transport has one, down the
   *  ordinary one when it does not. */
  private sendControl(ws: Transport, frame: Record<string, unknown>): void {
    const body = JSON.stringify(frame);
    if (ws.sendControl) ws.sendControl(body);
    else ws.send(body);
  }

  /**
   * "I have received this many bulk bytes" (state-sync T8). Cumulative,
   * so a lost report is superseded by the next rather than leaving the
   * Mac's send window permanently short — which is the whole reason it is
   * safe to put on an unreliable channel.
   *
   * Sent on receipt (`reportRxOnReceipt`), alongside every ping and on
   * the 1 Hz link tick. The Mac's bulk window is an ack clock, so a report
   * that only came with the ping would let it idle between reports.
   */
  private reportRx(ws: Transport): void {
    if (!ws.bytesReceived) return;
    const total = ws.bytesReceived();
    if (total === this.rxReported) return;
    this.rxReported = total;
    this.sendControl(ws, { type: 'rx', bytes: total });
  }

  /** After any inbound message: once at least RX_REPORT_MIN_BYTES have
   *  arrived since the last report, send one — at most one per
   *  RX_REPORT_MIN_GAP_MS. A report the throttle holds back goes out when
   *  the gap has passed, so the end of a burst is not left to the ping. */
  private reportRxOnReceipt(ws: Transport): void {
    if (!ws.bytesReceived || this.rxTimer) return;
    if (ws.bytesReceived() - this.rxReported < RX_REPORT_MIN_BYTES) return;
    const wait = this.rxSentAt + RX_REPORT_MIN_GAP_MS - performance.now();
    if (wait > 0) {
      this.rxTimer = setTimeout(() => {
        this.rxTimer = null;
        if (this.ws !== ws || ws.readyState !== WebSocket.OPEN) return;
        this.reportRxOnReceipt(ws);
      }, wait);
      return;
    }
    this.rxSentAt = performance.now();
    this.reportRx(ws);
  }

  /**
   * "This is what I'm showing" (remote-state-transport design §5.1): the
   * surface the route resolves to (`App.tsx`'s `section`), the entity
   * within it if the route names one (an agent label, a project slug, a
   * shell id), and whether the tab is actually visible. Called by
   * `nav.tsx` on every route change and on `visibilitychange`.
   *
   * Small and idempotent, so it rides the control class like `ping`/`rx`
   * (`sendControl`: the unreliable `vori-ctl` channel when the phone
   * opened one, ordinary bulk otherwise) — losing one costs nothing, the
   * next navigation or the next `have` repeats the same claim.
   */
  setView(surface: string, entity: string | undefined, visible: boolean): void {
    this.currentView = { surface, entity, visible };
    this.sendCurrentView();
  }

  /** Declares what the screen needs beyond the always-on set (design §2.2).
   *  `nav.tsx` calls this; a no-op against a server that is not scoped. */
  setWant(want: WantSet): void {
    this.wants.set(want);
  }

  private sendCurrentView(): void {
    const ws = this.ws;
    if (!this.currentView || !ws || ws.readyState !== WebSocket.OPEN) return;
    this.sendControl(ws, { type: 'view', ...this.currentView });
    this.armViewLatency(this.currentView.surface);
  }

  /** Arms the loader-latency measurement (§8.5) for the `view` this send
   *  just declared: every tier-2 slice not yet `version >= 0`, or still
   *  `gap`, at the instant the frame left. Nothing to time (the surface's
   *  own data is already caught up) leaves `viewLatency` null rather than
   *  logging a manufactured zero. */
  private armViewLatency(surface: string): void {
    const wired = useWiredStore.getState();
    const slices = tier2For(surface, wired.ready ? wired.slices : null);
    const pending = new Set(slices.filter((name) => sliceVersion(name) < 0 || sliceGap(name)));
    if (!pending.size) { this.viewLatency = null; return; }
    const fromVersion = Math.min(...[...pending].map(sliceVersion));
    this.viewLatency = { surface, sentAt: performance.now(), from_version: fromVersion, pending };
  }

  /** A slice just reached `version >= 0` with `gap` clear — the completion
   *  signal §8.5 measures against, wherever it happened: an ordinary patch
   *  (`settle`), or a slice the hello carried inline (no `settle` call on
   *  that path — the hello loop calls this directly). Closes out the
   *  measurement and logs it once every slice it was waiting on has. */
  private noteSliceReady(slice: string): void {
    catchupNoteReady(slice);
    const vl = this.viewLatency;
    if (!vl?.pending.has(slice)) return;
    vl.pending.delete(slice);
    if (vl.pending.size > 0) return;
    this.finishViewLatency();
  }

  /** The hello names what this server serves, and the measurement was
   *  armed before it arrived (`sendCurrentView` runs at `have`). A slice
   *  it does not serve will never arrive: wait on its fallback instead. */
  private rebaseViewLatency(root: Record<string, number>): void {
    const vl = this.viewLatency;
    if (!vl) return;
    for (const name of [...vl.pending]) {
      if (name in root) continue;
      vl.pending.delete(name);
      const fallback = TIER2_FALLBACK[name];
      if (fallback && fallback in root && (sliceVersion(fallback) < 0 || sliceGap(fallback))) {
        vl.pending.add(fallback);
      }
    }
    if (vl.pending.size === 0) this.finishViewLatency();
  }

  private finishViewLatency(): void {
    const vl = this.viewLatency;
    if (!vl) return;
    this.viewLatency = null;
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const ms = Math.round(performance.now() - vl.sentAt);
    ws.send(JSON.stringify({
      type: 'clientlog',
      events: [{ kind: 'view_latency', surface: vl.surface, from_version: vl.from_version, ms }],
    }));
  }

  /**
   * What this phone's connection actually is, and what it is hearing
   * (state-sync T8). Called once a second by the audio telemetry sampler,
   * which already computes both numbers for the remote log.
   *
   * `pair` picks the Mac's bulk budget — a relay path sits behind
   * coturn's own policer and a direct one does not — and `conceal` drives
   * the adaptive step. Concealed audio samples are the sound of the
   * person on the other end hearing gaps; it is the only metric on either
   * side that says so.
   */
  reportLink(pair: 'relay' | 'direct', conceal: number | null, j: number | null = null): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const frame: Record<string, unknown> = { type: 'link', pair };
    if (conceal !== null && Number.isFinite(conceal)) frame.conceal = conceal;
    // htmlpad §4.5: the phone's playout lag, so the Mac can place a cut
    // where it was heard rather than where it was sent.
    if (j !== null && Number.isFinite(j)) frame.j = Math.round(j * 1000) / 1000;
    this.sendControl(ws, frame);
    this.reportRx(ws);
  }

  /**
   * A page frame event for the Mac's log (htmlpad §7.3): a frame whose kit
   * stopped beating, a cue for an anchor the page does not have, an error
   * the kit caught. Fire and forget; nothing waits on it and the voice is
   * never told.
   */
  pageLog(kind: 'page_frame_dead' | 'page_cue_miss' | 'page_kit_error' | 'page_kit_silent',
          fields: Record<string, string | number>): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    try {
      ws.send(JSON.stringify({ type: 'clientlog', events: [{ kind, ...fields }] }));
    } catch {
      // a log line lost to a closing socket is not worth anything more
    }
  }

  /** The first tick arms the stale check; every tick clears it. */
  private noteLiveTick(): void {
    this.lastTickAt = Date.now();
    useLive.getState().setStaleS(null);
    if (this.staleTimer) return;
    this.staleTimer = setInterval(() => {
      useLive.getState().setStaleS(staleSeconds(Date.now(), this.lastTickAt));
    }, 1000);
  }

  private handle(msg: ServerMsg): void {
    switch (msg.type) {
      case 'live':
        this.noteLiveTick();
        break;
      case 'pong':
        this.pongSeen = true;
        this.pingMisses = 0;
        break;
      case 'hello': {
        this.clearHelloDeadline();
        // A different process than the one that issued the versions we
        // hold. The server has already ignored our claim and sent
        // everything, so this is the belt to that braces: drop the
        // versions before applying the snapshot, so any slice the new
        // process has NOT sent us goes back to "never received" and the
        // next handshake asks for it, instead of us claiming a dead
        // process's number forever. `data` is untouched — the screen
        // keeps painting through the swap.
        const boot = msg.server?.boot ?? null;
        if (boot !== this.boot) {
          resetVersions();
          termResetBoot();   // a new boot restarts every tail's `seq`
          this.boot = boot;
          if (this.persistKey && boot) persistBoot(this.persistKey, boot);
        }
        const root = (msg.root ?? {}) as Record<string, number>;
        const state = (msg.state ?? {}) as Record<string, unknown>;
        const follows = (msg.follows ?? {}) as Record<string, number>;
        // A handshake supersedes everything the last one had outstanding:
        // the server is about to say what it is sending and what it is
        // promising, and a retry timer from before would ask for a slice
        // that is already on its way.
        this.clearSyncState();
        for (const [name, data] of Object.entries(state)) {
          applyPatch(name, data, root[name] ?? 0);
          this.noteSliceReady(name);
        }
        // Named in `root`, withheld from `state`, never received here.
        // Only the version-0 case is repairable and only that one is
        // repaired — see `markEmptyReceived`. A slice named in `follows`
        // is NOT one of those: it was deliberately withheld and is
        // arriving right behind this frame.
        for (const [name, version] of Object.entries(root)) {
          if (!(name in state) && !(name in follows) && markEmptyReceived(name, version)) {
            this.noteSliceReady(name);
          }
        }
        // The heavy slices, promised rather than carried (design §3.6).
        // They do not gate `live` and never have under the answer to open
        // question 1 — the app is interactive from channel-open and a
        // small status says the rest is on its way.
        for (const [name, version] of Object.entries(follows)) {
          if (sliceVersion(name) < version) this.follows.set(name, version);
        }
        if (this.follows.size) {
          this.refreshSyncing();
          this.followsTimer = setTimeout(() => {
            // The promise was not kept. Whatever is still missing becomes
            // an ordinary gap, which asks for itself one slice at a time
            // instead of sitting under a status line forever.
            for (const name of this.follows.keys()) {
              this.requestSync(name, sliceVersion(name));
            }
            this.follows.clear();
            this.refreshSyncing();
          }, FOLLOWS_DEADLINE_MS);
        }
        useWiredStore.getState().setFromHello(
          root, msg.acts, msg.streams, msg.server, msg.queries, msg.features);
        this.rebaseViewLatency(root);
        // The held interest set goes out now that the server has said it
        // takes one. Nothing is sent to a server that did not.
        this.wants.setScoped(msg.features?.includes('scoped') ?? false);
        this.backoffIdx = 0;
        this.backoffSpent = 0;
        useLive.getState().setConn('live');
        this.flushQueue();
        break;
      }
      case 'patch':
        this.handlePatch(msg);
        break;
      case 'want_ack':
        this.wants.ack(msg.seq);
        break;
      case 'caps':
        // Wiring that landed after this page's `hello` already went out
        // (windows sign-in diagnosis) — `account`, `shell`, the avatar
        // block, each re-broadcasting the full list from `attach_registry`.
        useWiredStore.getState().mergeCaps(msg.acts, msg.queries);
        break;
      case 'result': {
        let data: unknown = msg.data;
        if (msg.part !== undefined && msg.parts !== undefined) {
          const joined = this.stageReplyPart(`result:${msg.id}`, msg);
          if (joined === null) break;
          data = joined;
        }
        const pending = this.queries.get(msg.id);
        if (!pending) break;
        this.queries.delete(msg.id);
        if (msg.ok) {
          pending.resolve(data);
        } else {
          pending.reject(new QueryError(msg.error?.code ?? 'internal',
                                        msg.error?.message ?? 'query failed'));
        }
        break;
      }
      case 'stream':
        this.handleStream(msg.kind, msg.payload);
        break;
      case 'ack': {
        let data: unknown = msg.data;
        if (msg.part !== undefined && msg.parts !== undefined) {
          const joined = this.stageReplyPart(`ack:${msg.rid}`, msg);
          if (joined === null) break;   // more parts due; handler waits
          data = joined;
        }
        const handler = msg.rid ? this.acks.get(msg.rid) : undefined;
        if (msg.rid) this.acks.delete(msg.rid);
        // A task act changed the board, and a scoped phone's paged board
        // (`tasks.page`) is not told by any slice patch.
        if (msg.ok && typeof msg.act === 'string' && msg.act.startsWith('task_')) {
          void import('./query').then(({ invalidateFamily }) => invalidateFamily('tasks.'));
        }
        if (handler) {
          handler(msg.ok, msg.why, data);
        } else if (!msg.ok) {
          useLive.getState().toast(`✕ ${msg.act} failed${msg.why ? ` — ${msg.why}` : ''}`, true);
        }
        break;
      }
    }
  }

  /**
   * One patch, by design §3.4's rule, verbatim except where the design is
   * wrong about list ops (see below).
   *
   *   from absent      a full replacement (or a part of one) — apply, and
   *                    whatever we held is irrelevant. This is every patch
   *                    an old server sends, so this branch alone is the
   *                    whole of the "new client, old server" story.
   *   held >= version  stale or duplicate — drop, in silence.
   *   held === from    the ordinary case: merge.
   *   held > from      the diff's base is older than what we hold. Level-2
   *                    replaces are idempotent, so merging still lands on
   *                    the server's state — EXCEPT for a `list` op, which
   *                    appends and would append twice. §3.4 says `held >=
   *                    from` applies and does not carve this out; it has
   *                    to, so a patch carrying a list section is treated
   *                    as a gap unless the base is exactly what we hold.
   *   held < from      the only case where information is genuinely
   *                    missing. Keep painting, mark the slice, ask for it.
   */
  private handlePatch(msg: PatchMsg): void {
    const slice = msg.slice as string;

    if (msg.part !== undefined && msg.parts !== undefined) {
      this.stagePart(msg);
      return;
    }
    if (msg.from === undefined || msg.from === null) {
      // A full replacement still must not walk a slice backwards: the
      // hello's `follows` are queued behind the frame, and a live patch
      // can land between the two.
      if (msg.version < sliceVersion(slice)) return;
      applyPatch(slice, msg.data ?? {}, msg.version);
      this.settle(slice, msg.version);
      return;
    }

    const held = sliceVersion(slice);
    if (held >= msg.version) return;         // stale or duplicate
    const ordered = held === msg.from;
    const mergeable = ordered || (held > msg.from && msg.list === undefined);
    if (held >= 0 && mergeable) {
      if (applySliceDiff(slice, sectionsOf(msg as unknown as Record<string, unknown>),
                         msg.version)) {
        this.settle(slice, msg.version);
      }
      return;
    }
    this.requestSync(slice, held);
  }

  /** A part of a full replacement. Parts split level-2 dict entries, so
   *  they merge key-wise; a part for a different version supersedes
   *  whatever was staged, because the newer one is the one that will be
   *  completed. Committed on the last part and not before.
   *
   *  A part can also carry `lists`: a level-1 LIST field split by index
   *  range (parts.py `split()`).
   *  That field's array must be CONCATENATED in part
   *  order, never merged key-wise and never replaced — replacing would
   *  silently keep only the last chunk, painting a truncated list instead
   *  of a stale one. */
  private stagePart(msg: PatchMsg): void {
    const slice = msg.slice as string;
    const total = msg.parts ?? 1;
    let staged = this.parts.get(slice);
    if (!staged || staged.version !== msg.version) {
      staged = { version: msg.version, parts: total, seen: 0, data: {} };
      this.parts.set(slice, staged);
    }
    staged.seen += 1;
    this.touchSync(slice);
    mergePartedFields(staged.data, msg);
    this.noteFocused(slice, staged.data);
    if ((msg.part ?? 1) < total) return;
    this.parts.delete(slice);
    // Same rule as a whole full replacement: a set of parts that finished
    // arriving after a newer live patch overtook them must not undo it.
    if (msg.version < sliceVersion(slice)) return;
    applyPatch(slice, staged.data, msg.version);
    this.settle(slice, msg.version);
  }

  /** The declared view's entity, out of a slice still being staged (build
   *  L6): the Mac leads part 1 with it, and a whole slice only commits on
   *  its last part — `agents` on Home is ~100 of them, at tier 3. Only
   *  level-2 dict entries are looked at, which is how `agents` keys its
   *  records. */
  private noteFocused(slice: string, data: Record<string, unknown>): void {
    const entity = this.currentView?.entity;
    if (!entity) return;
    for (const value of Object.values(data)) {
      if (value && typeof value === 'object' && !Array.isArray(value)
          && entity in (value as Record<string, unknown>)) {
        const record = (value as Record<string, unknown>)[entity];
        if (useFocused.getState().record !== record) {
          useFocused.getState().put(slice, entity, record);
        }
        return;
      }
    }
  }

  /** A part of an oversized `ack`/`result` (design §6.2, build L3): same
   *  merge as `stagePart`, keyed by correlation id rather than slice, and
   *  with no version to supersede on — an ack/result is one request's
   *  answer, never superseded by a later one for the same id. Returns the
   *  joined `data` on the last part, `null` while more are still due. */
  private stageReplyPart(key: string, msg: PartedFields & { part?: number; parts?: number }):
      Record<string, unknown> | null {
    const total = msg.parts ?? 1;
    let staged = this.replyParts.get(key);
    if (!staged) {
      staged = { parts: total, data: {} };
      this.replyParts.set(key, staged);
    }
    mergePartedFields(staged.data, msg);
    if ((msg.part ?? 1) < total) return null;
    this.replyParts.delete(key);
    return staged.data;
  }

  /** A slice arrived: cancel any outstanding sync, clear its gap, and
   *  tell react-query and the syncing status. */
  private settle(slice: string, version: number): void {
    const entry = this.pendingSync.get(slice);
    if (entry) clearTimeout(entry.timer);
    this.pendingSync.delete(slice);
    setSliceGap(slice, false);
    const promised = this.follows.get(slice);
    if (promised !== undefined && version >= promised) this.follows.delete(slice);
    this.refreshSyncing();
    this.noteSliceReady(slice);
    // Dynamic: react-query (and its cache) is app-side weight a
    // pre-pairing gate has no business downloading — the pending
    // import resolves instantly once App's own static import of
    // ./query has already pulled the module in, which by the time
    // any patch arrives is normally already the case.
    void import('./query').then(({ invalidateForPatch }) => invalidateForPatch(slice));
  }

  /** "I am behind on exactly this slice." One in flight per slice, re-sent
   *  every SYNC_RETRY_MS until something lands. Never a re-attach, never a
   *  reset, never a word about any other slice — that is what `resync()`
   *  is for and it is now the ONLY path that claims nothing. */
  private requestSync(slice: string, held: number): void {
    setSliceGap(slice, true);
    this.refreshSyncing();
    if (this.pendingSync.has(slice)) return;
    const ask = () => {
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'sync', slice, have: held }));
      }
      this.pendingSync.set(slice, { timer: setTimeout(ask, SYNC_RETRY_MS), ask });
    };
    ask();
  }

  /** A part of `slice` arrived, so the `sync` already asked for IS being
   *  answered — push its retry out rather than let it fire mid-delivery.
   *  Over a relay the budget is 24 KB/s, so a ~1 MB slice takes ~41 s to
   *  arrive, far longer than SYNC_RETRY_MS, and the server answers every
   *  retry with another full copy. That amplification is what made the
   *  phone lag.
   *
   *  Re-armed, never cleared: a delivery that genuinely stalls has to stay
   *  recoverable, and parts arrive every ~300 ms while one is streaming,
   *  so the timer only reaches zero once the stream really has stopped. */
  private touchSync(slice: string): void {
    const entry = this.pendingSync.get(slice);
    if (!entry) return;
    clearTimeout(entry.timer);
    this.pendingSync.set(slice, { timer: setTimeout(entry.ask, SYNC_RETRY_MS),
                                  ask: entry.ask });
  }

  /** The small non-blocking status at the top: the slices still catching up,
   * and nothing that blocks
   *  anything. Empty renders nothing. */
  private refreshSyncing(): void {
    const names = new Set([...this.follows.keys(), ...gappedSlices()]);
    const next = [...names].sort();
    const current = useLive.getState().syncingSlices;
    if (next.length !== current.length || next.some((n, i) => n !== current[i])) {
      useLive.getState().setSyncing(next);
    }
  }

  /** Nothing is outstanding any more — a new handshake, or a transport
   *  that went away. Pending syncs belong to the connection that asked. */
  private clearSyncState(): void {
    for (const entry of this.pendingSync.values()) clearTimeout(entry.timer);
    this.pendingSync.clear();
    this.parts.clear();
    // A part stream that died mid-stream belongs to the connection that
    // was assembling it — a fresh part 1 after reconnect starts a new
    // entry, never merges onto a stale one.
    this.replyParts.clear();
    this.follows.clear();
    if (this.followsTimer) clearTimeout(this.followsTimer);
    this.followsTimer = null;
    for (const slice of gappedSlices()) setSliceGap(slice, false);
    this.refreshSyncing();
  }

  private handleStream(kind: string, payload: Record<string, unknown>): void {
    const live = useLive.getState();
    if (kind === 'level') {
      live.setLevel(payload as unknown as LevelPayload);
    } else if (kind === 'pairing') {
      live.setPairing(payload as unknown as PairingPayload);
    } else if (kind === 'tail') {
      const label = String(payload.label ?? '');
      const line = String(payload.line ?? '');
      live.pushTail(label, line);
      termOnFrame(label, {
        line,
        ...(typeof payload.run === 'string' ? { run: payload.run } : {}),
        ...(typeof payload.seq === 'number' ? { seq: payload.seq } : {}),
      });
    }
    // `line` and `tool` frames announce content the next patch carries in
    // full (conversation.lines is slice state) — nothing to mirror here.
  }

  private flushQueue(): void {
    const q = this.queue;
    this.queue = [];
    useLive.getState().setQueued(0);
    for (const item of q) this.ws?.send(JSON.stringify(item.frame));
  }

  private failPendingQueries(): void {
    const pending = this.queries;
    this.queries = new Map();
    for (const p of pending.values()) {
      p.reject(new QueryError('unavailable', 'connection dropped'));
    }
  }

  /** An act already sent to a socket that then closed before its ack came
   *  back (a bug report sheet stuck on "Queuing…" forever was how this was
   *  found). An act still sitting in `queue` was never sent — it is left
   *  alone here and replays by rid once `flushQueue` runs on reconnect. */
  private failOrphanedAcks(): void {
    if (this.acks.size === 0) return;
    const queuedRids = new Set(this.queue.map((item) => item.rid));
    for (const [rid, handler] of [...this.acks]) {
      if (queuedRids.has(rid)) continue;
      this.acks.delete(rid);
      handler(false, 'connection dropped', undefined);
    }
  }

  /** One query (memory spec §9.2): request/response, never queued — a
   *  query into a dead socket fails `unavailable` and the caller's cache
   *  re-issues it after reconnect. A reply that never comes at all (a
   *  handler that hangs server-side) gets the same treatment on a timer:
   *  `code: 'timeout'` is retried by the query cache exactly like
   *  `unavailable` (query.ts), since a hung handler is what the code's own
   *  doc comment already calls a "server timeout". */
  query<T = unknown>(name: string, params: Record<string, unknown> = {}): Promise<T> {
    const id = `q-${RID_PREFIX}-${++ridCounter}`;
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return Promise.reject(new QueryError('unavailable', 'not connected'));
    }
    const frame = { type: 'query', id, name, params };
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.queries.delete(id)) {
          reject(new QueryError('timeout', `no reply after ${DEFAULT_REPLY_TIMEOUT_MS / 1000}s`));
        }
      }, DEFAULT_REPLY_TIMEOUT_MS);
      this.queries.set(id, {
        resolve: (data) => { clearTimeout(timer); resolve(data as T); },
        reject: (err) => { clearTimeout(timer); reject(err); },
      });
      this.ws!.send(JSON.stringify(frame));
    });
  }

  /** Dispatch an act. Returns the rid. `onAck` fires once with the result. */
  act<K extends ActName>(name: K, params: ActParams[K], onAck?: AckHandler,
                         opts?: { timeoutMs?: number }): string {
    const rid = `r-${RID_PREFIX}-${++ridCounter}`;
    const frame = { ...params, type: 'act', act: name, rid };
    return this.sendActFrame(frame, rid, name === 'say', onAck, opts?.timeoutMs);
  }

  /** Dispatch a §9.2 command ({type:'act', id, name, params}) — dotted
   *  names (memory.remember, dreamer.run) outside the legacy ActName
   *  union. Same replay/queue story as acts; never a `say`. */
  command(name: string, params: Record<string, unknown> = {},
          onAck?: AckHandler): string {
    const rid = `a-${RID_PREFIX}-${++ridCounter}`;
    const frame = { type: 'act', id: rid, name, params };
    return this.sendActFrame(frame, rid, false, onAck);
  }

  /** Shell keystrokes out (design.md §3): binary, no rid, no ack — an act
   *  per keystroke would churn the 256-entry ack-replay cache, and a
   *  keystroke is fire-and-forget by nature, with nothing an ack could
   *  report back. Silently dropped when not connected, same as any other
   *  input into a dead terminal. */
  sendShellInput(id: string, data: Uint8Array): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(encodeShellFrame(ShellFrameKind.Input, id, data));
  }

  /** The client half of the repair story (design.md §1.4): a binary frame
   *  with no payload asking the manager for a fresh `capture-pane`, the
   *  same repair a truncated flush triggers on its own. `LiveTerm`'s
   *  backpressure guard sends this when it has to start dropping frames
   *  it can't keep up with. */
  sendShellRepaintRequest(id: string): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    this.ws.send(encodeShellFrame(ShellFrameKind.Repaint, id, new Uint8Array(0)));
  }

  private sendActFrame(frame: Record<string, unknown>, rid: string,
                       isSay: boolean, onAck?: AckHandler,
                       timeoutMs: number = DEFAULT_REPLY_TIMEOUT_MS): string {
    // §1 #11: a caller that gets no ack at all (a hung handler, never a
    // reply and never a close) used to wait forever — the same "Applying…"
    // shape `query()`'s own deadline above exists for. Cleared the instant
    // a real ack arrives, from wherever it comes: `handle()`'s ack case,
    // `failOrphanedAcks` on a drop, or this timer itself.
    let timer: ReturnType<typeof setTimeout> | null = null;
    if (onAck) {
      timer = setTimeout(() => {
        if (this.acks.delete(rid)) {
          onAck(false, `timeout: no reply after ${timeoutMs / 1000}s`, undefined);
        }
      }, timeoutMs);
      this.acks.set(rid, (ok, why, data) => {
        if (timer) clearTimeout(timer);
        onAck(ok, why, data);
      });
    }
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(frame));
    } else if (isSay) {
      // speech/typed turns are never queued — discarded and the user told
      useLive.getState().toast('not connected — that didn’t reach Ginu', true);
      if (timer) clearTimeout(timer);
      this.acks.delete(rid);
    } else {
      this.queue.push({ frame, rid });
      useLive.getState().setQueued(this.queue.length);
    }
    return rid;
  }
}

/** The app-wide connection. Created once in main.tsx. */
export let connection: Connection;

/** `start: false` (the remote path) builds the connection without
 *  opening a socket — the pairing gate hands it a data channel through
 *  `bindTransport` instead. The desktop calls this with no arguments,
 *  exactly as before. */
export function initConnection(url?: string, { start = true } = {}): Connection {
  // `start: false` IS the remote path (that is what it has always meant
  // here), so it is also where the phone's liveness numbers belong —
  // T10's 5 s x 6 rather than the desktop socket's 10 s x 2.
  connection = start
    ? new Connection(url)
    : new Connection(url, { pingIntervalMs: REMOTE_PING_INTERVAL_MS,
                            pingMaxMisses: REMOTE_PING_MAX_MISSES });
  if (start) connection.start();
  return connection;
}
