/**
 * The peer connection (remote-web-ui R1/R2): a port of vori-server
 * `packages/client/src/rtc/{connection,gather,wakelock}.ts` — one session,
 * two channels (spec §2.2): audio both ways plus the data channel,
 * established non-trickle (ADR 0001) with the phone as offerer (ADR 0004).
 * The phone also creates the data channel: the offerer's channel rides in
 * the offer's SDP, so no negotiation dance.
 *
 * The one deliberate difference from the original: nothing is sent on the
 * channel when it opens. The frame dialect's `hello` belonged to the old
 * client; the state dialect's handshake is `Connection`'s own `have`, sent
 * the moment `bindTransport` gets the channel (transport.ts). Audio is
 * ported unchanged — this project changes what rides the DATA channel.
 *
 * THE CONSTRAINT ADR 0004 LEAVES UNSAID (state-sync T13, f53aa308): every
 * channel this session carries is opened from here, by the phone —
 * `establish()` below and `PairGate.tsx`'s `tryChannelReopen`. The Mac can
 * only close its end and wait (`REMOTE_CHANNEL_REOPEN_S`, T11's reopen); it
 * never calls its own `createDataChannel`, on purpose. `PairGate.tsx` now
 * carries a `pc.ondatachannel` listener so a channel the Mac opened would
 * still be received rather than silently lost, but nothing exercises that
 * path today — the invariant above still holds in practice.
 */

import { drainAudiotel, getNativeSession, recordAudiotelSample, recordLifecycle, setAudiotelPushListener } from './audiotel';
import { pollAnswer, postOffer } from './connect';
import { signOffer, storedDeviceKey } from './device';
import {
  drainPeerStates, recordAudioFault, recordPairFallback, recordPeerState, recordPeerStats,
} from './postmortem';
import type { Paired } from './protocol';
import { isNativeIOSShell } from '../app/platform';
import { useLive } from '../store/live';
import { createJitterEstimator, playoutClock } from '../pages/playoutClock';
// The live half of what `audiotel` already samples: the phone tells the
// Mac about its own path, which the Mac cannot see. A module-level read
// of the app-wide connection, guarded — `rtc.ts` runs inside the pairing
// gate, which mounts before `initConnection` on some paths.
import { connection } from '../connection/connection';

export interface RtcCallbacks {
  onConnectionState(state: RTCPeerConnectionState): void;
}

export interface RtcSession {
  /** the open data channel — the state protocol's transport */
  channel: RTCDataChannel;
  /** the unreliable companion channel (state-sync T8): ping/pong, the
   *  `rx` and `link` reports, and the 12 Hz streams. Null when this peer
   *  predates it. */
  ctl: RTCDataChannel | null;
  /** The peer connection itself, so a channel that dies can be replaced
   *  on the LIVE peer instead of rebuilding ICE (state-sync T11). Nothing
   *  else may touch it: closing it is `closePeer`'s job and its alone. */
  pc: RTCPeerConnection;
  micTrack(): MediaStreamTrack;
  /** Tears down the peer only. Never stops the mic — see the comment above
   *  its implementation in `establish()`. */
  closePeer(): void;
}

export type EstablishOutcome =
  | { ok: true; session: RtcSession }
  | {
      ok: false;
      /**
       * `aborted` is the caller's own `signal` firing — the ladder gave
       * THIS attempt up (a deliberate end, or a caller about to make an
       * attempt of its own) while it was still mid-handshake. It is kept
       * apart from `failed` for one reason: `failed` is a fact about the
       * network that the ladder backs off from, and this is us. The
       * distinction costs nothing and says, in the one log a future
       * investigation will read, whether a peer died of the world or of
       * its own retry.
       */
      reason: 'mic_denied' | 'refused' | 'no_answer' | 'failed' | 'aborted';
      refusal?: string;
    };

// ── the speaker ──────────────────────────────────────────────────────
// One long-lived element: browsers tie audio playback permission to the user
// gesture that started the session, and recreating elements per-connection
// invites autoplay policy trouble on iOS.
let audioEl: HTMLAudioElement | null = null;
let speakerMuted = false;
// The inbound audio track `pc.ontrack` hands the element — kept separately
// because the element's `srcObject` is a `MediaStream`, not the track
// itself, and the telemetry sampler below needs the track's own
// `readyState`/`muted`/`enabled`, not the stream's.
let inboundAudioTrack: MediaStreamTrack | null = null;

// ── native-iOS output gain (iPhone-too-quiet) ──────────────
// vori-ios wraps this page in AVAudioSession `.playAndRecord` with voice
// processing engaged (AudioSession.swift; MicBridge calls
// `setVoiceProcessingEnabled` so the mic can run), which routes the
// session's OUTPUT through iOS's call/voice-chat volume ceiling and AGC —
// a system-level attenuation, not a routing problem (output already
// defaults to the loudspeaker via `.defaultToSpeaker`). Swapping the
// session mode to `.videoChat` (9237a96) lifted that ceiling for the
// built-in speaker/receiver case. The other half of the same family —
// Bluetooth/car audio landing on the phone-call HFP codec instead of A2DP
// whenever this app's recording session is active — was believed fixed at
// the source by `AudioSession.swift`'s `.allowBluetoothA2DP`. It is not: logged
// route samples never once show A2DP. On CarPlay and Bluetooth headsets
// the reply still rides the telephony/HFP path, at that path's own call
// volume, because a `.playAndRecord` session with voice processing on is
// carried as a call regardless of this option. Nothing downstream of the
// OS route can make up for the wrong profile, so this graph still has no
// gain to apply — it is fixed at silence (see `ensurePlaybackGraph`) and
// kept only as scaffolding this shell still needs regardless of level: the
// resume dance around a context WebKit is free to suspend. The element is
// the sole audible output now (fix:) — see `syncOutputRouting`.
//
// The "am I inside the iOS shell" test is `app/platform.ts` now — it was
// written here for the audio routing below, and a second caller (§2.8's
// prohibitions) made one shared definition the right shape rather than two.
// See that file for what the marker is and why it is not a UA sniff.

/** A ramp, not an instant jump, when mute toggles the element's `volume`
 *  (see `setSpeakerMuted`) — short enough to feel immediate, long enough
 *  that the step isn't a click. */
const MUTE_RAMP_SECONDS = 0.03;

let audioCtx: AudioContext | null = null;
let gainNode: GainNode | null = null;
let mediaStreamSource: MediaStreamAudioSourceNode | null = null;

