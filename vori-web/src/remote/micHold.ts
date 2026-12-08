/**
 * The microphone's owner (freeze-reconnect §4.1).
 *
 * The defect this exists to end: a dropped peer connection used to release
 * the microphone. `rtc.ts`'s `close()` is `mic.stop(); pc.close();` and
 * PairGate calls it on a DROP as well as on a deliberate end, so a phone in
 * a car handed the mic straight to the car radio for the two-odd seconds of
 * a rebuild, then took it back off it. A connection dying says nothing about
 * who should own the microphone; the two facts had been welded together.
 *
 * So the track lives here instead — one track, held for the lifetime of the
 * `PairGate` mount, across as many peer connections as the ladder builds.
 * The argument is the one `rtc.ts:248-256` already makes for the wake lock,
 * one layer down: what a drop tears down is the peer, and only the peer. The
 * mic belongs on the same side of that line as the lock, and always did.
 *
 * There is a second reason, and in a car it is the one that matters. While
 * the mic is held the phone's Bluetooth link stays in the hands-free
 * profile, pointed at the car. Release it and the route collapses;
 * re-acquire and it renegotiates. Holding steadies the OUTPUT route too,
 * which is what puts the return chime through the car speakers rather than
 * the phone's earpiece.
 *
 * Three functions, and `release()` is the only one that ever stops a track.
 * Callers namespace it — `import * as micHold from './micHold'` — so that
 * `micHold.release()` reads at the call site as the deliberate act it is.
 *
 * Two things a caller has to know, written here so nobody has to find out:
 *
 * - **The stream is deliberately not exposed.** A `MediaStream` is a
 *   container, not a lifetime; the track is the thing being held. If you
 *   need one to hand to `addTrack`, wrap it: `new MediaStream([track])`.
 * - **A fresh track arrives enabled.** Whoever puts it on a peer connection
 *   re-applies the mute, before `addTrack`, exactly as `establish()` already
 *   does — spec §8.3, a reconnect must never silently unmute. This module
 *   holds a device, not an intent, and it does not remember mute state.
 */

// Spec §2.1: echo cancellation, noise suppression, auto-gain all ON — AEC
// must run where the speaker is, and that is the phone. NOISE_SUPPRESSION is
// deliberately one flag from off: browser noise suppression can chew quiet
// speech in ways that hurt Whisper (spec §2.1 caveat, §13 watch item). If
// word drops appear on walks that don't appear at the desk, flip this first.
// Moved here from `rtc.ts` with the constraints it guards, because this is
// now the only place in the app that asks for a microphone.
const NOISE_SUPPRESSION = true;

const CONSTRAINTS: MediaStreamConstraints = {
  audio: {
    echoCancellation: true,
    noiseSuppression: NOISE_SUPPRESSION,
    autoGainControl: true,
  },
};

/** The held track, or null when nothing is held. Read through `track()`,
 *  which also notices a track that ended underneath us. */
let heldTrack: MediaStreamTrack | null = null;
/** Kept only so `release()` can stop everything `getUserMedia` handed over,
 *  not just the audio track we chose to use. */
let heldStream: MediaStream | null = null;
/** The in-flight acquisition, shared by every `ensure()` that lands during
 *  it. Without this, a ladder attempt and a gate mount racing each other
 *  would open the device twice and leak one of the tracks. */
let acquiring: Promise<MediaStreamTrack | null> | null = null;
/** Bumped by every acquisition AND by `release()`, so an acquisition can
 *  tell on arrival whether it is still wanted. */
let generation = 0;

/** Why the last acquisition returned null, or null after a success. */
export type MicFailure = 'refused' | 'unavailable' | 'busy';
let lastFailure: MicFailure | null = null;

/** Read after `ensure()` came back null. The reason is the page's to put
 *  into words; this module only tells the three apart. */
export function failure(): MicFailure | null {
  return lastFailure;
}

function classify(err: unknown): MicFailure {
  const name = (err as { name?: string } | null)?.name;
  if (name === 'NotAllowedError' || name === 'SecurityError') return 'refused';
  if (name === 'NotReadableError' || name === 'AbortError' || name === 'TrackStartError') return 'busy';
  // NotFoundError, a TypeError from a missing API, or anything unknown.
  return 'unavailable';
}

/** No capture API at all: an old or embedded browser, or an insecure page
 *  (iOS Safari hides `mediaDevices` off https). Never worth a prompt. */
function captureUnavailable(): boolean {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) return true;
  return typeof window !== 'undefined' && window.isSecureContext === false;
}

/** Console only, and on purpose: the field test's second item is "the car
 *  radio does not take the mic during the drop", and there is no other way
 *  to read that off a phone afterwards. Same channel `rtc.ts`'s wake-lock
 *  diagnostic already uses, for the same reason. */
function report(what: string): void {
  console.log(`[michold] ${what}`);
}

/**
 * The single stop. `release()` calls it, and so does an acquisition that
 * finds itself unwanted on arrival — which is the same act reaching the
 * device late, not a second policy. Nothing else in this file, and nothing
 * outside it, stops a microphone track.
 */
function stopAll(stream: MediaStream | null, track: MediaStreamTrack | null): void {
  if (stream) for (const t of stream.getTracks()) t.stop();
  else track?.stop();
}

/**
 * The held track if one is live, else null. A track can end without anyone
 * asking — iOS takes it for a phone call, the device is unplugged — so an
 * ended track is reported as nothing held rather than as a track, and the
 * next `ensure()` gets a fresh one.
 */
export function track(): MediaStreamTrack | null {
  if (heldTrack && heldTrack.readyState !== 'live') {
    heldTrack = null;
    heldStream = null;
  }
  return heldTrack;
}

