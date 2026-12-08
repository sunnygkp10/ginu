import { useCallback, useEffect, useRef, useState } from 'react';
import { carryCurrent, clearPaint, collectRanges, MIN_QUERY, paint, reveal, step } from './engine';

/** Streaming text re-collects at most this often. */
const RECOLLECT_MS = 120;

export interface PanelFind {
  open: boolean;
  query: string;
  setQuery: (q: string) => void;
  /** Matches in the panel right now. */
  count: number;
  /** The current match, 0-based; -1 when there is none. */
  index: number;
  openFind: () => void;
  closeFind: () => void;
  next: () => void;
  prev: () => void;
}

export interface PanelFindOptions {
  /** Called when stepping or typing lands on a match, after it is revealed (the feed expands a truncated row here). */
  onStep?: (range: Range) => void;
}

/**
 * Find-in-panel over `root`, the element the panel scrolls (design §4.1).
 * `root` is an element rather than a ref so a panel that mounts its scroller
 * late (the folded machine feed) attaches the moment it exists.
 */
export function usePanelFind(root: Element | null, opts: PanelFindOptions = {}): PanelFind {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [state, setState] = useState({ count: 0, index: -1 });
  const ranges = useRef<Range[]>([]);
  const index = useRef(-1);
  const onStep = useRef(opts.onStep);
  onStep.current = opts.onStep;

  const land = useCallback((i: number, scroll: boolean) => {
    index.current = i;
    paint(ranges.current, i);
    setState({ count: ranges.current.length, index: i });
    const r = ranges.current[i];
    if (scroll && r) {
      reveal(r);
      onStep.current?.(r);
    }
  }, []);

  useEffect(() => {
    if (!open || !root || query.length < MIN_QUERY) {
      ranges.current = [];
      index.current = -1;
      setState({ count: 0, index: -1 });
      clearPaint();
      return undefined;
    }
    ranges.current = collectRanges(root, query);
    land(ranges.current.length ? 0 : -1, true);

    let timer: ReturnType<typeof setTimeout> | undefined;
    const observer = new MutationObserver(() => {
      if (timer) return;
      timer = setTimeout(() => {
        timer = undefined;
        const prev = ranges.current[index.current] ?? null;
        const prevIndex = index.current;
        ranges.current = collectRanges(root, query);
        land(carryCurrent(prev, prevIndex, ranges.current), false);
      }, RECOLLECT_MS);
    });
    // text and structure only: the fallback marker is an attribute and must not feed back
    observer.observe(root, { childList: true, characterData: true, subtree: true });
    return () => {
      observer.disconnect();
      if (timer) clearTimeout(timer);
      clearPaint();
    };
  }, [open, root, query, land]);

  const move = useCallback((dir: 1 | -1) => {
    const n = ranges.current.length;
    if (!n) return;
    land(step(index.current, n, dir), true);
  }, [land]);

  return {
    open,
    query,
    setQuery,
    count: state.count,
    index: state.index,
    openFind: useCallback(() => setOpen(true), []),
    closeFind: useCallback(() => setOpen(false), []),
    next: useCallback(() => move(1), [move]),
    prev: useCallback(() => move(-1), [move]),
  };
}
