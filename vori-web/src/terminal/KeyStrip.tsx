/**
 * The key strip: Esc, Tab, Ctrl and the four arrows, pinned just above the
 * phone's on-screen keyboard (see `touchKeys.ts` for the byte table and the
 * show/hide rule). It exists only on a touch device, only while the terminal
 * has focus and the keyboard is up, and it follows `window.visualViewport`,
 * so it stays on the keyboard's edge when the prediction bar appears or the
 * page scrolls.
 *
 * A press must never take focus from the terminal — that would drop the
 * keyboard, and the strip with it — so each key acts on pointer-down and
 * cancels the mouse-down that would blur the textarea.
 */

import { useEffect, useState, useSyncExternalStore, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import {
  STRIP_KEYS, keyboardOpen, stripPlacement, stripVisible, type CtrlLatch, type StripKey,
} from './touchKeys';

/** one tap target, 44px (the phone minimum) */
export const STRIP_HEIGHT = 44;

const COARSE = '(pointer: coarse)';

export function useTouchDevice(): boolean {
  const [touch, setTouch] = useState(() => typeof matchMedia === 'function' && matchMedia(COARSE).matches);
  useEffect(() => {
    if (typeof matchMedia !== 'function') return;
    const mq = matchMedia(COARSE);
    const on = () => setTouch(mq.matches);
    mq.addEventListener?.('change', on);
    on();
    return () => mq.removeEventListener?.('change', on);
  }, []);
  return touch;
}

interface Placement { top: number; left: number; width: number }

/**
 * Tracks the visual viewport: whether the keyboard is open, where the strip
 * goes, and how much of `wrapper` the strip and keyboard cover.
 */
export function useKeyboardGeometry(wrapper: RefObject<HTMLElement>, enabled: boolean) {
  const [state, setState] = useState<{ open: boolean; placement: Placement | null; inset: number }>(
    { open: false, placement: null, inset: 0 });
  useEffect(() => {
    const vv = window.visualViewport;
    if (!enabled || !vv) { setState((s) => (s.open || s.inset ? { open: false, placement: null, inset: 0 } : s)); return; }
    let baseline = Math.max(window.innerHeight, vv.height);
    const measure = () => {
      baseline = Math.max(baseline, vv.height);
      const open = keyboardOpen(baseline, vv.height);
      if (!open) { setState((s) => (s.open || s.inset ? { open: false, placement: null, inset: 0 } : s)); return; }
      const placement = stripPlacement(vv, STRIP_HEIGHT);
      // how far the strip/keyboard reach up into the terminal's own box
      const box = wrapper.current?.getBoundingClientRect();
      const inset = box ? Math.max(0, Math.round(box.bottom - placement.top)) : 0;
      setState((s) => (s.open && s.inset === inset && s.placement
        && s.placement.top === placement.top && s.placement.left === placement.left && s.placement.width === placement.width
        ? s : { open: true, placement, inset }));
    };
    // a real rotation or a window resize with nothing focused is a new
    // baseline; one while typing is the keyboard, not a new screen size
    const rebase = () => { if (!document.activeElement?.closest('[data-key-scope="terminal"]')) baseline = Math.max(window.innerHeight, vv.height); measure(); };
    measure();
    vv.addEventListener('resize', measure);
    vv.addEventListener('scroll', measure);
    window.addEventListener('resize', rebase);
    window.addEventListener('orientationchange', rebase);
    return () => {
      vv.removeEventListener('resize', measure);
      vv.removeEventListener('scroll', measure);
      window.removeEventListener('resize', rebase);
      window.removeEventListener('orientationchange', rebase);
    };
  }, [enabled, wrapper]);
  return state;
}

/** Does keyboard focus sit inside `wrapper` (the terminal's textarea)? */
export function useContainsFocus(wrapper: RefObject<HTMLElement>): boolean {
  const [focused, setFocused] = useState(false);
  useEffect(() => {
    const el = wrapper.current;
    if (!el) return;
    const inn = () => setFocused(true);
    const out = (e: FocusEvent) => { if (!e.relatedTarget || !el.contains(e.relatedTarget as Node)) setFocused(false); };
    el.addEventListener('focusin', inn);
    el.addEventListener('focusout', out);
    return () => { el.removeEventListener('focusin', inn); el.removeEventListener('focusout', out); };
  }, [wrapper]);
  return focused;
}

export function useKeyStrip(wrapper: RefObject<HTMLElement>, readOnly: boolean) {
  const touch = useTouchDevice();
  const focused = useContainsFocus(wrapper);
  const geo = useKeyboardGeometry(wrapper, touch && focused);
  const visible = stripVisible({ touch, focused, keyboardOpen: geo.open, readOnly });
  return { visible, placement: geo.placement, inset: visible ? geo.inset : 0 };
}

export function KeyStrip({ placement, latch, onKey }: {
  placement: Placement;
  latch: CtrlLatch;
  onKey: (key: StripKey) => void;
}) {
  const ctrl = useSyncExternalStore(latch.subscribe, () => latch.active);
  return createPortal(
    <div role="toolbar" aria-label="Terminal keys" data-key-strip
         className="fixed z-40 flex border-t border-edge bg-raised"
         style={{ top: placement.top, left: placement.left, width: placement.width, height: STRIP_HEIGHT }}>
      {STRIP_KEYS.map(({ key, label, aria }) => {
        const latched = key === 'ctrl' && ctrl;
        return (
          <button key={key} type="button" aria-label={aria}
                  aria-pressed={key === 'ctrl' ? ctrl : undefined}
                  data-strip-key={key}
                  tabIndex={-1}
                  className={`flex-1 select-none font-mono text-body ${latched ? 'bg-accent-fill text-on-accent' : 'text-fg'}`}
                  // keep the terminal's focus (and so the keyboard) through the press
                  onMouseDown={(e) => e.preventDefault()}
                  onPointerDown={(e) => { e.preventDefault(); onKey(key); }}>
            {label}
          </button>
        );
      })}
    </div>,
    document.body,
  );
}
