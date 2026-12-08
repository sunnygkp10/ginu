/**
 * Where the recording is now (htmlpad design 14.3, task 3E.3). The Mac
 * publishes `t0` (the recording time the sentence now playing began at)
 * on a change of sentence and `t` only when not playing; between those the
 * audible position is `t0` plus the seconds spoken into the sentence,
 * which the level feed reports a few times a second. This hook
 * interpolates between those samples at animation-frame rate so a time
 * read-out and a seek bar move smoothly, and it never lets the value run
 * backwards within a sentence or past the sentence's end.
 *
 * `readSpoken` is the one seam: today it is the raw `level.spoken` the
 * karaoke uses (`screens/home/Conversation.tsx`, `useKaraokeChars`);
 * when the playout clock (2.6) lands it is the only line that changes.
 */

import { useEffect, useRef, useState } from 'react';
import { useLive } from '../store/live';
import { usePlayer } from './usePlayer';

/** Seconds into the sentence now speaking, or null when the feed has none. */
export function useSpoken(): number | null {
  return useLive((s) => (s.level?.activity === 'speaking' ? s.level.spoken ?? null : null));
}

/** The interpolator, pure so it can be driven with a scripted clock. */
export class TimeInterp {
  private i = -1;
  private t0 = 0;
  private spoken = 0;
  private at = 0;
  private shown = 0;

  /** Feed the latest published position and the latest `spoken` sample at
   *  wall time `now` (ms). A new sentence resets everything to its `t0`;
   *  the same sentence with a new sample re-bases the estimate. */
  sample(i: number, t0: number, spoken: number | null, now: number): void {
    if (i !== this.i || t0 !== this.t0) {
      this.i = i; this.t0 = t0;
      this.spoken = spoken ?? 0; this.at = now; this.shown = t0;
      return;
    }
    if (spoken != null && spoken !== this.spoken) {
      this.spoken = spoken; this.at = now;
    }
  }

  /** The position at `now`, never below what was last shown within this
   *  sentence, never above `limit` (the sentence end, or the duration). */
  value(now: number, limit = Infinity): number {
    const est = this.t0 + this.spoken + Math.max(0, now - this.at) / 1000;
    const v = Math.min(Math.max(this.shown, est), limit);
    this.shown = Math.max(this.shown, v);
    return v;
  }
}

/** Seconds into the recording. While playing it is interpolated; otherwise
 *  it is the exact `t` the Mac published. `null` when nothing is loaded.
 *  `sentenceEnd` (seconds), when known, caps the interpolation. */
export function usePlayerTime(sentenceEnd?: number): number | null {
  const slot = usePlayer();
  const spoken = useSpoken();
  const interp = useRef(new TimeInterp());
  const [, frame] = useState(0);
  const playing = slot?.state === 'playing';

  if (slot && playing) interp.current.sample(slot.i, slot.t0, spoken, performance.now());

  useEffect(() => {
    if (!playing) return undefined;
    let raf = 0;
    const tick = () => { frame((n) => (n + 1) & 0xffff); raf = requestAnimationFrame(tick); };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  if (!slot) return null;
  if (!playing) return slot.t;
  const cap = Math.min(sentenceEnd ?? Infinity, slot.duration || Infinity);
  return interp.current.value(performance.now(), cap);
}
