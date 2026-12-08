import { useEffect, useRef, useState } from 'react';
import { useLive } from '../../store/live';
import { playoutClock, sentenceKey, wirePlayoutClock } from '../../pages/playoutClock';

/** Word-clock highlight driven by speaking.cues + the level feed's `spoken`
 *  elapsed — never a client-side speed guess (ported from vori/web/app.js).
 *  The elapsed is read through the playout clock (htmlpad §4.5), the same
 *  number the page's cues fire on: on the phone it is lag-corrected, so a
 *  word lights as it is heard rather than as the Mac sends it. */
export function useKaraokeChars(text: string, cues: unknown[] | undefined, n?: number): number {
  wirePlayoutClock();
  const spoken = useLive((s) => (s.level?.activity === 'speaking' ? s.level.spoken ?? null : null));
  const state = useRef({ text: '', chars: 0, lastElapsed: null as number | null });
  const [, force] = useState(0);

  useEffect(() => {
    const k = state.current;
    const justStarted = spoken != null && k.lastElapsed == null;
    const restarted =
      text === k.text && spoken != null && k.lastElapsed != null && spoken < k.lastElapsed - 0.05;
    if (text !== k.text || justStarted || restarted) {
      k.text = text;
      k.chars = 0;
    }
    k.lastElapsed = spoken;
    if (!k.text) return;
    const cueList = (cues ?? []) as Array<[number, number]>;
    if (!cueList.length) {
      k.chars = k.text.length; // no clock: light the whole line
    } else {
      // before the first speaking level-frame lands (≤83ms), treat the
      // clock as zero rather than leaving the whole line faint — the
      // opening word lights the moment the sentence appears, which kills
      // the start-of-sentence flicker
      const s = playoutClock.position(sentenceKey({ text, n })) ?? spoken ?? 0;
      for (const cue of cueList) {
        if (cue[0] <= s && cue[1] > k.chars) k.chars = cue[1];
      }
    }
    force((n) => n + 1);
  }, [text, cues, spoken, n]);

  return state.current.text === text ? state.current.chars : 0;
}
