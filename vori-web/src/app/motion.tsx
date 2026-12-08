/**
 * Motion helpers for the surface brief: panels ENTER with
 * movement, content SWAPS with a crossfade (rule 10). Everything here is
 * CSS transitions on transform/opacity (§4.6, §4.7) driven by the
 * duration tokens (--dur-enter / --dur-exit / --dur-swap / --dur-micro,
 * §4.2) — no millisecond literal lives in a component. The fallback
 * timers read the computed transition off the element, so the tokens
 * stay the single source of truth.
 */

import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect,
  useRef, useState,
  type CSSProperties, type ReactNode,
} from 'react';

/** ms until every transition on `el` has ended (duration + delay, the
 *  longest of the comma lists), from the computed style */
export function transitionMs(el: Element | null): number {
  if (!el) return 0;
  const cs = getComputedStyle(el);
  const list = (v: string) => v.split(',').map((s) => {
    const t = s.trim();
    if (t.endsWith('ms')) return parseFloat(t);
    if (t.endsWith('s')) return parseFloat(t) * 1000;
    return 0;
  });
  const durs = list(cs.transitionDuration);
  const delays = list(cs.transitionDelay);
  let max = 0;
  durs.forEach((d, i) => { max = Math.max(max, d + (delays[i % delays.length] ?? 0)); });
  return max;
}

export type Phase = 'entered' | 'exit';

/**
 * Mount/unmount with an enter and an exit phase. `animate=false` (a
 * hotkey or a spoken command, motion rule 4) mounts and unmounts
 * instantly. Reopening mid-exit retargets: the phase flips back to
 * `entered` and the running transition reverses from where it is (§4.6).
 * Attach `ref` to the moving element: unmount waits for its transitions
 * to end (with a computed-style fallback for the no-transition case).
 *
 * A fresh mount goes straight to `entered` — there used to be an extra
 * `enter` phase held for one `rAF` so the browser would paint the start
 * state before the class flipped, but that round trip (a passive effect,
 * then a frame, then a re-render) was 2-4 frames of dead time between the
 * click and the first pixel of movement (motion audit A2). `@starting-style`
 * on every `*-motion` class below now supplies that start state for a
 * freshly-inserted node with no JS involved, so there is nothing left for
 * the extra phase to do.
 */
export function usePresence(open: boolean, animate: boolean) {
  const [mounted, setMounted] = useState(open);
  const [phase, setPhase] = useState<Phase>('entered');
  const [instant, setInstant] = useState(!animate);
  const el = useRef<HTMLElement | null>(null);
  const timer = useRef<number>(0);

  const ref = useCallback((node: HTMLElement | null) => { el.current = node; }, []);

  useLayoutEffect(() => {
    window.clearTimeout(timer.current);
    if (open) {
      if (mounted && phase === 'entered') return;
      if (!animate) { setMounted(true); setPhase('entered'); setInstant(true); return; }
      setInstant(false);
      setMounted(true);
      // fresh mount: @starting-style paints the enter state, no JS needed.
      // Reopened mid-exit: same line — the transition just retargets from
      // wherever the exit had gotten to (§4.6).
      setPhase('entered');
      return;
    }
    if (!mounted) return;
    if (!animate) { setMounted(false); return; }
    setInstant(false);
    setPhase('exit');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, animate]);

  // exit → unmount when the element's transitions end
  useEffect(() => {
    if (phase !== 'exit') return;
    const node = el.current;
    const done = () => { setMounted(false); setPhase('entered'); };
    const onEnd = (e: TransitionEvent) => { if (e.target === node) done(); };
    node?.addEventListener('transitionend', onEnd);
    timer.current = window.setTimeout(done, transitionMs(node) + 50);
    return () => {
      node?.removeEventListener('transitionend', onEnd);
      window.clearTimeout(timer.current);
    };
  }, [phase]);

  return { mounted, phase, instant, ref };
}

/** the class set for a presence phase: `vori-panel-*` (translateX),
 *  `vori-sheet-*` (translateY from below), `vori-dropdown-*` (translateY
 *  from above — the attention panel's phone shape, same sheet duration
 *  tokens, opposite direction), `vori-fade-*` (opacity only, full-bleed
 *  overlays — A6), `vori-modal-scrim-*` / `vori-modal-dialog-*` (A7/A8),
 *  or `vori-toast-*` (translateY(8px), A9/A10) */
export function phaseClass(
  kind: 'panel' | 'sheet' | 'dropdown' | 'fade' | 'modal-scrim' | 'modal-dialog' | 'toast',
  phase: Phase,
  instant: boolean,
): string {
  return `vori-${kind}-motion vori-${kind}-${phase}${instant ? ' vori-instant' : ''}`;
}

/**
 * Rule 10: replacement is not spatial. When `id` changes the old subtree
 * stays mounted underneath and fades out while the new one fades in —
 * `--dur-swap`, opacity only, zero movement. A second change mid-swap
 * replaces the outgoing layer with whatever is showing (transitions
 * retarget). `enterDelayed` holds the FIRST paint until ~--dur-micro in,
 * for a panel whose content must not pop mid-enter.
 */
