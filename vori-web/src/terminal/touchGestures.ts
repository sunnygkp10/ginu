/**
 * Touch in the terminal. Two jobs xterm.js leaves to the browser's synthesised
 * mouse events, which a phone does not reliably deliver:
 *
 *  - a tap focuses the terminal — in the touchend handler itself, because iOS
 *    and Android only raise the soft keyboard for a focus() made inside the
 *    user's gesture;
 *  - a vertical swipe scrolls. xterm.js scrolls the scrollback on touch by
 *    itself, but switches ALL of its touch handling off the moment the running
 *    program turns mouse reporting on (Claude Code and Codex both do), leaving
 *    a swipe dead. In that case the swipe is sent on as wheel events, which is
 *    exactly what a mouse wheel does there: the program scrolls its own view.
 *
 * Listeners run in the capture phase: xterm.js stops propagation of the touches
 * it handles itself, so a bubbling listener would never see them.
 *
 * Taps are not turned into input here. A tap's synthesised mouse events reach
 * xterm.js, which reports them as clicks at that cell when — and only when —
 * mouse reporting is on; otherwise a tap sends nothing.
 */

export interface TouchTerm {
  focus(): void;
  modes: { mouseTrackingMode: string };
}

/** a finger that moves further than this is a swipe, not a tap */
export const TAP_SLOP_PX = 10;
/** a touch held longer than this is a press, not a tap */
export const TAP_MAX_MS = 500;

export function bindTerminalTouch(
  host: HTMLElement,
  term: TouchTerm,
  { now = () => performance.now(), wheelTarget = () => host.querySelector<HTMLElement>('.xterm-screen') ?? host }: {
    now?: () => number; wheelTarget?: () => HTMLElement;
  } = {},
): () => void {
  let start: { x: number; y: number; t: number } | null = null;
  let last = 0;
  let moved = false;
  let multi = false;

  const onStart = (e: TouchEvent) => {
    if (e.touches.length > 1) { multi = true; return; }
    multi = false; moved = false;
    const p = e.touches[0];
    start = { x: p.clientX, y: p.clientY, t: now() };
    last = p.clientY;
  };
  const onMove = (e: TouchEvent) => {
    if (!start || multi || e.touches.length !== 1) return;
    const p = e.touches[0];
    if (!moved && Math.hypot(p.clientX - start.x, p.clientY - start.y) < TAP_SLOP_PX) return;
    moved = true;
    const dy = p.clientY - last;
    last = p.clientY;
    // Not in mouse mode: xterm.js is already scrolling the scrollback
    if (term.modes.mouseTrackingMode === 'none' || dy === 0) return;
    // a finger dragging down reveals earlier output, as a wheel rolled up does
    wheelTarget().dispatchEvent(new WheelEvent('wheel', {
      deltaY: -dy, deltaMode: 0, clientX: p.clientX, clientY: p.clientY, bubbles: true, cancelable: true,
    }));
    if (e.cancelable) e.preventDefault();
  };
  const onEnd = (e: TouchEvent) => {
    const s = start;
    if (e.touches.length > 0) return;
    start = null;
    if (!s || moved || multi) return;
    if (now() - s.t > TAP_MAX_MS) return;
    term.focus();
  };
  const onCancel = () => { start = null; moved = true; };

  host.addEventListener('touchstart', onStart, { passive: true, capture: true });
  host.addEventListener('touchmove', onMove, { passive: false, capture: true });
  host.addEventListener('touchend', onEnd, { passive: true, capture: true });
  host.addEventListener('touchcancel', onCancel, { passive: true, capture: true });
  // Vertical drags belong to the terminal; horizontal ones stay the page's
  // (the phone's swipe between panes). Only where a finger is the pointer.
  const coarse = typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches;
  const prev = host.style.touchAction;
  if (coarse) host.style.touchAction = 'pan-x';
  return () => {
    host.removeEventListener('touchstart', onStart, true);
    host.removeEventListener('touchmove', onMove, true);
    host.removeEventListener('touchend', onEnd, true);
    host.removeEventListener('touchcancel', onCancel, true);
    if (coarse) host.style.touchAction = prev;
  };
}
