/**
 * Phone-side audio telemetry (the headset/backgrounding silence
 * report): the Mac can see its own half perfectly — a `sink_play` queues the
 * speech, `sink_recv` drains it at 50 frames/sec — and still has no way to
 * know whether the phone that received it made any sound. The symptoms are
 * total silence with no headset, flaky failures with Bluetooth earbuds and the screen
 * off, and reliable failure with the app merely backgrounded. Every one of
 * those conditions has also, at least once, worked. That inconsistency is
 * the diagnosis already: a race cannot be pinned down by a single retelling,
 * it needs a time series that lines up against the Mac's own log.
 *
 * This is that series. A small ring buffer at module scope, exactly
 * `postmortem.ts`'s shape (separate buffer, though — these tick every
 * second and would drown the connection-postmortem rows if they shared one),
 * filled by `rtc.ts`'s periodic sampler and by a handful of event listeners,
 * and drained the moment anything is pushed rather than waiting for the
 * next connection to open: a live time series is the entire point, so a
 * sample that sits in the buffer until reconnect is a sample that arrived
 * too late to be useful.
 *
 * `rtc.ts` owns *when* to sample (it holds the `AudioContext`, the
 * `<audio>` element, the peer connection and the tracks); this module owns
 * *what a sample looks like* and the wire shape, matching how `postmortem.ts`
 * splits the same two concerns.
 *
 * The native shell (vori-ios) has one signal nothing in a web page can see
 * at all: `AVAudioSession`'s category, mode and current output route, and —
 * the reason `sink_play` on the Mac can be true while the phone never wanted
 * to fetch it — WHICH lifecycle transition happened. A backgrounded app and
 * a locked screen look identical to `document.visibilityState` (both read
 * `hidden`); the "screen locked" signal here only exists at all because
 * Swift can tell the two apart (`protectedDataWillBecomeUnavailable` fires
 * on lock, independent of foreground/background) and reports it in over the
 * same bridge NativeMicScript already uses for the microphone side.
 */

export type LifecycleTransition =
  | 'page_hidden'
  | 'page_visible'
  | 'page_pagehide'
  | 'page_pageshow'
  | 'native_app_background'
  | 'native_app_foreground'
  | 'native_screen_locked'
  | 'native_screen_unlocked';

/** One reading of everything on the phone that could plausibly be why sound
 *  did or did not reach an ear. Every field is nullable because most of them
 *  do not exist yet in the seconds before the peer connection has a track,
 *  and a sample that reports "unknown" honestly is worth more than one that
 *  fakes a zero. */
export interface AudioTelemetrySample {
  kind: 'audiotel';
  /** wall-clock ms, the same clock the Mac and the server log in */
  ms: number;

  /** the native-iOS-only boost graph (`rtc.ts`'s `ensurePlaybackGraph`) —
   *  always null on every other client, because the graph is never built */
  ctxState: AudioContextState | null;

  /** the one long-lived `<audio>` element everything plays through */
  elMuted: boolean | null;
  elPaused: boolean | null;
  elVolume: number | null;
  elReadyState: number | null;
  elHasSrc: boolean | null;

  /** `HTMLMediaElement.sinkId` / `setSinkId` — a real signal on desktop
   *  Chrome, but iOS Safari implements neither: this is `null` on every
   *  iPhone by platform limitation, not a bug in the sampler. Recorded
   *  anyway so a `null` here reads as "iOS", not as "the code forgot to
   *  ask". */
  sinkId: string | null;

  visibility: DocumentVisibilityState | null;

  /** the phone's own mic capture (`getUserMedia`, or the native bridge's
   *  synthetic track standing in for it) */
  micLive: boolean | null;

  /** the inbound WebRTC audio track — the thing `pc.ontrack` handed the
   *  `<audio>` element */
  trackReadyState: MediaStreamTrackState | null;
  trackMuted: boolean | null;
  trackEnabled: boolean | null;

  /** inbound-rtp `getStats()`, audio kind. `audioLevel` and
   *  `totalSamplesReceived` are what separate "nothing arrived" from
   *  "arrived silent" from "arrived with real signal and still wasn't
   *  heard" — see the module doc. */
  packetsReceived: number | null;
  bytesReceived: number | null;
  concealedSamples: number | null;
  totalSamplesReceived: number | null;
  audioLevel: number | null;