/**
 * True inside the layer that is on its way OUT of a CrossFade.
 *
 * The outgoing subtree is not merely still rendered — React MOVES it into
 * the leaving layer, which is an unmount and a fresh mount, so every effect
 * in it runs again. Anything that publishes to a shared, single-occupant
 * store (the diagram stage, the view-report facets) would therefore claim
 * the stage back on its way out and then clear it as the fade ends, wiping
 * whatever arrived in its place. A leaving subtree renders; it does not
 * announce itself.
 */
export const Leaving = createContext(false);
export function useLeaving(): boolean {
  return useContext(Leaving);
}

export function CrossFade({ id, children, className, style, enterDelayed, fadeIn = true,
                            animate = true }: {
  id: string;
  children: ReactNode;
  className?: string;
  style?: CSSProperties;
  enterDelayed?: boolean;
  /** false = the first paint lands without a fade (an instant open) */
  fadeIn?: boolean;
  /** false = a change of `id` swaps with no fade (keyboard-initiated, §4.4);
   *  read at the moment the id changes */
  animate?: boolean;
}) {
  const [shownId, setShownId] = useState(id);
  const [leaving, setLeaving] = useState<{ id: string; node: ReactNode } | null>(null);
  const [fresh, setFresh] = useState(fadeIn);
  const last = useRef<{ id: string; node: ReactNode }>({ id, node: children });
  const leaveRef = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    if (shownId === id) return;
    setShownId(id);
    if (!animate) { setLeaving(null); setFresh(false); return; }   // a plain swap
    setLeaving(last.current);       // the outgoing occupant, as it was
    setFresh(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  // the live subtree, remembered for the moment it becomes the outgoing one
  if (shownId === id) last.current = { id, node: children };

  // the incoming layer starts transparent and fades up next frame
  useEffect(() => {
    if (!fresh) return;
    const f = requestAnimationFrame(() => setFresh(false));
    return () => cancelAnimationFrame(f);
  }, [fresh]);

  // the outgoing layer leaves when its fade ends
  useEffect(() => {
    if (!leaving) return;
    const node = leaveRef.current;
    const done = () => setLeaving(null);
    const onEnd = (e: TransitionEvent) => { if (e.target === node) done(); };
    node?.addEventListener('transitionend', onEnd);
    const t = window.setTimeout(done, transitionMs(node) + 50);
    return () => { node?.removeEventListener('transitionend', onEnd); window.clearTimeout(t); };
  }, [leaving]);

  return (
    <div className={`relative ${className ?? ''}`} style={style}>
      <div
        className={`vori-swap h-full flex flex-col${enterDelayed ? ' vori-swap-delayed' : ''}`}
        style={{ opacity: fresh ? 0 : 1 }}
      >
        {shownId === id ? children : last.current.node}
      </div>
      {leaving && (
        <div
          ref={leaveRef}
          className={`vori-swap vori-swap-out absolute inset-0${fresh ? '' : ' vori-gone'}`}
          aria-hidden
        >
          <Leaving.Provider value>{leaving.node}</Leaving.Provider>
        </div>
      )}
    </div>
  );
}

/**
 * The bell count's single tick (--dur-micro): the outgoing digit rises
 * 3px and fades, the incoming one arrives beneath it. Transitions, not
 * keyframes, so a count that changes again mid-tick retargets (§4.6).
 * The icon next to it never moves; this component owns only the digit.
 */
export function TickNumber({ value, style }: { value: string; style?: CSSProperties }) {
  const [shown, setShown] = useState(value);
  const [leaving, setLeaving] = useState<string | null>(null);
  const [fresh, setFresh] = useState(false);
  const leaveRef = useRef<HTMLSpanElement | null>(null);

  useLayoutEffect(() => {
    if (shown === value) return;
    setLeaving(shown);
    setShown(value);
    setFresh(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  useEffect(() => {
    if (!fresh) return;
    const f = requestAnimationFrame(() => setFresh(false));
    return () => cancelAnimationFrame(f);
  }, [fresh]);

  useEffect(() => {
    if (leaving === null) return;
    const node = leaveRef.current;
    const done = () => setLeaving(null);
    const onEnd = (e: TransitionEvent) => { if (e.target === node) done(); };
    node?.addEventListener('transitionend', onEnd);
    const t = window.setTimeout(done, transitionMs(node) + 50);
    return () => { node?.removeEventListener('transitionend', onEnd); window.clearTimeout(t); };
  }, [leaving]);

  if (!shown && leaving === null) return null;
  return (
    <span className="relative inline-block" style={style}>
      <span className={`vori-tick inline-block${fresh ? ' vori-tick-in' : ''}`}>{shown}</span>
      {leaving !== null && (
        <span ref={leaveRef} aria-hidden
              className={`vori-tick vori-tick-out absolute inset-0 inline-block${fresh ? '' : ' vori-gone'}`}>
          {leaving}
        </span>
      )}
    </span>
  );
}
