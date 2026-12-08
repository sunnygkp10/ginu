/**
 * xterm.js wrapper: palette mapped to the theme variables, content never
 * restyled (frontend-arch §5.6). Feed it lines; it renders them like the
 * terminal the agent actually ran in.
 */

import { useEffect, useRef } from 'react';
import type { Terminal } from '@xterm/xterm';
import type { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { typeSize } from '../app/type';
import { themePalette, useFitResize } from './xterm';

/** `offset` is how many lines have been dropped off the front of `lines`
 *  (a bounded buffer sliding forward); `epoch` changes when `lines` was
 *  replaced rather than appended to (a fresh snapshot). Either way the
 *  terminal stays in step — a count alone can't tell those from growth. */
export function Term({ lines, rows = 10, offset = 0, epoch = 0 }:
  { lines: string[]; rows?: number; offset?: number; epoch?: number }) {
  const host = useRef<HTMLDivElement>(null);
  const term = useRef<Terminal | null>(null);
  const fit = useRef<FitAddon | null>(null);
  const written = useRef(0);
  const seenEpoch = useRef(epoch);
  // the latest props, for the async mount below to open with
  const latest = useRef({ lines, offset });
  latest.current = { lines, offset };

  useEffect(() => {
    let disposed = false;
    (async () => {
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import('@xterm/xterm'),
        import('@xterm/addon-fit'),
      ]);
      if (disposed || !host.current) return;
      const t = new Terminal({
        theme: themePalette(),
        fontFamily: 'IBM Plex Mono, monospace',
        fontSize: typeSize('body'),
        // not the body role's 1.6: this is a terminal's cell height, a grid
        // metric the rows count depends on, not type hierarchy
        lineHeight: 1.35,
        rows,
        disableStdin: true,
        cursorBlink: false,
        convertEol: true,
      });
      const fitAddon = new FitAddon();
      t.loadAddon(fitAddon);
      t.open(host.current);
      fitAddon.fit();
      fit.current = fitAddon;
      term.current = t;
      written.current = 0;
      for (const line of latest.current.lines) t.writeln(line);
      written.current = latest.current.offset + latest.current.lines.length;
      // A mount that lands mid occupant-swap (panel.tsx's CrossFade) can
      // open before the swap's own layout has settled, so this first fit
      // sometimes measures a transitional width. One more fit next frame,
      // once the browser has actually painted the swap, catches that —
      // cheap insurance the resize observer below won't otherwise provide
      // until something ELSE resizes the pane.
      requestAnimationFrame(() => fit.current?.fit());
    })();
    return () => {
      disposed = true;
      term.current?.dispose();
      term.current = null;
    };
    // mount once per rows change; new lines stream in below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows]);

  useFitResize(host, fit);

  useEffect(() => {
    const t = term.current;
    if (!t) return;
    const total = offset + lines.length;
    if (epoch !== seenEpoch.current || total < written.current) {
      seenEpoch.current = epoch;
      t.clear();
      t.reset();
      written.current = 0;
    }
    for (const line of lines.slice(Math.max(0, written.current - offset))) t.writeln(line);
    written.current = total;
  }, [lines, offset, epoch]);

  // The padding goes on a WRAPPER, never on the element xterm attaches to:
  // the fit addon measures that element and xterm absolutely positions its
  // own layers inside it, so padding there is either ignored or mis-measured
  // into a wrong column count. Wrapped, the terminal simply gets a smaller
  // box — and the first character stops sitting on the border.
  return (
    <div className="h-full w-full overflow-hidden px-md py-sm">
      <div ref={host} className="h-full w-full overflow-hidden" />
    </div>
  );
}
