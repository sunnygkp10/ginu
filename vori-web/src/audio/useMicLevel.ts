/**
 * What the microphone meter should show (device-picker plan §3.9, task D4).
 *
 * The number is `mic` on the existing `level` stream: the Mac's own RMS,
 * peak-held over one server tick, linear 0–1. This hook turns it into a
 * state the page can draw and a smoothed 0–1 bar value. It opens nothing —
 * no act, no `getUserMedia`; the meter must never ask the browser for the
 * microphone, because the browser's microphone is not the Mac's.
 *
 * Staleness and silence are judged here, from frame arrival times, because
 * the server has no timeout of its own for them (plan §3.7).
 */

import { useEffect, useRef, useState } from 'react';
import { micIsMuted, useMachine, useSession } from '../store/slices';
import { useLive } from '../store/live';
import { useAudioChoice } from './useAudioChoice';
import type { MicLevelPayload } from './types';
import { prefersReducedMotion } from '../app/reducedMotion';

/** No frame for this long: the microphone is not reaching Ginu. */
export const STALE_MS = 1500;
/** Exact digital zero for this long: the microphone is giving Ginu silence. */
export const SILENCE_MS = 3000;
/** dBFS mapped onto the bar: this is empty, 0 dB is full. */
export const FLOOR_DB = -60;
/** Release time constant. Attack is instant; 100 ms is ~95% settled at the
 *  plan's "about 300 ms". Meters follow a signal rather than transition, so
 *  this is a time constant, not one of the CSS duration tokens. */
export const RELEASE_TAU_MS = 100;
/** Redraw period of the smoothing — about the server's 12 Hz tick, doubled. */
export const TICK_MS = 50;
/** Displayed level above which the bar is labelled "Hearing you" (~ −40 dBFS,
 *  just above a quiet voice at 0.01). */
export const HEARING_AT = 0.33;

export type MicState =
  | 'unreported'   // no slice and no frame ever: say nothing
  | 'blocked'      // text mode / no local audio: no bar, the server's sentence
  | 'remote'       // a phone holds the audio: no bar, never the phone's level
  | 'switching'    // empty bar
  | 'nosignal'     // no frame for STALE_MS
  | 'silent'       // exact zero for SILENCE_MS
  | 'live';

export interface MicLevelView {
  state: MicState;
  /** 0–1, already smoothed; 0 whenever there is no bar to draw */
  value: number;
  /** a bar is drawn at all */
  bar: boolean;
  /** muted (named-only): drawn dimmed, still moving */
  dimmed: boolean;
  /** the bar is past the "Hearing you" threshold */
  hearing: boolean;
  /** state captions, in order; each is a plain sentence */
  captions: string[];
}

/** Linear RMS → 0–1 along the −60…0 dBFS scale. */
export function levelToBar(rms: number): number {
  if (!(rms > 0)) return 0;
  return Math.min(1, Math.max(0, (20 * Math.log10(rms) - FLOOR_DB) / -FLOOR_DB));
}

/** Instant attack, exponential release. */
export function stepLevel(shown: number, target: number, dtMs: number): number {
  if (target >= shown) return target;
  const next = shown + (target - shown) * (1 - Math.exp(-dtMs / RELEASE_TAU_MS));
  return next - target < 0.002 ? target : next;
}

interface Clock { value: number; stale: boolean; silent: boolean }

export function useMicLevel(): MicLevelView {
  const { choice, supported, switching, blocked, audioHome } = useAudioChoice();
  const mic = useLive((s) => (s.level as MicLevelPayload | null)?.mic);
  const frame = useLive((s) => s.level);   // identity changes on every frame, even a repeated value
  const session = useSession((s) => s.data);
  const permission = useMachine((s) => s.data.mic_permission);
  const muted = micIsMuted(session);

  const [clock, setClock] = useState<Clock>({ value: 0, stale: false, silent: false });
  const target = useRef(0);
  const lastFrame = useRef<number | null>(null);
  const zeroSince = useRef<number | null>(null);
  const born = useRef(Date.now());

  // a frame arrived: attack is instant, so the bar jumps here, not on the tick
  useEffect(() => {
    if (typeof mic !== 'number') return;
    const now = Date.now();
    lastFrame.current = now;
    target.current = levelToBar(mic);
    zeroSince.current = mic === 0 ? (zeroSince.current ?? now) : null;
    setClock((c) => {
      const value = Math.max(c.value, target.current);
      return c.stale || c.silent || value !== c.value ? { value, stale: false, silent: false } : c;
    });
  }, [frame, mic]);

  // the clock: release smoothing, staleness, silence
  useEffect(() => {
    let last = Date.now();
    const id = setInterval(() => {
      const now = Date.now();
      const dt = now - last;
      last = now;
      const stale = now - (lastFrame.current ?? born.current) > STALE_MS;
      if (stale) target.current = 0;
      const silent = zeroSince.current !== null && now - zeroSince.current > SILENCE_MS;
      setClock((c) => {
        const value = prefersReducedMotion() ? target.current : stepLevel(c.value, target.current, dt);
        return value === c.value && stale === c.stale && silent === c.silent ? c : { value, stale, silent };
      });
    }, TICK_MS);
    return () => clearInterval(id);
  }, []);

  const none = { value: 0, bar: false, dimmed: false, hearing: false };
  if (!supported) return { ...none, state: 'unreported', captions: [] };
  if (blocked) return { ...none, state: 'blocked', captions: [blocked] };
  if (audioHome === 'remote') {
    return { ...none, state: 'remote', captions: [
      'Audio is on your phone right now. This meter shows the Mac’s microphone when audio is back at the Mac.'] };
  }
  if (switching) return { ...none, state: 'switching', bar: true, captions: ['Switching…'] };
  if (!choice && lastFrame.current === null) return { ...none, state: 'unreported', captions: [] };

  const captions: string[] = [];
  if (choice?.fallback?.input) captions.push(choice.fallback.input);
  if (clock.stale) {
    return { ...none, state: 'nosignal', bar: true, captions: [...captions, 'No signal from this microphone'] };
  }
  if (clock.silent) {
    const hint = permission && permission.state !== 'granted' && permission.state !== 'unknown' ? permission.hint : '';
    return { ...none, state: 'silent', bar: true,
      captions: [...captions, 'This microphone is giving Ginu silence', ...(hint ? [hint] : [])] };
  }
  if (muted) captions.push('Muted — the mic is still live for its name');
  return {
    state: 'live', bar: true, value: clock.value, dimmed: muted,
    hearing: !muted && clock.value >= HEARING_AT, captions,
  };
}
