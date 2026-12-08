/**
 * The full-screen image view: where zoom lives. Hand-rolled on pointer events
 * and a CSS transform — no gesture library — so the compare slider's drag and
 * the inline layouts never have to share a gesture with it.
 *
 *   desktop  click the picture to toggle fit / actual size · wheel or trackpad
 *            pinch zooms about the cursor · drag pans once zoomed
 *   phone    pinch to zoom · drag to pan · double-tap toggles fit / actual
 *   stepping ‹ › buttons, ← → keys, or a swipe (phone, while not zoomed) move
 *            through the push in order — one step is one image, or one GROUP
 *            of images shown side by side (stacked on a phone)
 *   leaving  Esc, ×, a tap on the empty space around the picture, or the
 *            phone's back gesture (one history entry is pushed while open, so
 *            back closes this view instead of navigating the app away)
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Skeleton } from '../components/SurfaceSkeleton';
import type { PointerEvent as RPointerEvent } from 'react';
import { ChevronLeft, ChevronRight, Minus, Plus } from 'lucide-react';
import { CloseButton } from '../components/CloseButton';
import { useIsDesktop } from '../app/useBreakpoint';
import { useAction } from '../keys/useAction';
import { FullScreenOverlay } from './FullScreenOverlay';
import { FIT_LONG_EDGE, useImageSrc, viaQuery } from './imageSource';
import type { Img } from './imageSource';
import {
  FIT, actualScale, clampPan, fitSize, maxScale, zoomAt,
} from './zoomMath';
import type { Size, Zoom } from './zoomMath';
import { ICON } from '../components/icons'

const TAP_SLOP = 6;          // px a press may wander and still be a tap
const DOUBLE_TAP_MS = 320;
const DOUBLE_TAP_PX = 32;
const SWIPE_PX = 56;         // a horizontal flick this long steps to the next image
const STEP = 1.5;            // the +/− buttons

// Our one history entry, shared by every mounted instance. React.StrictMode
// (dev) mounts, cleans up and remounts in one synchronous run; history.back()
// is asynchronous, so a back() issued by that first cleanup would land after
// the remount, and its popstate would close the view that just opened. So the
// entry is owned by the module, not the mount: cleanup only gives it up once
// no instance has taken it over by the end of the current microtask.
let owners = 0;
let entryPushed = false;

/** One history entry while mounted, so a back gesture closes the view. */
function useBackClosesView(onClose: () => void) {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    owners += 1;
    if (!entryPushed) {
      window.history.pushState({ voriImageZoom: true }, '');
      entryPushed = true;
    }
    const onPop = () => { entryPushed = false; closeRef.current(); };
    window.addEventListener('popstate', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      owners -= 1;
      queueMicrotask(() => {
        if (owners > 0 || !entryPushed) return; // remounted, or back already took it
        entryPushed = false;
        // closed some other way: take our own entry back off the stack
        if ((window.history.state as { voriImageZoom?: boolean } | null)?.voriImageZoom) {
          window.history.back();
        }
      });
    };
  }, []);
}

/** Zoom and pan as fractions of each picture's own fit size, so panes of
 *  different shapes (or stacked on a phone) can follow one another. */
interface Shared { s: number; fx: number; fy: number }
type Bus = Set<(z: Shared, from: object) => void>;

