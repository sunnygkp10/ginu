/**
 * The two chimes for a remote drop and its return (freeze-reconnect notes
 * §4.7) — a deliberate EXCEPTION, not the start of a sound system. vori does
 * not beep anywhere else: `docs/interface.md:1436` is explicit that a bad
 * earcon is worse than none, and a grep of `vori-web/src` finds exactly one
 * audio element in the whole app before this file (`rtc.ts:50`). These two
 * work only because they stay few. There is now exactly one more, the
 * muted-speech nudge: the
 * system had muted the user and they talked on into nothing. That makes three, and
 * three is the ceiling. If a fourth is ever proposed — "queued act failed",
 * "worker finished", anything — the answer is no; say so and point back at
 * `docs/interface.md:1436`. Do not turn this into a general notification-
 * sound module.
 * None of the three ever sounds over a mute the user chose (`setMuteBy`). The
 * user mutes on purpose in crowds and still wants the replies; a beep there is the one
 * thing these must never do.
 *
 * Falling (660→440 Hz) means the connection dropped; rising (440→660 Hz)
 * means it came back. Directional on purpose — up is back, down is gone —
 * so neither has to be remembered against the other while driving.
 *
 * Synthesised as a Blob WAV once per direction and played through one
 * long-lived `<audio>` element, the same pattern `rtc.ts:42-56` already
 * documents and relies on. A fresh `AudioContext` was the alternative and
 * was rejected: it needs its own user gesture and its own resume-on-
 * visibility handling, and this codebase already has a working answer to
 * that exact problem in the speaker element. No asset file, no build change.
 *
 * The envelope timings below (8/70 ms attack/decay) are audio shaping, not
 * UI motion — `CLAUDE.md`'s "use the existing duration/easing tokens" rule
 * governs CSS transitions and does not reach a synthesised waveform. Do not
 * add a CSS duration token for these; there is nothing here for one to name.
 * Two rules keep them worth hearing, and they are the whole of §4.7's rate
 * limit — see `CHIME_MIN_INTERVAL_MS` and `returnOwed` below. In short: at
 * most one PAIR a minute, and a rising tone only ever follows a falling one
 * the user actually heard.
 */

import { isSpeakerMuted } from './rtc';

const SAMPLE_RATE = 44_100;
const NOTE_MS = 110;
const GAP_MS = 40;
const ATTACK_MS = 8;
const DECAY_MS = 70;
const PEAK = 0.35;

type ChimeKind = 'drop' | 'return' | 'nudge';

// drop falls 660→440 Hz; return rises 440→660 Hz — a perfect fifth, in band
// for the narrowband Bluetooth hands-free profile (§4.7).
// nudge is the same note twice at 523 Hz (C5, between the other two) — a
// soft knock with no direction, so it can never be heard as either of them.
const NOTE_FREQS: Record<ChimeKind, readonly [number, number]> = {
  drop: [660, 440],
  return: [440, 660],
  nudge: [523, 523],
};

/** Quieter than the pair: it arrives while the user is mid-sentence. */
const PEAK_FOR: Record<ChimeKind, number> = { drop: PEAK, return: PEAK, nudge: PEAK * 0.7 };

function toneSamples(freqHz: number, peak: number = PEAK): Float32Array {
  const n = Math.round((NOTE_MS / 1000) * SAMPLE_RATE);
  const attackN = Math.round((ATTACK_MS / 1000) * SAMPLE_RATE);
  const decayN = Math.round((DECAY_MS / 1000) * SAMPLE_RATE);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    let envelope: number;
    if (i < attackN) {
      envelope = (i / attackN) * peak;
    } else if (i >= n - decayN) {
      envelope = ((n - i) / decayN) * peak;
    } else {
      envelope = peak;
    }
    out[i] = envelope * Math.sin((2 * Math.PI * freqHz * i) / SAMPLE_RATE);
  }
  return out;
}

function silenceSamples(ms: number): Float32Array {
  return new Float32Array(Math.round((ms / 1000) * SAMPLE_RATE));
}