/**
 * Wires the remote MediaStream through GainNode -> destination — ONLY
 * inside the native iOS shell (`isNativeIOSShell`).
 * Everywhere else this returns immediately having touched nothing, so the
 * element keeps playing straight to the system output exactly as it always
 * has: provably a no-op for every non-iOS client, because the graph is
 * never built for them at all, not merely set to unity gain.
 *
 * Takes the stream, not the `<audio>` element: `createMediaElementSource` on
 * an element whose audio comes from `srcObject` (a WebRTC MediaStream, not a
 * URL) is a long-standing WebKit defect — it silently produces NO audio, and
 * it detaches the element from its default output route while doing it, so
 * the failure mode isn't "no boost", it's total silence. `createMediaStreamSource`
 * on the actual stream is the node WebRTC audio is meant to go through. The
 * element is deliberately left alone here — it still owns autoplay and
 * pause-detection (`attemptPlay`, `onSpeakerPaused`), and keeping a stream
 * attached to a *playing* element is part of what keeps the iOS audio
 * session alive — see `syncOutputRouting` for how the two outputs are kept
 * from playing on top of each other.
 *
 * Idempotent about the AudioContext/gain — built once — but always re-run:
 * `ontrack` fires again on renegotiation with a NEW stream, so the old
 * MediaStreamSource is disconnected and a fresh one stitched in rather than
 * stacking a second source onto the same gain node.
 *
 * Echo cancellation: the phone's mic is captured with `echoCancellation:
 * true` (micHold.ts — spec §2.1, "AEC must run where the speaker is, and
 * that is the phone"). iOS implements that constraint with AVAudioSession's
 * voice-processing I/O unit, which derives its far-end reference from
 * whatever the session actually renders to hardware — the physical output —
 * not from a specific DOM node or playback API. The element and this graph
 * share that one AVAudioSession, so the canceller sees the element's audio
 * fine even though the graph itself now renders silence to `ctx.destination`
 * (`gain.gain.value` fixed at 0 — see below); nothing about AEC depended on
 * the graph being the audible side.
 */
function ensurePlaybackGraph(stream: MediaStream): void {
  if (!isNativeIOSShell()) return;

  if (!audioCtx) {
    const Ctor =
      window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return; // no Web Audio here: the element keeps its unmodified, already-working output
    try {
      const ctx = new Ctor();
      const gain = ctx.createGain();
      // Fixed at 0, not `speakerMuted` — the graph is never the audible
      // side (see `syncOutputRouting`, fix: notes/
      // ios-screenoff-diagnosis §5). The element is what needs to reflect
      // mute now, snapped here once since this is the moment it starts
      // being the element's job instead of the graph's.
      gain.gain.value = 0;
      if (audioEl) audioEl.volume = speakerMuted ? 0 : 1;
      // No limiter: the only thing it ever protected against was this
      // node's own 2x boost pushing the signal toward 0dBFS. At unity gain
      // there is nothing of ours for a compressor to catch, and the spec
      // for this fix is explicit that no compression may sit in this path
      // outside the moment it's actually needed — so it isn't built at all,
      // rather than built and left inert.
      gain.connect(ctx.destination);
      ctx.onstatechange = () => {
        if (ctx.state !== 'running') {
          recordAudioFault('paused_live', `playback context ${ctx.state}`);
          useLive.getState().setSpeakerFault(true);
          // Backgrounding the native shell (screen lock, app switch)
          // suspends this context, and nothing else ever resumed it: the
          // Swift side's `resumeAudio` bridge only knows the MIC context in
          // NativeMicScript. The element already carries the sound
          // regardless of this context's state (see `syncOutputRouting`),
          // so a suspended graph here costs nothing audible — asked back
          // anyway since the app declares the `audio` background mode and
          // holds an active AVAudioSession, so a backgrounded resume can
          // genuinely succeed.
          void ctx.resume();
        }
        syncOutputRouting();
      };
      void ctx.resume();
      audioCtx = ctx;
      gainNode = gain;
    } catch (err) {
      // Graph construction failed outright (old WebKit, ...). audioCtx stays
      // null permanently, so `syncOutputRouting` always takes its fallback
      // branch and the element keeps its own, unmodified output — this is
      // the one case where the old "falls back to already-working volume"
      // claim is actually true; a merely-suspended context is the other
      // case, handled below instead of here.
      audioCtx = null;
      gainNode = null;
      recordAudioFault('play_failed', err instanceof Error ? err.message : String(err));
      return;
    }
  }

  if (!audioCtx || !gainNode) return;
  const ctx = audioCtx;
  const gain = gainNode;

  mediaStreamSource?.disconnect();
  try {
    mediaStreamSource = ctx.createMediaStreamSource(stream);
    mediaStreamSource.connect(gain);
  } catch (err) {
    mediaStreamSource = null;
    recordAudioFault('play_failed', err instanceof Error ? err.message : String(err));
  }
  syncOutputRouting();
}

/**
 * The element is the audible output, always — native iOS included. It used
 * to lose that job to the boost graph whenever the graph reached `running`,
 * which meant a `<audio>` element muted for the whole background period:
 * exactly the audible-media lever WebKit uses to decide whether a
 * backgrounded WebContent process gets to keep running, gone (fix:). The
 * graph, where it exists, is wired but silent (`gain.gain.value` fixed at 0 —
 * see `ensurePlaybackGraph`) and never fights the element for the output, so
 * there's nothing left to arbitrate here. Native iOS mute is applied to the
 * element's own `volume` (see `setSpeakerMuted`) rather than `.muted`, so this
 * leaves `.muted` alone whenever a graph is present; everywhere else `.muted`
 * is still the whole mute mechanism.
 */
function syncOutputRouting(): void {
  const el = audioEl;
  if (!el) return;
  if (audioCtx && gainNode) return;
  el.muted = speakerMuted;
}

/**
 * The autoplay gate (outbound-speech-dead note §5 candidate 2):
 * `autoplay = true` is a request, not a guarantee, and nothing ever called
 * `.play()` to back it up. WebKit can pause this element at will — a
 * backgrounded page, an audio-session interruption, the same class of event
 * that killed the native mic the same morning — and with no explicit play
 * call and no listener on the result, that pause is permanent and silent:
 * every future track just arrives on a paused sink. Every place a track
 * lands on this element calls this, and the rejection is caught: an
 * uncaught one here is exactly how the last phone-client bug (the `.catch`
 * missing off the drop path) hid for as long as it did.
 */