function Pane({ img, onClose, onStep, grouped, bus }: {
  img: Img;
  onClose: () => void;
  onStep: (dir: 1 | -1) => void;
  grouped: boolean;
  bus: Bus;
}) {
  const me = useRef({}).current;
  const viewport = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<Size>({ w: 0, h: 0 });
  const [zoom, setZoom] = useState<Zoom>(FIT);
  const zoomRef = useRef<Zoom>(FIT);
  const [animate, setAnimate] = useState<'in' | 'out' | null>(null);
  const animTimer = useRef<number | undefined>(undefined);

  const natural: Size = { w: img.w, h: img.h };
  const base = fitSize(natural, view);
  const max = maxScale(natural, base);
  const baseRef = useRef(base); baseRef.current = base;
  const viewRef = useRef(view); viewRef.current = view;
  const maxRef = useRef(max); maxRef.current = max;

  // The original is only worth fetching once zoomed in, and only where the
  // store would send a smaller copy: over the query channel, for an image
  // bigger than the copy. The local route already serves the original.
  const wantFull = zoom.s > 1 && viaQuery() && Math.max(img.w, img.h) > FIT_LONG_EDGE;
  const fit = useImageSrc(img.id, 'fit');
  const full = useImageSrc(img.id, 'full', wantFull);
  const src = wantFull && full.src ? full.src : fit.src;
  const failed = fit.failed && !full.src;

  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      setView({ w: r.width, h: r.height });
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // a resize can leave the pan out of bounds
  useEffect(() => { apply(clampPan(zoomRef.current, base, view), false); }, [view.w, view.h]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => () => window.clearTimeout(animTimer.current), []);

  // a group's panes zoom and pan together, so the same spot stays in view
  const applyRef = useRef(apply); applyRef.current = apply;
  useEffect(() => {
    const listen = (m: Shared, from: object) => {
      if (from === me) return;
      const b = baseRef.current;
      const z = clampPan({ s: Math.min(m.s, maxRef.current), x: m.fx * b.w, y: m.fy * b.h }, b, viewRef.current);
      applyRef.current(z, false, true);
    };
    bus.add(listen);
    return () => { bus.delete(listen); };
  }, [bus, me]);

  function apply(z: Zoom, animated: boolean, fromPeer = false) {
    const prev = zoomRef.current;
    if (!fromPeer && bus.size > 1) {
      const b = baseRef.current;
      const msg = { s: z.s, fx: b.w ? z.x / b.w : 0, fy: b.h ? z.y / b.h : 0 };
      bus.forEach((l) => l(msg, me));
    }
    zoomRef.current = z;
    setZoom(z);
    if (animated) {
      // zooming in is an enter, back to fit an exit: exits are faster
      setAnimate(z.s < prev.s ? 'out' : 'in');
      window.clearTimeout(animTimer.current);
      animTimer.current = window.setTimeout(() => setAnimate(null), 260);
    }
  }

  /** viewport-centre-relative coordinates of a client point */
  const rel = useCallback((cx: number, cy: number) => {
    const r = viewport.current?.getBoundingClientRect();
    return r ? { x: cx - r.left - r.width / 2, y: cy - r.top - r.height / 2 } : { x: 0, y: 0 };
  }, []);

  const zoomTo = (s: number, px: number, py: number, animated: boolean) =>
    apply(zoomAt(zoomRef.current, s, px, py, maxRef.current, baseRef.current, viewRef.current), animated);

  const toggle = (px: number, py: number) => {
    if (zoomRef.current.s > 1.01) apply(FIT, true);
    else zoomTo(actualScale(natural, baseRef.current), px, py, true);
  };

  // wheel / trackpad pinch (ctrlKey) — a native listener, because React's is
  // passive and the page must not scroll or browser-zoom underneath
  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      const p = rel(e.clientX, e.clientY);
      zoomTo(zoomRef.current.s * Math.exp(-dy * (e.ctrlKey ? 0.01 : 0.0015)), p.x, p.y, false);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [rel]); // eslint-disable-line react-hooks/exhaustive-deps

  // -- pointers --------------------------------------------------------------
  const pts = useRef(new Map<number, { x: number; y: number }>());
  const g = useRef({
    moved: false, multi: false, onImage: false, down: { x: 0, y: 0 }, last: { x: 0, y: 0 },
    pinch: null as null | { dist: number; mid: { x: number; y: number }; z0: Zoom },
    lastTap: { t: 0, x: 0, y: 0 },
  });

  const pinchState = () => {
    const [a, b] = [...pts.current.values()];
    return { dist: Math.hypot(a.x - b.x, a.y - b.y) || 1, mid: rel((a.x + b.x) / 2, (a.y + b.y) / 2) };
  };

  const onDown = (e: RPointerEvent) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    try { (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId); } catch { /* the pointer already ended */ }
    pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pts.current.size === 1) {
      g.current.moved = false;
      // pointer capture retargets the release to the viewport, so what was
      // pressed has to be noted on the way down
      g.current.onImage = (e.target as HTMLElement).tagName === 'IMG';
      g.current.multi = false;
      g.current.down = g.current.last = { x: e.clientX, y: e.clientY };
    } else if (pts.current.size === 2) {
      g.current.multi = true;
      g.current.pinch = { ...pinchState(), z0: zoomRef.current };
    }
  };

  const onMove = (e: RPointerEvent) => {
    const p = pts.current.get(e.pointerId);
    if (!p) return;
    p.x = e.clientX; p.y = e.clientY;
    const st = g.current;
    if (pts.current.size >= 2 && st.pinch) {
      const now = pinchState();
      const z = zoomAt(st.pinch.z0, st.pinch.z0.s * (now.dist / st.pinch.dist), st.pinch.mid.x, st.pinch.mid.y, maxRef.current, baseRef.current, viewRef.current);
      apply(clampPan({ ...z, x: z.x + now.mid.x - st.pinch.mid.x, y: z.y + now.mid.y - st.pinch.mid.y }, baseRef.current, viewRef.current), false);
      st.moved = true;
      return;
    }
    if (Math.hypot(e.clientX - st.down.x, e.clientY - st.down.y) > TAP_SLOP) st.moved = true;
    if (st.moved && zoomRef.current.s > 1) {
      const z = zoomRef.current;
      apply(clampPan({ s: z.s, x: z.x + e.clientX - st.last.x, y: z.y + e.clientY - st.last.y }, baseRef.current, viewRef.current), false);
    }
    st.last = { x: e.clientX, y: e.clientY };
  };

  const onUp = (e: RPointerEvent) => {
    if (!pts.current.has(e.pointerId)) return;
    pts.current.delete(e.pointerId);
    const st = g.current;
    if (pts.current.size === 1 && st.pinch) {
      // one finger left after a pinch: carry on panning from where it is
      st.pinch = null;
      const [only] = [...pts.current.values()];
      st.last = { x: only.x, y: only.y };
      return;
    }
    if (pts.current.size > 0) return;
    st.pinch = null;
    if (e.type === 'pointercancel') return;
    const dx = e.clientX - st.down.x, dy = e.clientY - st.down.y;
    if (!st.multi && st.moved && e.pointerType === 'touch' && zoomRef.current.s <= 1.01
        && Math.abs(dx) > SWIPE_PX && Math.abs(dx) > 2 * Math.abs(dy)) {
      onStep(dx < 0 ? 1 : -1);
      return;
    }
    if (st.multi || st.moved) return;
    // a tap
    if (st.onImage) {
      const p = rel(e.clientX, e.clientY);
      if (e.pointerType === 'touch') {
        const lt = st.lastTap;
        const now = e.timeStamp;
        if (now - lt.t < DOUBLE_TAP_MS && Math.hypot(e.clientX - lt.x, e.clientY - lt.y) < DOUBLE_TAP_PX) {
          st.lastTap = { t: 0, x: 0, y: 0 };
          toggle(p.x, p.y);
        } else st.lastTap = { t: now, x: e.clientX, y: e.clientY };
      } else toggle(p.x, p.y);
    } else {
      onClose(); // empty space around the picture
    }
  };

  const step = (k: number) => zoomTo(zoomRef.current.s * k, 0, 0, true);
  const zoomed = zoom.s > 1.01;
  const pct = base.w > 0 ? Math.round((zoom.s * base.w / natural.w) * 100) : 100;
  const sized = base.w > 0;

  const tag = grouped ? ` ${img.label ?? img.caption ?? 'image'}` : '';
  return (
    <div className="absolute inset-0">
      <div
        ref={viewport} data-testid="zoom-viewport"
        onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}
        className="absolute inset-0 select-none overflow-hidden"
        style={{ touchAction: 'none' }}
      >
        {failed ? (
          <div className="absolute inset-0 flex items-center justify-center text-label text-fg-faint">image unavailable</div>
        ) : src ? (
          <img
            src={src} alt={img.caption ?? img.label ?? ''} draggable={false}
            data-testid="zoom-image" data-zoom={zoom.s.toFixed(3)}
            className={`absolute left-1/2 top-1/2 max-w-none ${animate ? `image-zoom-${animate}` : ''} ${zoomed ? 'cursor-grab active:cursor-grabbing' : 'cursor-zoom-in'}`}
            style={{
              width: sized ? base.w : undefined, height: sized ? base.h : undefined,
              transform: `translate(-50%, -50%) translate(${zoom.x}px, ${zoom.y}px) scale(${zoom.s})`,
              willChange: 'transform',
            }}
          />
        ) : (
          <Skeleton className="absolute inset-0 !rounded-none" />
        )}
      </div>
      {grouped && (
        <span className="pointer-events-none absolute left-2 top-2 rounded-sm bg-bg px-sm py-3xs text-label uppercase text-fg-muted" style={{ opacity: 0.9 }}>
          {img.label ?? img.caption ?? ''}
        </span>
      )}
      <div className="absolute bottom-2 right-2 flex items-center gap-2xs rounded-sm bg-bg px-2xs" style={{ opacity: 0.92 }}>
        <button type="button" onClick={() => step(1 / STEP)} disabled={!zoomed} aria-label={`zoom out${tag}`}
                className="vori-tap-min p-2xs text-fg-faint transition hover:text-fg disabled:opacity-50">
          <Minus size={ICON.control} />
        </button>
        <span className="min-w-[4ch] text-center font-mono text-label text-fg-faint" data-testid="zoom-level">{pct}%</span>
        <button type="button" onClick={() => step(STEP)} disabled={zoom.s >= max - 0.001} aria-label={`zoom in${tag}`}
                className="vori-tap-min p-2xs text-fg-faint transition hover:text-fg disabled:opacity-50">
          <Plus size={ICON.control} />
        </button>
      </div>
    </div>
  );
}