function concat(parts: Float32Array[]): Float32Array {
  const total = parts.reduce((sum, part) => sum + part.length, 0);
  const out = new Float32Array(total);
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function encodeWav(samples: Float32Array): Blob {
  const bytesPerSample = 2;
  const byteRate = SAMPLE_RATE * bytesPerSample;
  const dataSize = samples.length * bytesPerSample;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  const writeAscii = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };

  writeAscii(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeAscii(8, 'WAVE');
  writeAscii(12, 'fmt ');
  view.setUint32(16, 16, true); // fmt chunk size
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, byteRate, true);
  view.setUint16(32, bytesPerSample, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeAscii(36, 'data');
  view.setUint32(40, dataSize, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, Math.round(clamped * 0x7fff), true);
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

/**
 * Pure synthesis, exported for `chime.test.ts` (and cached below for
 * playback) — not otherwise part of the surface consumers reach for.
 */
export function synthesizeChime(kind: ChimeKind): Blob {
  const cached = blobCache[kind];
  if (cached) return cached;
  const [first, second] = NOTE_FREQS[kind];
  const peak = PEAK_FOR[kind];
  const blob = encodeWav(
    concat([toneSamples(first, peak), silenceSamples(GAP_MS * (kind === 'nudge' ? 2 : 1)), toneSamples(second, peak)]),
  );
  blobCache[kind] = blob;
  return blob;
}

const blobCache: Partial<Record<ChimeKind, Blob>> = {};
const urlCache: Partial<Record<ChimeKind, string>> = {};

// One long-lived element, same reasoning as rtc.ts:42-56's speaker(): a
// fresh <audio> per play risks the autoplay-policy trouble that pattern
// already exists to avoid.
let chimeEl: HTMLAudioElement | null = null;
function player(): HTMLAudioElement {
  if (!chimeEl) {
    chimeEl = new Audio();
    chimeEl.volume = 0.5;
    document.body.append(chimeEl);
  }
  return chimeEl;
}

function play(kind: ChimeKind): void {
  let url = urlCache[kind];
  if (!url) {
    url = URL.createObjectURL(synthesizeChime(kind));
    urlCache[kind] = url;
  }
  const el = player();
  el.src = url;
  el.currentTime = 0;
  const result = el.play();
  if (result && typeof result.catch === 'function') result.catch(() => {});
}

/**
 * The floor between one drop chime and the next, measured drop to drop.
 * Sized from `~/.vori/remote-log.jsonl` as read for the freeze-reconnect
 * note §0, not from taste. Median peer lifetime there is 42.6 s and median
 * rebuild 2.3 s, so a chime per drop in the regime that log records is a
 * beep roughly every 21 seconds; the worst thirty minutes in it hold 42
 * `peer_closed` rows, which is 84 chimes in half an hour. That is exactly
 * what `BED` became before it was turned off, and the same fate would take
 * these two with it (1436`). A minute turns a storm into
 * one honest pair — "this is flaky", said once — instead of eighty-four
 * assertions of it.
 *
 * The interval runs drop-to-drop rather than from the last sound, so a long
 * freeze does not extend the silence after it: the return belongs to the
 * drop that armed it and is never rationed.
 */
export const CHIME_MIN_INTERVAL_MS = 60_000;

/** When a drop chime last actually sounded. Suppressed drops do not count. */
let lastDropChimeAt: number | null = null;

/**
 * A drop chime sounded and its return has not. This — not a timer — is what
 * makes the pair atomic. A rising tone with no falling tone before it is a
 * promise about a connection the user never knew had gone, so the return is
 * driven by whether the fall was HEARD, never by whether a drop happened.
 */
let returnOwed = false;

/**
 * Who has the user muted, as the Mac last said (`session.mute_by`): '' nobody,
 * 'user' the user did, 'auto' the system did. Read at the moment a sound would
 * play, so a drop reads the state from before it — the last word the Mac
 * got through.
 */
let muteBy: '' | 'user' | 'auto' = '';
export function setMuteBy(by: string | undefined): void {
  muteBy = by === 'user' || by === 'auto' ? by : '';
}

/** Falling tone: the connection dropped. No-op while the speaker is muted
 *  or the user has muted themselves. */
export function dropChime(): void {
  // A drop the user cannot hear must not arm a return they can: muting the speaker
  // and unmuting mid-freeze would otherwise produce a lone rising tone.
  if (isSpeakerMuted() || muteBy === 'user') return;

  const now = Date.now();
  if (lastDropChimeAt !== null) {
    const elapsed = now - lastDropChimeAt;
    // A backwards clock (NTP correction, a timezone jump on a drive) fails
    // toward sounding rather than toward an hour of silence.
    if (elapsed >= 0 && elapsed < CHIME_MIN_INTERVAL_MS) return;
  }

  lastDropChimeAt = now;
  returnOwed = true;
  play('drop');
}

/**
 * Rising tone: the connection came back. No-op while the speaker is muted
 * or the user has muted themselves, and no-op unless this return's own drop
 * chime sounded.
 */
export function returnChime(): void {
  if (!returnOwed) return;
  // The return event has happened either way; a muted one is a pair the user
  // chose to close in silence, not one still outstanding.
  returnOwed = false;
  if (isSpeakerMuted() || muteBy === 'user') return;
  play('return');
}

/**
 * The muted-speech nudge: the system muted the user and they have been talking into
 * it for a few seconds (the Mac decides when, once per mute — see
 * `_check_muted_speech`). Only ever for an automatic mute; never for the user's.
 */
export function nudgeChime(): void {
  if (muteBy !== 'auto') return;
  play('nudge');
}

/**
 * A session ended deliberately. Clears any outstanding pair so the next
 * session can never open with a rising tone belonging to the last one, and
 * lets a fresh session's first drop sound: the floor above rations a flaky
 * link, and starting a session is something the user did on purpose.
 */
export function chimeSessionEnded(): void {
  lastDropChimeAt = null;
  returnOwed = false;
}
