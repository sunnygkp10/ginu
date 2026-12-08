/**
 * What the phone's peer connection was doing before it gave up.
 * Every remote-drop investigation so far has ended at the same wall. The Mac's
 * log recorded two identical 69-second lifetimes; the server's signalling log
 * then showed the real connection only lived ~40 s and the other ~30 s was the
 * Mac lagging behind on ICE consent freshness. The ~30 s half is named and
 * fixed. The ~40 s half is the PHONE's, and it could not be named, because the
 * phone writes nothing durable anywhere: `pc.connectionState` went somewhere
 * fatal and no record of it survived the reload.
 *
 * This is that record. A small ring buffer at module scope — deliberately
 * NOT owned by the session, because the session it describes is the one
 * that just died — filled by the connection-state listeners in rtc.ts and
 * drained onto the FIRST healthy connection after the drop. Timestamps are
 * `Date.now()` so they line up against the Mac's log and the server's
 * without any clock reconstruction.
 *
 * The state transitions name WHEN the phone gave up but not WHY. The
 * remaining question — pairstats — is whether the phone's own ICE
 * consent-freshness checks are failing from the first second of every
 * connection, which is a hypothesis `getStats()` on the selected candidate
 * pair can settle: a healthy consent cadence shows requests and responses
 * moving in lockstep every ~5s; a starved one shows requests sent with no
 * matching responses. `PeerStatsEvent` carries that evidence into the same
 * buffer, sampled periodically by rtc.ts while connected and once more the
 * instant the connection fails.
 *
 * It is diagnostic only. Nothing reads it to make a decision.
 */

export interface PeerStateEvent {
  kind: 'state';
  /** wall-clock ms, the same clock the Mac and the server log in */
  ms: number;
  /** `RTCPeerConnection.connectionState` at the transition */
  conn: string;
  /** `iceConnectionState` — the one that moves first and says more */
  ice: string;
}

/** `RTCIceCandidatePairStats` for the SELECTED pair, plus the candidate
 *  types either side of it — everything needed to tell "consent starved
 *  from second one" apart from "consent fine, something else killed it". */
export interface PeerStatsEvent {
  kind: 'stats';
  /** wall-clock ms, the same clock the Mac and the server log in */
  ms: number;
  /** the pair's own `state` (e.g. `succeeded`) at sample time */
  state: string | null;
  requestsSent: number | null;
  requestsReceived: number | null;
  responsesSent: number | null;
  responsesReceived: number | null;
  consentRequestsSent: number | null;
  bytesSent: number | null;
  bytesReceived: number | null;
  currentRoundTripTime: number | null;
  /** `host` / `srflx` / `relay`, this side and the peer's */
  localCandidateType: string | null;
  remoteCandidateType: string | null;
  /** `udp` / `tcp`, off the local candidate */
  protocol: string | null;
  /** the SELECTED candidate's `address:port`, this side and the peer's. A
   *  carrier NAT that rebinds the phone's public mapping mid-session (the
   *  leading suspect for findings §2's ~140s one-way inbound death) shows up
   *  here as an address or port CHANGE in the last samples before inbound
   *  stops — the one signal that tells a carrier rebind apart from the Mac's
   *  own TURN stack lapsing. Null when the browser withholds the address
   *  (older WebKit gives neither `address` nor `ip`) or the candidate is
   *  absent from the report. */
  localCandidateAddress: string | null;
  localCandidatePort: number | null;
  remoteCandidateAddress: string | null;
  remoteCandidatePort: number | null;
}

/** The speaker (the outbound-speech-dead note §5 candidate 2):
 *  `<audio autoplay>` has nothing calling `.play()` on it, so a WebKit pause
 *  — a backgrounded page, an audio-session interruption — never recovers on
 *  its own. rtc.ts records every edge of that here, because the Mac has no
 *  other way to learn the speaker went silent on a phone it cannot reach. */
export interface PeerAudioEvent {
  kind: 'audio';
  ms: number;
  outcome: 'play_failed' | 'paused_live' | 'resumed';
  /** `DOMException.name`, or the message, when there is one to give */
  reason: string | null;
}

/** Which rule `sampleSelectedPair` fell back to when WebKit never marks a
 *  pair `nominated` — recorded once per page load, the first time a
 *  fallback actually fires, so the buffer never grows quicker than fixing
 *  the actual failure would need. `nominated` succeeding needs no row. */
export interface PairFallbackEvent {
  kind: 'pair_fallback';
  ms: number;
  rule: 'transport' | 'most-bytes';
}

export type PostmortemEvent = PeerStateEvent | PeerStatsEvent | PeerAudioEvent | PairFallbackEvent;

/** Two connections' worth is plenty: a handful of state transitions plus a
 *  ~5s-cadence stats sample over a ~40s connection is ~15 rows each: a
 *  stuck connection cannot flood the log through this. */
const MAX_EVENTS = 60;

let buffer: PostmortemEvent[] = [];

function push(e: PostmortemEvent): void {
  buffer.push(e);
  if (buffer.length > MAX_EVENTS) buffer = buffer.slice(-MAX_EVENTS);
}

export function recordPeerState(conn: string, ice: string): void {
  const last = buffer[buffer.length - 1];
  if (last && last.kind === 'state' && last.conn === conn && last.ice === ice) return;
  push({ kind: 'state', ms: Date.now(), conn, ice });
}

export function recordPeerStats(sample: Omit<PeerStatsEvent, 'kind' | 'ms'>): void {
  push({ kind: 'stats', ms: Date.now(), ...sample });
}

export function recordAudioFault(outcome: PeerAudioEvent['outcome'], reason: string | null): void {
  push({ kind: 'audio', ms: Date.now(), outcome, reason });
}

export function recordPairFallback(rule: PairFallbackEvent['rule']): void {
  push({ kind: 'pair_fallback', ms: Date.now(), rule });
}

/** Hand over everything recorded so far and forget it. Drained exactly
 *  once per connection, by `Connection.bindTransport`'s open. */
export function drainPeerStates(): PostmortemEvent[] {
  const out = buffer;
  buffer = [];
  return out;
}