  /** Swift's `AVAudioSession`, bridged in via `reportNativeSession` below.
   *  Null on every non-native client and on native before the first report
   *  lands. */
  nativeCategory: string | null;
  nativeMode: string | null;
  nativeRoute: string | null;
}

export interface LifecycleEvent {
  kind: 'lifecycle';
  ms: number;
  transition: LifecycleTransition;
}

export type AudiotelEvent = AudioTelemetrySample | LifecycleEvent;

/** A minute at the 1s tick, plus headroom for lifecycle events landing in
 *  the same second — generous, because unlike the postmortem buffer this
 *  one is drained continuously (see `flush` in rtc.ts) and rarely holds
 *  more than one or two rows at a time. Only a genuinely wedged send path
 *  would ever approach the cap. */
const MAX_EVENTS = 120;

let buffer: AudiotelEvent[] = [];

/** Called after every push, by whoever currently owns a channel to send on
 *  (`rtc.ts`, once the phone's data channel exists). Unset — e.g. before a
 *  connection or after one closes — pushes just accumulate for the next
 *  tick or the next connection, same as the postmortem buffer already
 *  does. */
let onPush: (() => void) | null = null;

export function setAudiotelPushListener(fn: (() => void) | null): void {
  onPush = fn;
}

function push(e: AudiotelEvent): void {
  buffer.push(e);
  if (buffer.length > MAX_EVENTS) buffer = buffer.slice(-MAX_EVENTS);
  onPush?.();
}

export function recordAudiotelSample(sample: Omit<AudioTelemetrySample, 'kind' | 'ms'>): void {
  push({ kind: 'audiotel', ms: Date.now(), ...sample });
}

/** Dedups on repeat, like `recordPeerState` — a held-open page firing the
 *  same `visibilitychange` twice is not news the second time. */
export function recordLifecycle(transition: LifecycleTransition): void {
  const last = buffer[buffer.length - 1];
  if (last && last.kind === 'lifecycle' && last.transition === transition) return;
  push({ kind: 'lifecycle', ms: Date.now(), transition });
}

/** Hand over everything recorded so far and forget it. Unlike
 *  `drainPeerStates` this is called continuously (every tick, and every
 *  push in between), not just once per connection. */
export function drainAudiotel(): AudiotelEvent[] {
  const out = buffer;
  buffer = [];
  return out;
}

// ── the native bridge ────────────────────────────────────────────────
// AVAudioSession's category/mode/route, and the two lifecycle transitions a
// web page cannot tell apart on its own (see the module doc). Swift calls
// these directly — `window.__voriAudiotel.reportX(...)` — the same shape as
// NativeMicScript's `window.__voriNative`, kept as a separate global because
// this bridge is about playback diagnostics, not microphone capture, and the
// two have no reason to share a namespace.

interface NativeSession {
  category: string | null;
  mode: string | null;
  route: string | null;
}

let nativeSession: NativeSession | null = null;

export function getNativeSession(): NativeSession | null {
  return nativeSession;
}

const KNOWN_NATIVE_TRANSITIONS: ReadonlySet<string> = new Set([
  'native_app_background', 'native_app_foreground',
  'native_screen_locked', 'native_screen_unlocked',
]);

declare global {
  interface Window {
    __voriAudiotel?: {
      reportLifecycle(transition: string): void;
      reportNativeSession(info: { category?: string | null; mode?: string | null; route?: string | null }): void;
    };
  }
}

function installNativeBridge(): void {
  if (typeof window === 'undefined') return;
  window.__voriAudiotel = {
    reportLifecycle(transition: string) {
      if (KNOWN_NATIVE_TRANSITIONS.has(transition)) recordLifecycle(transition as LifecycleTransition);
    },
    reportNativeSession(info) {
      nativeSession = {
        category: info.category ?? null,
        mode: info.mode ?? null,
        route: info.route ?? null,
      };
    },
  };
}

installNativeBridge();