async function acquire(mine: number): Promise<MediaStreamTrack | null> {
  let stream: MediaStream;
  if (captureUnavailable()) {
    lastFailure = 'unavailable';
    report('unavailable — no capture API or not a secure context');
    return null;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia(CONSTRAINTS);
  } catch (err) {
    lastFailure = classify(err);
    // Denied, or no device, or something else holds it exclusively. Not an
    // exception to the caller: the reconnect ladder asks for the mic before
    // every attempt and must be able to carry on without one, so a refusal
    // is a null and the next attempt asks again.
    report(`unavailable (${lastFailure})`);
    return null;
  }
  const got = stream.getAudioTracks()[0] ?? null;
  if (mine !== generation || !got) {
    // Released (or superseded) while getUserMedia was in flight. Whoever
    // released meant it, and this track is nobody's.
    stopAll(stream, got);
    if (mine !== generation) report('acquired then dropped — released mid-acquire');
    return null;
  }
  heldTrack = got;
  heldStream = stream;
  lastFailure = null;
  report('acquired');
  return got;
}

/**
 * The live held track, acquiring one if there isn't one. Idempotent: called
 * twice with a track already held, it opens the device once and hands back
 * the same object both times. Called after the previous track ended, it
 * acquires a fresh one — which is the path an iOS phone call comes back
 * through.
 *
 * Null means "no microphone right now", never a throw.
 */
export function ensure(): Promise<MediaStreamTrack | null> {
  const current = track();
  if (current) return Promise.resolve(current);
  if (acquiring) return acquiring;
  const mine = ++generation;
  const attempt = acquire(mine).finally(() => {
    if (acquiring === attempt) acquiring = null;
  });
  acquiring = attempt;
  return attempt;
}

/**
 * Give the microphone back. The ONLY path that stops the track — not a
 * drop, not a peer rebuild, not a page hide. A deliberate end, the gate
 * unmounting, and (§4.3) a desktop client that has been frozen long enough
 * that a lit recording indicator outweighs a fast return.
 *
 * Safe to call with nothing held, and safe to call while an acquisition is
 * in flight: that acquisition will stop whatever it was handed rather than
 * quietly leaving the device open.
 */
/**
 * How long a DESKTOP client holds the microphone into a freeze before
 * giving it back (§4.3). **A first guess**, chosen only to be comfortably
 * longer than the Mac's own 20 s revert (`REMOTE_DROP_REVERT_S`,
 * `config.py:2186`) so an ordinary short drop never touches the mic at all.
 * A phone never runs this timer at any value.
 */
export const DESKTOP_MIC_HOLD_MS = 90_000;

/** The platform verdict, taken once per page load. */
let releaseVerdict: boolean | null = null;

/**
 * Does this client give the microphone back after a long freeze?
 *
 * The whole design says hold forever, and that rests on an argument that is
 * true on iOS and false on macOS: the OS arbitrates, so opening another app
 * takes the mic and nothing is stuck. macOS lets processes share an input
 * device, so nothing will ever reclaim it from a browser tab — "hold
 * forever" there means a lit recording indicator for hours, for a session
 * that may never come back.
 *
 * So: a phone holds forever, a desktop tab lets go after
 * `DESKTOP_MIC_HOLD_MS`. The proxy for "desktop" is deliberately not a
 * user-agent sniff — iPadOS reports itself as a Mac and UA tests rot — but
 * *a pointing device that is not a finger*, corroborated by
 * `userAgentData.mobile` WHERE IT EXISTS (Safari and Firefox have no such
 * thing, and requiring it would mean only Chrome ever released).
 * It **fails toward holding**. Every unavailable signal — no `matchMedia`,
 * no `maxTouchPoints`, a `matchMedia` that throws — is answered with
 * `false`, because holding is the intended behaviour and the two harms are not
 * comparable: a lit indicator on a Mac against a lost sentence.
 *
 * What it gets wrong, accepted: a touchscreen Windows laptop holds forever.
 * vori's remote client is a phone, and the Mac tab is the case that exists.
 *
 * Decided once per page load and reported once, so a wrong call is readable
 * in the log rather than mysterious.
 */
export function releasesOnLongFreeze(): boolean {
  if (releaseVerdict === null) {
    releaseVerdict = decideReleasesOnLongFreeze();
    report(releaseVerdict
      ? `desktop client — the mic goes back after ${DESKTOP_MIC_HOLD_MS / 1000}s of freeze`
      : 'touch or unknown client — the mic is held for as long as the freeze lasts');
  }
  return releaseVerdict;
}

function decideReleasesOnLongFreeze(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  let fine: boolean;
  try {
    fine = window.matchMedia('(pointer: fine)').matches === true;
  } catch {
    return false; // an engine that cannot answer is not an answer
  }
  if (!fine) return false;
  if (typeof navigator === 'undefined') return false;
  const touchPoints = (navigator as Navigator).maxTouchPoints;
  // Not "no touch points" — "we were TOLD there are none". An undefined
  // reading is the ambiguous case the rule above exists for.
  if (typeof touchPoints !== 'number' || touchPoints > 0) return false;
  const mobile = (navigator as Navigator & { userAgentData?: { mobile?: boolean } })
    .userAgentData?.mobile;
  // Present and saying phone is a veto; absent is simply no corroboration,
  // which the other two signals already stand without.
  return mobile !== true;
}

export function release(): void {
  generation++; // any acquisition in flight is now unwanted
  acquiring = null;
  const stream = heldStream;
  const t = heldTrack;
  heldStream = null;
  heldTrack = null;
  if (stream || t) {
    stopAll(stream, t);
    report('released');
  }
}