function attemptPlay(el: HTMLAudioElement): void {
  // The gain graph (native iOS only — `audioCtx` stays null everywhere
  // else) has its own suspend/interrupt states, same family of WebKit
  // silent-pause as the element itself. Every retry of `.play()` is exactly
  // the right moment to also retry this: both are "make the phone audible
  // again", and this file already funnels every such retry through here.
  void audioCtx?.resume();
  el.play().then(
    () => {
      if (useLive.getState().speakerFault) recordAudioFault('resumed', null);
      useLive.getState().setSpeakerFault(false);
    },
    (err: unknown) => {
      const reason = err instanceof DOMException ? err.name : err instanceof Error ? err.message : null;
      recordAudioFault('play_failed', reason);
      useLive.getState().setSpeakerFault(true);
    },
  );
}

/**
 * The other half of the same gate: a `play()` that resolved can still be
 * paused later by the browser with nothing calling back. `pause` fires for
 * that too, so the one thing to rule out is a pause WE caused — muting
 * never pauses (it's the `muted` attribute, not playback), and the only
 * caller of `.pause()` at all is `speaker()`'s own element never calling
 * it, so any `pause` with a live track behind it is WebKit's doing.
 */
function onSpeakerPaused(): void {
  const el = audioEl;
  const track = (el?.srcObject as MediaStream | null)?.getAudioTracks()[0];
  if (!track || track.readyState !== 'live') return;
  recordAudioFault('paused_live', null);
  useLive.getState().setSpeakerFault(true);
}

/** The boost graph's own resume, kept beside the element's. Returning to
 *  the foreground is the moment a suspended context is certain to be
 *  allowed back, and without this the volume stayed on the unboosted
 *  fallback for as long as WebKit felt like it. A no-op when the graph was
 *  never built (every non-iOS client) or is already running. */
function resumePlaybackGraph(): void {
  if (audioCtx && audioCtx.state !== 'running') void audioCtx.resume();
}

let resumeListenersRegistered = false;

/** Reachable by a tap, not by a reload (standing rule: the user is often on the
 *  phone with no Mac to look at). Registered once — a fresh page visible
 *  again, or literally any tap on the session screen, both retry the same
 *  `.play()` this file already knows how to catch. */
function ensureResumeListeners(): void {
  if (resumeListenersRegistered) return;
  resumeListenersRegistered = true;
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    if (audioEl) attemptPlay(audioEl);
    resumePlaybackGraph();
  });
  document.addEventListener('pointerdown', () => {
    if (audioEl?.paused) attemptPlay(audioEl);
    resumePlaybackGraph();
  });
}

/** The tap-to-resume affordance's own handler (SpeakerFaultBanner) — the
 *  same retry, reachable explicitly rather than waiting for the next
 *  incidental tap or visibility change. */
export function resumeSpeaker(): void {
  if (audioEl) attemptPlay(audioEl);
}

function speaker(): HTMLAudioElement {
  if (!audioEl) {
    audioEl = new Audio();
    audioEl.autoplay = true;
    audioEl.muted = speakerMuted;
    audioEl.addEventListener('pause', onSpeakerPaused);
    document.body.append(audioEl);
    ensureResumeListeners();
    // The gain graph needs the remote MediaStream, which doesn't exist yet
    // at element-creation time — it's built in `pc.ontrack` once the track
    // actually arrives, not here.
  }
  return audioEl;
}

/**
 * Ramps `el.volume` linearly to `target` over `MUTE_RAMP_SECONDS` — the
 * click-free mute path for native iOS now that the element, not the
 * GainNode, is the audible output. `HTMLMediaElement.volume` has no
 * scheduling API of its own (unlike an `AudioParam`), so this steps it by
 * hand via `requestAnimationFrame`.
 */