const isTyping = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName));

/** Mount to open; unmount (via `onClose`) to leave. `units` is the push in
 *  order — each unit is one image or one group shown together — and `start`
 *  is the unit to open on, wherever inside a group the person tapped. */
export function ImageZoom({ units, start = 0, onClose }: {
  units: Img[][];
  start?: number;
  onClose: () => void;
}) {
  const isDesktop = useIsDesktop();
  const [at, setAt] = useState(() => Math.min(Math.max(start, 0), units.length - 1));
  useBackClosesView(onClose);
  useAction('overlay.close', onClose);

  const count = units.length;
  const step = useCallback((dir: 1 | -1) => setAt((i) => Math.min(count - 1, Math.max(0, i + dir))), [count]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return;
      if (e.key === 'ArrowRight') { step(1); e.preventDefault(); }
      else if (e.key === 'ArrowLeft') { step(-1); e.preventDefault(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [step]);

  const unit = units[at];
  const grouped = unit.length > 1;
  const many = count > 1;
  const bus = useMemo<Bus>(() => new Set(), [at]); // eslint-disable-line react-hooks/exhaustive-deps
  const title = grouped ? unit.map((m) => m.label ?? m.caption).filter(Boolean).join(' · ') || 'group'
    : unit[0].caption ?? unit[0].label ?? 'image';

  const arrow = (dir: 1 | -1) => (
    <button type="button" onClick={() => step(dir)} disabled={dir === 1 ? at >= count - 1 : at <= 0}
            aria-label={dir === 1 ? 'next image' : 'previous image'}
            className="vori-tap-min p-2xs text-fg-faint transition hover:text-fg disabled:opacity-50">
      {dir === 1 ? <ChevronRight size={ICON.control} /> : <ChevronLeft size={ICON.control} />}
    </button>
  );

  return (
    <FullScreenOverlay
      title={title}
      onClose={onClose}
      controls={
        <>
          {many && (
            <>
              {arrow(-1)}
              <span className="min-w-[6ch] text-center font-mono text-label text-fg-faint" data-testid="zoom-position">
                {at + 1} of {count}
              </span>
              {arrow(1)}
            </>
          )}
          <CloseButton onClose={onClose} ariaLabel="close image" />
        </>
      }
      footer={isDesktop
        ? `${many ? '← → to step · ' : ''}Click to toggle actual size · scroll to zoom · drag to pan${grouped ? ' · the pair moves together' : ''} · Esc to close`
        : `${many ? 'Swipe to step · ' : ''}Pinch to zoom · double-tap to toggle · drag to pan${grouped ? ' · the pair moves together' : ''}`}
    >
      <div
        key={at} data-testid="zoom-unit"
        className={`absolute inset-0 flex ${grouped && !isDesktop ? 'flex-col' : 'flex-row'} ${grouped ? 'gap-px bg-line' : ''}`}
      >
        {unit.map((img, i) => (
          <div key={img.id + i} className="relative min-h-0 min-w-0 flex-1 bg-bg">
            <Pane img={img} onClose={onClose} onStep={step} grouped={grouped} bus={bus} />
          </div>
        ))}
      </div>
    </FullScreenOverlay>
  );
}
