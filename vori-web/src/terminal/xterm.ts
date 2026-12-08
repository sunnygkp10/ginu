import { useEffect } from 'react';
import type { FitAddon } from '@xterm/addon-fit';

export function themePalette() {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string) => css.getPropertyValue(name).trim();
  return {
    background: v('--bg-sunken'),
    foreground: v('--fg-muted'),
    cursor: v('--accent'),
    cursorAccent: v('--bg-sunken'),
    selectionBackground: v('--accent-bg'),
    black: v('--bg-sunken'),
    red: v('--error'),
    green: v('--ok'),
    yellow: v('--speaking'),
    blue: v('--thinking'),
    magenta: v('--accent'),
    cyan: v('--listening'),
    white: v('--fg'),
    brightBlack: v('--fg-faint'),
    brightRed: v('--error'),
    brightGreen: v('--ok'),
    brightYellow: v('--speaking'),
    brightBlue: v('--thinking'),
    brightMagenta: v('--accent'),
    brightCyan: v('--listening'),
    brightWhite: v('--fg'),
    // colour 16, a slot no tool output uses: bound to the hue of the user's own
    // lines, so a message sent to an agent inks like the conversation's
    extendedAnsi: [v('--you')],
  };
}

// Hook for fitting and watching the host element. The box changes size without
// the window doing anything — the attention panel opening, the 60/40 split
// reflowing, the focused card taking the pane. Watch the host, not the window;
// coalesce to one fit per frame so an animated grid transition doesn't refit on
// every intermediate width.
export function useFitResize(
  host: React.RefObject<HTMLDivElement>,
  fitRef: React.MutableRefObject<FitAddon | null>
) {
  useEffect(() => {
    // `host` and `fitRef` are stable refs, so this effect only ever runs
    // once, at mount — it does not re-run once the async xterm import
    // resolves and populates `fitRef.current`. Bailing here when the addon
    // isn't ready yet (it never is: the import is still in flight on the
    // very first commit) would mean the observer never gets attached at
    // all. `host.current` is set synchronously by the ref callback before
    // effects run, so that's the only thing worth checking at setup time;
    // `fitRef.current` is read fresh inside the callback instead, by which
    // point the addon has always arrived.
    if (!host.current) return;
    let frame = 0;
    const refit = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        fitRef.current?.fit();
      });
    };
    const ro = new ResizeObserver(refit);
    ro.observe(host.current);
    return () => {
      cancelAnimationFrame(frame);
      ro.disconnect();
    };
  }, [fitRef, host]);
}