function rampElementVolume(el: HTMLAudioElement, target: number): void {
  const start = el.volume;
  const startTime = performance.now();
  const durationMs = MUTE_RAMP_SECONDS * 1000;
  const step = (now: number): void => {
    const t = Math.min(1, (now - startTime) / durationMs);
    el.volume = start + (target - start) * t;
    if (t < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

/**
 * Applied before the element exists as well as after — a reload must never
 * silently unmute (spec §8.3), so the persisted value lands here before any
 * remote track can start playing.
 *
 * Native iOS, once the gain graph is carrying the audio: the element's
 * `muted` flag still doesn't gate what's audible (see `syncOutputRouting`),
 * but now neither does the GainNode — the element is the audible side, so
 * mute rides its own `volume`, ramped over `MUTE_RAMP_SECONDS` so toggling
 * mute mid-speech doesn't click. Every other client, and native iOS before
 * the graph is confirmed built, still mutes via the plain element —
 * `syncOutputRouting` is what applies that fallback.
 */
export function setSpeakerMuted(muted: boolean): void {
  speakerMuted = muted;
  if (audioCtx && gainNode && audioEl) {
    rampElementVolume(audioEl, muted ? 0 : 1);
  }
  syncOutputRouting();
}

/** Read-only mirror of the above — chime.ts's two earcons honour it too. */
export function isSpeakerMuted(): boolean {
  return speakerMuted;
}

// ── non-trickle gathering ────────────────────────────────────────────
// Non-trickle ICE (ADR 0001): both sides gather their complete candidate set
// before any SDP leaves the machine.

/**
 * Resolves when candidate gathering finishes. The timeout is a backstop, not
 * a tuning knob: gathering normally completes in well under a second on
 * localhost and a few seconds with STUN/TURN; if something wedges, sending
 * what we have beats hanging the connect forever — an incomplete candidate
 * set can still connect, a never-sent offer cannot.
 */
export function gatherComplete(
  pc: RTCPeerConnection,
  timeoutMs = 5000,
  signal?: AbortSignal,
): Promise<void> {
  if (pc.iceGatheringState === 'complete' || signal?.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(finish, timeoutMs);
    function finish(): void {
      clearTimeout(timer);
      pc.removeEventListener('icegatheringstatechange', check);
      signal?.removeEventListener('abort', finish);
      resolve();
    }
    function check(): void {
      if (pc.iceGatheringState === 'complete') finish();
    }
    pc.addEventListener('icegatheringstatechange', check);
    // Gathering is the one stage with no `await` of its own to interrupt, so
    // an aborted attempt would otherwise sit here for the full backstop. The
    // caller checks `signal.aborted` immediately after, so resolving early
    // costs nothing but ends the wait.
    signal?.addEventListener('abort', finish, { once: true });
  });
}

// ── the wake lock ────────────────────────────────────────────────────
// Screen wake lock — spec §8.1: screen sleep kills the mic on iOS, so a held
// session holds the screen. WebKit only grants `navigator.wakeLock.request`
// under transient user activation (the ~5s window after a tap) or when an
// earlier request on the same document already succeeded under activation
// (it latches). `establish()`'s own call lands 1.5-3.4s and several awaits
// after the tap that started it — long past the window — so PairGate makes
// the FIRST request synchronously inside the tap handler, before any await,
// and this is only the reacquire-on-return dance plus the two paths below
// that have no tap to spend: the lock is auto-released whenever the page is
// backgrounded, and the reconnect ladder / cold-open rejoin call this with
// no user gesture behind them at all.
let lock: WakeLockSentinel | null = null;
let wanted = false;

/** `navigator.userActivation` isn't set in the test stubs, only in a real
 *  browser — read defensively, and `null` means "don't know" rather than
 *  "absent", so the diagnostic line never claims a fact it didn't check. */
function hasActivation(): boolean | null {
  return navigator.userActivation?.isActive ?? null;
}

/** The one line this whole fix hinges on confirming from a real phone:
 *  did the request land, and was activation there to spend. Console only —
 *  there is no general-purpose diagnostic channel to a phone's own log; the
 *  postmortem/clientlog pipe is peer-connection-state-shaped and drains only
 *  on the next channel open, neither of which fits a wake-lock outcome. */
function reportWakeLock(granted: boolean, activation: boolean | null): void {
  console.log(`[wakelock] ${granted ? 'granted' : 'denied'} (activation=${activation ?? 'unknown'})`);
}

async function acquire(): Promise<void> {
  if (!('wakeLock' in navigator)) return; // old browsers: degrade, don't die
  const activation = hasActivation();
  try {
    lock = await navigator.wakeLock.request('screen');
    reportWakeLock(true, activation);
  } catch {
    // Denied (low battery mode, browser policy, or — the common case here —
    // no transient activation and no latch yet). Nothing useful to do; the
    // reconnect ladder treats a killed mic as deliberate interruption anyway.
    reportWakeLock(false, activation);
  }
}

function onVisibility(): void {
  if (wanted && document.visibilityState === 'visible') void acquire();
}

/** The reconnect ladder and the cold-open rejoin both reach `acquire()`
 *  with no tap behind them, so a request made there has nothing to spend
 *  and fails silently forever after. This is the phone's next touch,
 *  wherever it lands, retrying the request only while a lock is still
 *  wanted and not yet held — registered the same way `onVisibility` already
 *  is below, relying on `addEventListener` deduping the identical listener
 *  rather than a code-side guard. */
function onPointerDown(): void {
  if (wanted && !lock) void acquire();
}

export function holdWakeLock(): void {
  wanted = true;
  document.addEventListener('visibilitychange', onVisibility);
  document.addEventListener('pointerdown', onPointerDown);
  void acquire();
}

export function releaseWakeLock(): void {
  wanted = false;
  document.removeEventListener('visibilitychange', onVisibility);
  void lock?.release();
  lock = null;
}

// ── stats sampling (pairstats) ───────────────────────────────────────
// The selected candidate pair's `getStats()` is the only place left to look
// for why the phone's ICE consent checks might be failing from second one
// of every connection — see postmortem.ts. Sampled every ~5s while
// connected (the consent interval) and once more the instant the
// connection fails, so a starved cadence shows up either in the periodic
// trail or in the last gasp, whichever the drop catches mid-sample.
const STATS_SAMPLE_MS = 5000;

/** `RTCTransportStats` isn't in this project's TS lib either — see the pair
 *  cast below for the same reason. Only the one field this needs. */
interface TransportStatsShape {
  type: string;
  selectedCandidatePairId?: string;
}

let pairFallbackLogged = false;

/**
 * Four connections reached `conn: connected` and shipped zero
 * `peer_client_stats` rows between them — a 50s connection should ship
 * ~10. The suspected cause (outbound-speech-dead note §5): this phone's
 * WebKit never marks a `candidate-pair` `nominated`, so the `.find` below
 * always missed and the sampler produced nothing, silently, from the first
 * connection on. Two fallbacks, in the order they're trustworthy: the pair
 * the active transport actually has selected, then — if even that report is
 * missing — the `succeeded` pair carrying the most bytes, since a starved
 * pair carries none. Which rule fired is worth knowing on its own, so it is
 * recorded once (`recordPairFallback`), the first time a fallback is
 * actually needed, rather than on every 5s sample.
 */
function selectPair(
  pairs: RTCIceCandidatePairStats[],
  report: RTCStatsReport,
): { pair: RTCIceCandidatePairStats; rule: 'nominated' | 'transport' | 'most-bytes' } | null {
  const nominated = pairs.find((r) => r.type === 'candidate-pair' && r.nominated);
  if (nominated) return { pair: nominated, rule: 'nominated' };

  const transport = Array.from(report.values()).find(
    (r): r is TransportStatsShape => (r as { type?: string }).type === 'transport',
  );
  const viaTransport = transport?.selectedCandidatePairId
    ? pairs.find((r) => r.id === transport.selectedCandidatePairId)
    : undefined;
  if (viaTransport) return { pair: viaTransport, rule: 'transport' };

  const succeeded = pairs.filter((r) => r.state === 'succeeded');
  if (succeeded.length === 0) return null;
  const busiest = succeeded.reduce((best, r) =>
    (r.bytesSent ?? 0) + (r.bytesReceived ?? 0) > (best.bytesSent ?? 0) + (best.bytesReceived ?? 0) ? r : best,
  );
  return { pair: busiest, rule: 'most-bytes' };
}

async function sampleSelectedPair(pc: RTCPeerConnection): Promise<void> {
  let report: RTCStatsReport;
  try {
    report = await pc.getStats();
  } catch {
    return; // a closed connection can reject getStats(); nothing to sample
  }
  // `RTCIceCandidateStats` (the type of a candidate report) isn't in this
  // project's TS lib, and `.find`'s assignment (unlike a closure-mutated
  // `let`) narrows cleanly through the `if (!pair) return` below.
  const pairs = Array.from(report.values()) as RTCIceCandidatePairStats[];
  const selected = selectPair(pairs, report);
  if (!selected) return;
  const { pair, rule } = selected;
  if (rule !== 'nominated' && !pairFallbackLogged) {
    pairFallbackLogged = true;
    recordPairFallback(rule);
  }
  // `RTCIceCandidateStats` isn't in this project's TS lib (same reason as the
  // casts above), and `address` shipped as `ip` on older WebKit — read both.
  type CandidateShape = {
    candidateType?: string;
    protocol?: string;
    address?: string;
    ip?: string;
    port?: number;
  };
  const local = report.get(pair.localCandidateId) as CandidateShape | undefined;
  const remote = report.get(pair.remoteCandidateId) as CandidateShape | undefined;
  recordPeerStats({
    state: pair.state ?? null,
    requestsSent: pair.requestsSent ?? null,
    requestsReceived: pair.requestsReceived ?? null,
    responsesSent: pair.responsesSent ?? null,
    responsesReceived: pair.responsesReceived ?? null,
    consentRequestsSent: pair.consentRequestsSent ?? null,
    bytesSent: pair.bytesSent ?? null,
    bytesReceived: pair.bytesReceived ?? null,
    currentRoundTripTime: pair.currentRoundTripTime ?? null,
    localCandidateType: local?.candidateType ?? null,
    remoteCandidateType: remote?.candidateType ?? null,
    protocol: local?.protocol ?? null,
    localCandidateAddress: local?.address ?? local?.ip ?? null,
    localCandidatePort: local?.port ?? null,
    remoteCandidateAddress: remote?.address ?? remote?.ip ?? null,
    remoteCandidatePort: remote?.port ?? null,
  });
}

/**
 * Tell the Mac what kind of path this is and what it sounds like
 * (state-sync T8). Both facts are already sampled for the post-mortem
 * log; this is the live copy, once a second, on the control channel.
 *
 * `relay` is the only answer that changes anything: a relayed pair sits
 * behind coturn's own 64 kbps policer, which drops packets without
 * caring whether they were audio or a tasks board, so it is the one path
 * where the Mac has to ration what it offers. host/srflx/prflx are all
 * "direct" for that purpose.
 *
 * Failure here is silent on purpose: a missing stat, a closed connection
 * and a channel that just went away all mean the Mac keeps its last
 * budget, which is the safe direction.
 */
function reportLinkToMac(pc: RTCPeerConnection, conceal: number | null, j: number | null = null): void {
  void (async () => {
    try {
      const report = await pc.getStats();
      const pairs = Array.from(report.values()) as RTCIceCandidatePairStats[];
      const selected = selectPair(pairs, report);
      if (!selected) return;
      const local = report.get(selected.pair.localCandidateId) as
        { candidateType?: string } | undefined;
      const remote = report.get(selected.pair.remoteCandidateId) as
        { candidateType?: string } | undefined;
      const relayed = local?.candidateType === 'relay' || remote?.candidateType === 'relay';
      connection?.reportLink(relayed ? 'relay' : 'direct', conceal, j);
    } catch {
      // the Mac keeps its last budget, which is the safe direction
    }
  })();
}

// ── audio telemetry (audiotel) ──────────────────────────────────────
// Whether the phone actually played what the Mac sent it — see
// audiotel.ts's module doc for why this exists. Ticks every second while a
// peer connection exists, cheap enough to leave on always: one `getStats()`
// call already happens on this same connection every 5s for `pairstats`,
// and reading a handful of element/context properties costs nothing.
const AUDIOTEL_SAMPLE_MS = 1000;

/** `RTCInboundRtpStreamStats` isn't fully in this project's TS lib (same
 *  reason `TransportStatsShape` exists above) — only the fields this needs,
 *  and only the audio one: `kind`/`mediaType` because both names have
 *  shipped across browser versions for the same field. */
interface InboundAudioStatsShape {
  type: string;
  kind?: string;
  mediaType?: string;
  packetsReceived?: number;
  bytesReceived?: number;
  concealedSamples?: number;
  totalSamplesReceived?: number;
  audioLevel?: number;
  /** cumulative seconds samples spent in the jitter buffer (htmlpad §4.5) */
  jitterBufferDelay?: number;
  jitterBufferEmittedCount?: number;
}

/** The phone's playout lag `J` (htmlpad §4.5), from the same once-a-second
 *  `inbound-rtp` sample: what the page's cues and the karaoke subtract from
 *  the Mac's clock, and what the Mac subtracts from `played` at a cut. */
const jitter = createJitterEstimator();

function playoutLag(stats: Omit<InboundAudioStatsShape, 'type'>): number {
  const out = (audioCtx as (AudioContext & { outputLatency?: number }) | null)?.outputLatency;
  const j = jitter.sample(stats, out);
  playoutClock.setLag(j);
  return j;
}

async function sampleInboundAudioStats(pc: RTCPeerConnection): Promise<Omit<InboundAudioStatsShape, 'type'>> {
  try {
    const report = await pc.getStats();
    const row = Array.from(report.values()).find(
      (r): r is InboundAudioStatsShape =>
        (r as { type?: string }).type === 'inbound-rtp' &&
        ((r as { kind?: string }).kind === 'audio' || (r as { mediaType?: string }).mediaType === 'audio'),
    );
    return row ?? {};
  } catch {
    return {}; // a closed connection can reject getStats(); nothing to sample
  }
}

/** Concealment since the previous sample, or null before there are two.
 *  A RATIO over the interval, not the lifetime figure: the cumulative one
 *  barely moves after a bad minute and would leave the Mac's budget
 *  halved for the rest of the session. */
let lastConceal: { concealed: number; total: number } | null = null;

function concealDelta(stats: Omit<InboundAudioStatsShape, 'type'>): number | null {
  const concealed = stats.concealedSamples;
  const total = stats.totalSamplesReceived;
  if (typeof concealed !== 'number' || typeof total !== 'number') return null;
  const previous = lastConceal;
  lastConceal = { concealed, total };
  if (!previous) return null;
  const dTotal = total - previous.total;
  const dConcealed = concealed - previous.concealed;
  if (dTotal <= 0) return null;
  return Math.max(0, Math.min(1, dConcealed / dTotal));
}

async function sampleAudiotel(pc: RTCPeerConnection, mic: MediaStreamTrack): Promise<void> {
  const el = audioEl;
  const track = inboundAudioTrack;
  const stats = await sampleInboundAudioStats(pc);
  const native = getNativeSession();
  // The same sample, told to the Mac live rather than only written into
  // the post-mortem log (state-sync T8). The Mac cannot see either of
  // these facts about its own connection: which candidate pair the phone
  // selected, and whether what it sent is being heard with gaps in it.
  reportLinkToMac(pc, concealDelta(stats), playoutLag(stats));
  recordAudiotelSample({
    ctxState: audioCtx?.state ?? null,
    elMuted: el?.muted ?? null,
    elPaused: el?.paused ?? null,
    elVolume: el?.volume ?? null,
    elReadyState: el?.readyState ?? null,
    elHasSrc: el ? !!el.srcObject : null,
    // `setSinkId`/`sinkId` (output-device selection) is a Chrome-only API —
    // iOS Safari (and therefore every path in this app) exposes nothing
    // here at all. Read defensively and report `null` honestly rather than
    // pretending the platform answered.
    sinkId: (el as unknown as { sinkId?: string } | null)?.sinkId ?? null,
    visibility: typeof document !== 'undefined' ? document.visibilityState : null,
    micLive: mic.readyState === 'live',
    trackReadyState: track?.readyState ?? null,
    trackMuted: track?.muted ?? null,
    trackEnabled: track?.enabled ?? null,
    packetsReceived: stats.packetsReceived ?? null,
    bytesReceived: stats.bytesReceived ?? null,
    concealedSamples: stats.concealedSamples ?? null,
    totalSamplesReceived: stats.totalSamplesReceived ?? null,
    audioLevel: stats.audioLevel ?? null,
    nativeCategory: native?.category ?? null,
    nativeMode: native?.mode ?? null,
    nativeRoute: native?.route ?? null,
  });
}

/** Sends whatever `audiotel.ts` is holding, over the channel this
 *  connection owns. Registered as the buffer's push listener for the
 *  lifetime of the connection (see `establish`/`closePeer` below), so a
 *  lifecycle event fires this the instant it happens rather than waiting
 *  for the next tick — and the tick itself calls it too, which is what
 *  gives the Mac a steady one-row-per-second trail instead of only the
 *  moments something changed. */
function flushAudiotel(channel: RTCDataChannel): void {
  const events = drainAudiotel();
  if (!events.length || channel.readyState !== 'open') return;
  try {
    channel.send(JSON.stringify({ type: 'clientlog', events }));
  } catch {
    // a channel that closed between the readyState check and the send is
    // the same "nothing to do" as any other dead transport
  }
}

/**
 * Ships the post-mortem trail (state edges, `stats` samples) over the live
 * channel as it is recorded. It used to leave only on the NEXT connection's
 * open, and a page that reconnects never — a fresh load starts with an empty
 * buffer — so a peer that stayed up logged no `peer_client_stats` at all,
 * and only the pair that happened to die was ever seen (F9). A channel that
 * is not open keeps the trail where it is, for that reconnect drain.
 */
export function flushPeerStats(channel: Pick<RTCDataChannel, 'readyState' | 'send'>): void {
  if (channel.readyState !== 'open') return;
  const events = drainPeerStates();
  if (!events.length) return;
  try {
    channel.send(JSON.stringify({ type: 'clientlog', events }));
  } catch {
    // closed between the check and the send: nothing to do, same as above
  }
}

let audiotelListenersRegistered = false;

/** `document.visibilityState` cannot tell a backgrounded app from a locked
 *  screen — both read `hidden` on iOS Safari, which is exactly why the
 *  native-only `native_screen_locked`/`native_app_background` events in
 *  `audiotel.ts` matter: they are the only signal that actually
 *  distinguishes the two. This listener is the honest, works-everywhere
 *  fallback underneath that. `pagehide`/`pageshow` are bfcache signals
 *  WebKit can fire independently of `visibilitychange`. */
function ensureAudiotelListeners(): void {
  if (audiotelListenersRegistered) return;
  audiotelListenersRegistered = true;
  document.addEventListener('visibilitychange', () => {
    recordLifecycle(document.visibilityState === 'hidden' ? 'page_hidden' : 'page_visible');
  });
  window.addEventListener('pagehide', () => recordLifecycle('page_pagehide'));
  window.addEventListener('pageshow', () => recordLifecycle('page_pageshow'));
}

// ── proving the connection ───────────────────────────────────────────
// THE NINE-HOUR LOCKOUT. `establish()` used to resolve `ok` the
// instant `setRemoteDescription` returned — before ICE had sent a single
// packet. The ladder read that as success and called `stop()`. About a
// second later ICE started, and sixty-three seconds after that it failed;
// by then there was no ladder left to catch it, and PairGate's
// `liveSession()` reads a frozen screen with no grace pending as "already
// committed", so the late `failed` was discarded too. The phone sent its
// no further offer, the Mac answered an empty room until its session expired,
// and the only way out was to force-quit the app.
//
// So an answer is no longer success. Success is ICE `connected` AND the
// data channel open — the two facts that together mean packets can move.
// Anything else resolves `failed`, which is the ladder's business as usual.
// The budget: every connection that worked reached
// `connected` within about two seconds of the answer, and every one that
// did not took 60-63 s to say so (a 39.75 s WebKit STUN timeout plus the
// re-gather behind it). 20 s sits an order of magnitude above the first and
// well below the second — a path that is going to work has had ten times
// the time it has ever needed, and a path that is not going to work costs
// one ladder rung instead of a minute of a frozen screen.
const PROVE_TIMEOUT_MS = 20_000;

/**
 * Resolve true when this peer can actually carry traffic, false when it
 * demonstrably cannot or takes too long to say. Never rejects, and always
 * detaches its listeners — a stranded listener on a closed peer is how the
 * ladder ends up with two generations of callbacks.
 */
export function proveConnection(
  pc: RTCPeerConnection,
  channel: RTCDataChannel,
  timeoutMs: number = PROVE_TIMEOUT_MS,
  signal?: AbortSignal,
): Promise<boolean> {
  const live = (): boolean =>
    pc.connectionState === 'connected' && channel.readyState === 'open';
  // `closed` is in the dead set as well as `failed`: a peer closed under us
  // mid-prove is not going to open, and waiting out the timeout for it just
  // delays the retry that fixes it.
  const dead = (): boolean =>
    pc.connectionState === 'failed' || pc.connectionState === 'closed'
    || channel.readyState === 'closed' || channel.readyState === 'closing';
  if (live()) return Promise.resolve(true);
  if (dead()) return Promise.resolve(false);
  // Aborted before we started waiting: resolve false without arming anything.
  // `establish` is checking the signal too, so this is belt-and-braces — but
  // it is the difference between a peer that is closed now and one that is
  // closed one timeout from now, and only the first is safe while a fresh
  // offer is being posted.
  if (signal?.aborted) return Promise.resolve(false);

  return new Promise<boolean>((resolve) => {
    let settled = false;
    const timer = setTimeout(() => finish(false), timeoutMs);
    function finish(ok: boolean): void {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      pc.removeEventListener('connectionstatechange', check);
      channel.removeEventListener('open', check);
      channel.removeEventListener('close', check);
      channel.removeEventListener('error', check);
      signal?.removeEventListener('abort', onAbort);
      resolve(ok);
    }
    // An ended attempt must not leave its peer proving itself for the
    // remaining time on the clock — see `establish`'s abort comment: those
    // are exactly the seconds in which a new offer and this old peer would
    // both be live at the same Mac.
    function onAbort(): void { finish(false); }
    function check(): void {
      if (live()) finish(true);
      else if (dead()) finish(false);
    }
    // `addEventListener`, not the `on*` properties: `establish` already owns
    // `pc.onconnectionstatechange` (the stats sampler and the caller's own
    // callback hang off it) and assigning here would silently replace it.
    pc.addEventListener('connectionstatechange', check);
    channel.addEventListener('open', check);
    channel.addEventListener('close', check);
    channel.addEventListener('error', check);
    signal?.addEventListener('abort', onAbort, { once: true });
    check();
  });
}

// ── establish ────────────────────────────────────────────────────────

/**
 * `turn.urls` (netswitch) can now carry both a `stun:` and a `turn:` URL in
 * one list. Per the WebRTC spec `username`/`credential` are only meaningful
 * on a `turn:`/`turns:` entry, and an entry that mixes schemes with
 * credentials attached is at best poorly supported — WebKit has historically
 * thrown on it, and Safari on iOS is the only browser this runs on. Splitting
 * by scheme is correct under the spec regardless of which browser parses it,
 * so it is done unconditionally rather than gated on detecting the mix.
 * Today's single-scheme (`turn:` only) credential still produces exactly the
 * one entry it always has.
 */
export function iceServersFromTurn(turn: Paired['turn']): RTCIceServer[] {
  if (!turn) return [];
  // Trimmed before matching. The server splits `VORI_TURN_URLS` on `,` and
  // does not trim (`config.ts`), so one space after a comma in
  // `/etc/vori/env` — a file humans edit — produces ` turn:…`, which
  // matches neither filter and vanishes from both entries. Losing the
  // `turn:` url that way leaves the phone with no relay and no error.
  const urls = turn.urls.map((u) => u.trim()).filter((u) => u.length > 0);
  const stunUrls = urls.filter((u) => u.startsWith('stun:') || u.startsWith('stuns:'));
  const turnUrls = urls.filter((u) => u.startsWith('turn:') || u.startsWith('turns:'));
  const servers: RTCIceServer[] = [];
  if (stunUrls.length > 0) servers.push({ urls: stunUrls });
  if (turnUrls.length > 0) {
    servers.push({ urls: turnUrls, username: turn.username, credential: turn.password });
  }
  return servers;
}

/**
 * From a successful pair to an open data channel. The mic track is the
 * caller's — acquired once, up in `micHold.ts`, and handed down here rather
 * than fetched fresh (freeze-reconnect §4.1: the peer dying used to take the
 * microphone with it, and this is the fix). `micMuted` is applied to the
 * track BEFORE it is added to the connection — a reload must never silently
 * unmute (spec §8.3).
 */
export async function establish(
  paired: Paired,
  mic: MediaStreamTrack,
  micMuted: boolean,
  cb: RtcCallbacks,
  {
    /** How long to wait for the connection to prove itself. An option only
     *  so a test can run the wait in milliseconds; every caller in the app
     *  takes the default. */
    proveTimeoutMs = PROVE_TIMEOUT_MS,
    /**
     * The ladder's signal (see `DriverDeps.attempt`): it fires when THIS
     * attempt has been given up on, and everything below stops on it.
     * This is the half of the storm that was inside a single
     * attempt. The ladder could not cancel an `await`, so an attempt the
     * ladder had already replaced carried on through its full 30 s answer
     * poll and its 20 s prove — holding the Mac's peer open the whole time
     * — while the retry it did not know about posted a second offer at the
     * same Mac. The Mac supersedes on a new offer, so the pair being
     * closed here by us is the pair that may have been the one to connect.
     * With the signal, an abandoned attempt closes its peer at once and
     * resolves `aborted`, which is why the ladder can honestly say there is
     * only ever one offer in the air.
     */
    signal,
  }: { proveTimeoutMs?: number; signal?: AbortSignal } = {},
): Promise<EstablishOutcome> {
  mic.enabled = !micMuted;
  // Already ended before it began — the ladder can hand out an attempt whose
  // signal fired while its own rung was being taken. Building a peer for it
  // would be the storm in miniature: an offer posted for a connection nobody
  // is waiting for.
  if (signal?.aborted) return { ok: false, reason: 'aborted' };

  const pc = new RTCPeerConnection({
    iceServers: iceServersFromTurn(paired.turn),
  });

  // Deliberately NOT `releaseWakeLock()`, and — freeze-reconnect §4.1 —
  // deliberately NOT `mic.stop()` either. This `closePeer` runs on a DROP as
  // well as on a deliberate end, and a drop must tear down only the peer:
  // releasing the screen lock there lets the phone sleep at the one moment
  // the page must stay alive to reconnect (the second
  // reconnect's answer-poll stopped dead at attempt 15 of 30 and never
  // resumed, because the phone had slept), and releasing the mic there is
  // the exact defect this design exists to end — a phone in a car handed the
  // mic straight to the car radio for the two-odd seconds of a rebuild. The
  // wake lock and the mic are both the GATE's to let go of, on the paths
  // that end the session for good: a deliberate end, and unmount.
  let statsTimer: ReturnType<typeof setInterval> | null = null;
  const stopStatsSampling = (): void => {
    if (statsTimer !== null) {
      clearInterval(statsTimer);
      statsTimer = null;
    }
  };

  // Ordered and reliable, the channel's defaults — the in-order, non-split
  // delivery the state protocol already relies on from a WebSocket (R1).
  // Shell frames are binary and land as ArrayBuffer, the shape
  // Connection branches on before parsing.
  const channel = pc.createDataChannel('vori');
  channel.binaryType = 'arraybuffer';

  // The SECOND channel (state-sync T8), on the same association and
  // therefore costing no extra ICE, no extra TURN allocation and no
  // renegotiation. Unordered with no retransmits, for exactly the traffic
  // that is idempotent or re-published: ping/pong, the cumulative `rx`
  // report, the once-a-second `link` report, and the 12 Hz level and
  // pairing streams coming the other way.
  //
  // Why it earns its keep: on the bulk channel a pong sits behind
  // whatever message SCTP has already chunked, and until the sender's
  // window existed that could be a megabyte. The phone then counted two
  // missed pongs and tore down a peer whose ICE was up and whose audio
  // was flowing. This is a door that cannot be blocked by bulk.
  //
  // An old Mac never opens it from its side and simply never sends
  // anything down it; a new Mac falls back to bulk if it is not there.
  const ctl = pc.createDataChannel('vori-ctl', { ordered: false, maxRetransmits: 0 });
  ctl.binaryType = 'arraybuffer';

  // Runs for the life of this peer, independent of `pc.connectionState` —
  // unlike `pairstats` this needs to see the seconds BEFORE `connected` too
  // (a graph that never gets there is exactly the failure being hunted).
  ensureAudiotelListeners();
  setAudiotelPushListener(() => flushAudiotel(channel));
  void sampleAudiotel(pc, mic).then(() => flushAudiotel(channel));
  const audiotelTimer: ReturnType<typeof setInterval> = setInterval(() => {
    void sampleAudiotel(pc, mic).then(() => flushAudiotel(channel));
  }, AUDIOTEL_SAMPLE_MS);

  const closePeer = (): void => {
    stopStatsSampling();
    clearInterval(audiotelTimer);
    setAudiotelPushListener(null);
    inboundAudioTrack = null;
    // the desk plays its own audio: no lag to correct for once the phone
    // is not the one listening
    jitter.reset();
    playoutClock.setLag(0);
    pc.close();
  };

  pc.addTrack(mic, new MediaStream([mic]));
  pc.ontrack = (e) => {
    const el = speaker();
    const stream = e.streams[0] ?? new MediaStream([e.track]);
    inboundAudioTrack = stream.getAudioTracks()[0] ?? e.track;
    el.srcObject = stream;
    // Native iOS only — wires `stream` through the gain graph (see
    // `ensurePlaybackGraph`). Every other client returns from this having
    // built nothing, so the element above is the whole story for them.
    ensurePlaybackGraph(stream);
    // `autoplay` is only a request — see attemptPlay's own comment — and
    // every reconnect reaches this line with no user gesture behind it.
    attemptPlay(el);
  };
  // Both listeners, and both recorded: `iceConnectionState` moves first and
  // distinguishes a transient `disconnected` from a real `failed`, which is
  // exactly the distinction no drop analysis has been able to make yet.
  // `connectionState` is what the ladder acts on and is recorded alongside
  // it so the two can be read against each other.
  const note = () => recordPeerState(pc.connectionState, pc.iceConnectionState);
  note();
  pc.oniceconnectionstatechange = note;
  pc.onconnectionstatechange = () => {
    note();
    if (pc.connectionState === 'connected') {
      if (statsTimer === null) statsTimer = setInterval(
        () => void sampleSelectedPair(pc).then(() => flushPeerStats(channel)),
        STATS_SAMPLE_MS,
      );
    } else if (pc.connectionState === 'failed') {
      stopStatsSampling();
      void sampleSelectedPair(pc); // the last gasp — may catch the pair mid-starve
    } else {
      stopStatsSampling();
    }
    cb.onConnectionState(pc.connectionState);
  };

  await pc.setLocalDescription(await pc.createOffer());
  await gatherComplete(pc, undefined, signal);
  if (signal?.aborted) {
    closePeer();
    return { ok: false, reason: 'aborted' };
  }

  // ADR 0034 (Astra H1): the offer is signed with the device key over the
  // nonce this attempt's pair/rejoin just returned, so a copied credential
  // alone can no longer hand the Mac an SDP. No key (a wiped IndexedDB) posts
  // unsigned, exactly as before, rather than newly failing here — the relay
  // decides what that is worth.
  const sdp = pc.localDescription!.sdp;
  const key = await storedDeviceKey();
  const proof = key === null ? undefined : await signOffer(key, paired.nonce, sdp);
  const posted = await postOffer(paired.credential, sdp, proof);
  if (!posted.ok) {
    closePeer();
    // Two overlapping attempts (storm class): the older one's
    // offer is signed over a nonce the newer rejoin has already rotated, so
    // the relay refuses it. That refusal belongs to an attempt the ladder
    // has given up on, and `refused` is the outcome that ends a ladder.
    if (signal?.aborted) return { ok: false, reason: 'aborted' };
    return { ok: false, reason: 'refused', refusal: posted.refusal };
  }

  const answer = await pollAnswer(paired.credential, { signal });
  if (!answer.ok) {
    closePeer();
    // A poll we ended ourselves is not the server refusing anything — and
    // `refused` is the outcome that clears the stored credential upstream.
    if (answer.aborted || signal?.aborted) return { ok: false, reason: 'aborted' };
    return { ok: false, reason: 'refused', refusal: answer.refusal };
  }
  if (answer.value === null) {
    closePeer();
    return { ok: false, reason: 'no_answer' };
  }

  try {
    await pc.setRemoteDescription({ type: 'answer', sdp: answer.value });
  } catch {
    closePeer();
    return { ok: false, reason: 'failed' };
  }
  // Past this point the peer is complete and the Mac has answered it: the
  // only thing left is to find out whether it carries traffic. An abort here
  // closes it — see the `proveConnection` comment for why an ended attempt
  // does not get to keep a Mac-side peer open while a new offer is posted.
  if (signal?.aborted) {
    closePeer();
    return { ok: false, reason: 'aborted' };
  }

  holdWakeLock();

  const proven = await proveConnection(pc, channel, proveTimeoutMs, signal);
  if (!proven) {
    closePeer();
    if (signal?.aborted) return { ok: false, reason: 'aborted' };
    return { ok: false, reason: 'failed' };
  }

  return { ok: true, session: { channel, ctl, pc, micTrack: () => mic, closePeer } };
}
