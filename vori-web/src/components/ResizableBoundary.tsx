/**
 * A draggable boundary between two panes sharing a flex row — the same
 * pattern NavSplit.tsx uses for a nav column (raw pointer events, a
 * rAF-throttled write straight to the DOM during the drag so only
 * pointerup triggers a React re-render, CSS transitions on the existing
 * token durations, no library). NavSplit's own state is entangled with
 * a collapse-to-zero behaviour that has no counterpart here — both sides
 * of a two-pane split keep a real minimum width forever — so this is a
 * separate, smaller primitive rather than a shared hook: the drag
 * mechanics are copied, the width/collapse bookkeeping is not.
 *
 * The left pane's width is `null` until the first drag — that's what
 * keeps the untouched layout exactly whatever the caller's own default
 * (flex-basis) renders as, pixel for pixel, at any window width. Once
 * dragged, the left pane becomes a fixed pixel width and the right pane
 * takes the remainder.
 */

import { useLayoutEffect, useRef, useState } from 'react';

const STEP = 24;

function clamp(n: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, n));
}

function storageKey(surface: string): string {
  return `vori.split.${surface}`;
}

function readStored(surface: string): number | null {
  try {
    const raw = localStorage.getItem(storageKey(surface));
    if (raw == null) return null;
    const parsed = JSON.parse(raw);
    return typeof parsed === 'number' ? parsed : null;
  } catch {
    return null; // corrupt or blocked storage — fall through to the default
  }
}

function writeStored(surface: string, w: number | null) {
  try {
    if (w == null) localStorage.removeItem(storageKey(surface));
    else localStorage.setItem(storageKey(surface), JSON.stringify(w));
  } catch { /* private mode or full storage — the width just won't survive a reload */ }
}

export function useResizableBoundary({ surface, minLeft, minRight, defaultFraction }: {
  /** persistence key — a value distinct per surface using this primitive */
  surface: string;
  minLeft: number;
  minRight: number;
  /** the left pane's share of the row while untouched, e.g. 0.4 for 40% */
  defaultFraction: number;
}) {
  const [leftWidth, setLeftWidth] = useState<number | null>(() => readStored(surface));
  const [displayWidth, setDisplayWidth] = useState(0);
  const [dragging, setDragging] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const leftBoxRef = useRef<HTMLDivElement>(null);

  const applyLeft = (px: number | null) => {
    if (!leftBoxRef.current) return;
    if (px == null) {
      leftBoxRef.current.style.flex = `0 0 ${defaultFraction * 100}%`;
    } else {
      leftBoxRef.current.style.flex = `0 0 ${px}px`;
    }
  };

  const measure = () => setDisplayWidth(Math.round(leftBoxRef.current?.getBoundingClientRect().width ?? 0));

  useLayoutEffect(() => {
    applyLeft(leftWidth);
    measure();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leftWidth]);

  useLayoutEffect(() => {
    if (leftWidth != null) return; // fixed width doesn't move on its own
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [leftWidth]);

  const maxFor = (containerWidth: number) => Math.max(minLeft, containerWidth - minRight);

  const commit = (px: number | null) => {
    setLeftWidth(px);
    writeStored(surface, px);
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    const handle = e.currentTarget;
    handle.focus();
    handle.setPointerCapture(e.pointerId);
    setDragging(true);
    const containerWidth = containerRef.current?.getBoundingClientRect().width ?? 0;
    const max = maxFor(containerWidth);
    const startX = e.clientX;
    const startWidth = leftBoxRef.current?.getBoundingClientRect().width ?? 0;
    let pending = startWidth;
    let raf = 0;
    const apply = () => { raf = 0; applyLeft(clamp(pending, minLeft, max)); };
    const onMove = (ev: PointerEvent) => {
      pending = startWidth + (ev.clientX - startX);
      if (!raf) raf = requestAnimationFrame(apply);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      if (raf) cancelAnimationFrame(raf);
      setDragging(false);
      commit(clamp(pending, minLeft, max));
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const reset = () => commit(null);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const containerWidth = containerRef.current?.getBoundingClientRect().width ?? 0;
    const max = maxFor(containerWidth);
    const current = leftBoxRef.current?.getBoundingClientRect().width ?? 0;
    if (e.key === 'ArrowLeft') { e.preventDefault(); commit(clamp(current - STEP, minLeft, max)); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); commit(clamp(current + STEP, minLeft, max)); }
    else if (e.key === 'Home') { e.preventDefault(); commit(minLeft); }
    else if (e.key === 'End') { e.preventDefault(); commit(max); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); reset(); }
  };

  return { containerRef, leftBoxRef, dragging, displayWidth, onPointerDown, onKeyDown, onDoubleClick: reset };
}
