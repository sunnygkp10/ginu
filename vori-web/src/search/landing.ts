import { useEffect, useRef } from 'react';
import { clearPaint, collectRanges, paint, reveal } from '../find/engine';
import { useLive } from '../store/live';
import { GONE } from './jump';

/** How long a landed-on row stays lit. */
export const FLASH_MS = 1600;
const TRIES = 12;
const TRY_EVERY_MS = 50;

/**
 * A row's text as the page renders it can differ from the hit's locator by
 * whitespace and by what comes after the first line, so try the whole locator
 * and then its first few words.
 */
export function locateText(root: Element, text: string): Range | null {
  const tries = [text, text.split(' ').slice(0, 4).join(' ')];
  for (const t of tries) {
    const ranges = collectRanges(root, t);
    if (ranges.length) return ranges[0];
  }
  return null;
}

export type LandingView = 'conversation' | 'feed';

/**
 * The Home end of a search jump: `/?view=conversation|feed&text=…`. Makes the
 * target visible (unfolds the feed, switches the phone pane), waits for the
 * row to be in the DOM, scrolls it to the middle and lights it for a moment
 * with the same highlight find uses. A row that is not there after all says so
 * in a toast. The params are cleared either way, so a reload doesn't replay it.
 */
export function useSearchLanding(
  view: string | null,
  text: string | null,
  opts: { ensureVisible: (view: LandingView) => void; done: () => void },
): void {
  const latest = useRef(opts);
  latest.current = opts;
  // the flash outlives the effect: clearing the params (done) re-runs it, and
  // that must not put the light out
  const flash = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => { if (flash.current) { clearTimeout(flash.current); clearPaint(); } }, []);
  useEffect(() => {
    if (!view || !text || (view !== 'conversation' && view !== 'feed')) return undefined;
    latest.current.ensureVisible(view);
    let n = 0;
    if (flash.current) clearTimeout(flash.current);
    const attempt = () => {
      const root = document.querySelector(`[data-search-root="${view}"]`);
      const range = root ? locateText(root, text) : null;
      if (range) {
        reveal(range);
        paint([range], 0);
        flash.current = setTimeout(clearPaint, FLASH_MS);
        latest.current.done();
        return;
      }
      if (++n >= TRIES) {
        useLive.getState().toast(GONE);
        latest.current.done();
        return;
      }
      timer = setTimeout(attempt, TRY_EVERY_MS);
    };
    let timer: ReturnType<typeof setTimeout> | undefined = setTimeout(attempt, 0);
    return () => clearTimeout(timer);
  }, [view, text]);
}
