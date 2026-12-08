import { useCallback, useRef } from 'react';
import { useAction } from '../keys/useAction';
import { usePanelFind, type PanelFind, type PanelFindOptions } from './usePanelFind';

export interface FindPanel {
  find: PanelFind;
  /** Open the bar (or, if open, refocus and select its field) and remember where focus was. */
  open: () => void;
  /** Close the bar and give focus back to where it was. */
  close: () => void;
  /** Ref for the bar's element: step keys only fire for keys pressed inside it. */
  barRef: React.MutableRefObject<HTMLDivElement | null>;
  inputRef: React.MutableRefObject<HTMLInputElement | null>;
}

export interface FindPanelOptions extends PanelFindOptions {
  /** The element find searches (the panel's scroller). */
  root: Element | null;
  /** The panel's whole region: `search.panel` and Esc only apply to keys pressed inside it. */
  region: () => Element | null;
  /** False while the panel has nothing to find in (an empty feed): its key falls through to the browser. */
  available?: boolean;
  /** Runs when the bar opens, before the field takes focus (the conversation un-pins here). */
  onOpen?: () => void;
}

/**
 * Wires one panel's find to the registry: `search.panel` opens it, and while
 * it is open `search.next`, `search.prev` and `search.close` drive it. No key
 * is named here; the dispatcher owns the chords (design §5).
 */
export function useFindPanel(opts: FindPanelOptions): FindPanel {
  const find = usePanelFind(opts.root, { onStep: opts.onStep });
  const barRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const opener = useRef<Element | null>(null);
  const available = opts.available ?? true;

  const open = useCallback(() => {
    if (find.open) {
      inputRef.current?.focus();
      inputRef.current?.select();
      return;
    }
    opener.current = document.activeElement;
    opts.onOpen?.();
    find.openFind();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [find.open, find.openFind, opts.onOpen]);

  const close = useCallback(() => {
    find.closeFind();
    const back = opener.current as HTMLElement | null;
    opener.current = null;
    if (back?.isConnected) back.focus();
  }, [find]);

  useAction('search.panel', () => { open(); }, { enabled: available, within: opts.region });
  useAction('search.close', () => { close(); }, { enabled: find.open, within: opts.region });
  useAction('search.next', () => { find.next(); }, { enabled: find.open, within: () => barRef.current });
  useAction('search.prev', () => { find.prev(); }, { enabled: find.open, within: () => barRef.current });

  return { find, open, close, barRef, inputRef };
}
