/**
 * PaneSwipe (mobile-view R3): any surface that shows several panes at
 * once on a desk shows one at a time on a phone, with a swipe between
 * them. One component, reused — Shell first, then Home (two panes) and
 * Agents (one running agent per pane); nothing here is any caller's.
 *
 * Hand-rolled on native CSS scroll-snap, no dependency: the track is a
 * horizontal scroller with `scroll-snap-type: x mandatory`, each pane
 * `flex: 0 0 100%` and `scroll-snap-stop: always`, so a drag moves
 * exactly one pane and settles by itself. That is also the one mechanism
 * that settles the swipe-versus-scroll conflict R3 names, once, in here:
 * every pane's content sits in a wrapper with `overscroll-behavior-x:
 * contain`, so a drag that starts inside a nested horizontal scroller (a
 * Work shelf, a child-nav row) scrolls that scroller and, at its edge,
 * stops rather than bleeding into moving the track — while a drag on
 * plain content moves the track as ordinary touch-scroll.
 *
 * The affordance is mandatory: dots, and only dots — no numeric counter
 * at any pane count (task dotrail). Each dot is a real, tabbable button
 * that scrolls its pane into view, so the keyboard reaches every pane
 * through the same control — swipe is an addition, never the only route.
 * Which pane is current comes off one IntersectionObserver per pane
 * (threshold 0.6) against the track, the single source of truth the dots
 * read, not scrollLeft arithmetic.
 *
 * Past DOT_WINDOW panes the dot row itself would overflow, so it clips
 * to a fixed window and slides a transform so the active dot centres in
 * it — the rail has no gesture of its own, it just follows `active`.
 * Near either end the centring math clamps to 0 (or the max offset)
 * before it would pull the rail past its own start/end, so the first and
 * last couple of panes sit at their true position and the rail holds
 * still rather than centring pane one in the middle of a run. Dots
 * approaching either edge of the window shrink and fade, the standard
 * page-control cue that there's more off to that side. All panes still
 * expected in practice (8-10 at most) fit inside one window, so this is
 * dormant worst-case robustness, not a behaviour change.
 *
 * Controlled or not (task 11): `active`/`onActiveChange` are optional.
 * Given a number, the caller owns which pane is current — the track
 * follows it, and a swipe reports through `onActiveChange` instead of
 * setting internal state. Given neither, the component keeps its own
 * index exactly as before. Either way the component still owns DETECTING
 * the pane; the caller only decides what "current" means.
 *
 * No opinion on breakpoints: it renders wherever it is mounted, and the
 * caller decides to mount it only below md.
 */

import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { prefersReducedMotion } from '../app/reducedMotion';
import { Sheet } from './Sheet';

export interface Pane {
  key: string;
  label: string;
  content: ReactNode;
}

const reducedMotion = () => prefersReducedMotion();

// dot geometry, fixed regardless of --type-scale (these are w-7/gap-1, not
// text sizes): a button is 28px, gap-2xs between them is 4px.
const DOT_SIZE = 28;
const DOT_GAP = 4;
const DOT_SPACING = DOT_SIZE + DOT_GAP;
// the user's own worst case is 8-10 panes; below this the row renders exactly as
// it always has, no clip and no transform. Above it is dormant robustness.
const DOT_WINDOW = 10;
// dots this many slots from a window edge are full size; closer, they
// shrink and fade toward the edge as the page-control "more this way" cue.
const DOT_FADE_SLOTS = 2;

const clamp = (n: number, min: number, max: number) => Math.min(max, Math.max(min, n));

export function PaneSwipe({ panes, className = '', sheet = false, active: activeProp, onActiveChange }: {
  panes: Pane[];
  className?: string;
  /** the track and its dots live inside one `Sheet level="sheet"`, so the panes
   *  are a sheet that floats on the base and the dots sit on its bottom edge */
  sheet?: boolean;
  /** the current pane, when the caller owns it; omit for uncontrolled */
  active?: number;
  /** a swipe (or a pane-set correction) landed on another pane */
  onActiveChange?: (i: number) => void;
}) {
  const track = useRef<HTMLDivElement>(null);
  const [activeState, setActiveState] = useState(0);
  const controlled = typeof activeProp === 'number';
  const active = controlled ? activeProp : activeState;
  const keyList = panes.map((p) => p.key);
  const keys = keyList.join(' ');

  // Effects read these through refs so they can depend on `keys` alone —
  // re-observing every pane on every parent render would be wasteful,
  // and a stale closure over `active` was the bug the refs prevent.
  const activeRef = useRef(active);
  activeRef.current = active;
  const onChangeRef = useRef(onActiveChange);
  onChangeRef.current = onActiveChange;
  const controlledRef = useRef(controlled);
  controlledRef.current = controlled;

  const setActive = (i: number) => {
    if (!controlledRef.current) setActiveState(i);
    onChangeRef.current?.(i);
  };

  /** which pane the track is actually showing right now */
  const shownIndex = () => {
    const el = track.current;
    if (!el || el.clientWidth === 0) return 0;
    return Math.round(el.scrollLeft / el.clientWidth);
  };

  useEffect(() => {
    const el = track.current;
    if (!el) return;
    const children = Array.from(el.children) as HTMLElement[];
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (!e.isIntersecting) continue;
          const i = children.indexOf(e.target as HTMLElement);
          if (i >= 0 && i !== activeRef.current) setActive(i);
        }
      },
      { root: el, threshold: 0.6 },
    );
    children.forEach((c) => io.observe(c));
    return () => io.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys]);

  // Pane-set change: `active` is an index, and an index survives a pane
  // being removed or reordered underneath it while the observer stays
  // quiet (nothing scrolled). Revalidate against the previous key list:
  // if the pane that was current is gone, clamp; if it moved, follow it.
  // A correction, not a gesture — the track jumps, before paint.
  const prevKeys = useRef<string[]>(keyList);
  useLayoutEffect(() => {
    const before = prevKeys.current;
    prevKeys.current = keyList;
    if (before.join(' ') === keys) return;
    const current = activeRef.current;
    const wasKey = before[current];
    const stillAt = wasKey === undefined ? -1 : keyList.indexOf(wasKey);
    const next = stillAt >= 0 ? stillAt : Math.max(0, Math.min(current, keyList.length - 1));
    if (next !== current) setActive(next);
    const pane = track.current?.children[next] as HTMLElement | undefined;
    if (pane && shownIndex() !== next) {
      pane.scrollIntoView({ behavior: 'auto', inline: 'start', block: 'nearest' });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys]);

  const goTo = (i: number, behavior?: ScrollBehavior) => {
    const pane = track.current?.children[i] as HTMLElement | undefined;
    pane?.scrollIntoView({
      behavior: behavior ?? (reducedMotion() ? 'auto' : 'smooth'),
      inline: 'start', block: 'nearest',
    });
  };

  // Controlled: the parent moved `active` (a scratchpad push, say) — bring
  // the track to it. A swipe that the observer already reported lands
  // here too, with the pane already in view, and is a no-op by the check.
  useEffect(() => {
    if (!controlled) return;
    if (shownIndex() !== active) goTo(active);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [controlled, active]);

  const n = panes.length;
  const windowed = n > DOT_WINDOW;
  const windowWidth = DOT_WINDOW * DOT_SIZE + (DOT_WINDOW - 1) * DOT_GAP;
  // clamped centring: this is also the edge handling. Near either end the
  // ideal offset would carry the rail past its own start/end, the clamp
  // holds it at 0 (or the max), and the active dot lands at its true,
  // un-centred position — never sliding pane one to the middle of a run.
  const trackWidth = n * DOT_SPACING - DOT_GAP;
  const maxRailOffset = trackWidth - windowWidth;
  const railOffset = windowed
    ? clamp(active * DOT_SPACING + DOT_SIZE / 2 - windowWidth / 2, 0, maxRailOffset)
    : 0;
  const railTransition = reducedMotion() ? 'none' : 'transform var(--dur-swap) var(--ease-move)';

  const dotButton = (i: number) => {
    const p = panes[i];
    let dotStyle: CSSProperties = { background: i === active ? 'var(--accent)' : 'var(--fg-faint)' };
    let dotClassName = 'h-1.5 w-1.5 rounded-pill transition';
    if (windowed) {
      const center = i * DOT_SPACING + DOT_SIZE / 2 - railOffset;
      // fade toward a window edge only when it's hiding real dots — the
      // edge that coincides with the rail's own start or end (offset at
      // 0 or maxRailOffset) has nothing beyond it, so nothing to cue.
      const fromLeft = railOffset > 0 ? center / DOT_SPACING : Infinity;
      const fromRight = railOffset < maxRailOffset ? (windowWidth - center) / DOT_SPACING : Infinity;
      const t = clamp(Math.min(fromLeft, fromRight) / DOT_FADE_SLOTS, 0, 1);
      const scale = 0.4 + 0.6 * t;
      const opacity = 0.3 + 0.7 * t;
      dotClassName = 'h-1.5 w-1.5 rounded-pill';
      dotStyle = { ...dotStyle, transform: `scale(${scale})`, opacity, transition: railTransition };
    }
    return (
      <button
        key={p.key}
        type="button"
        aria-label={`pane ${i + 1} of ${n}: ${p.label}`}
        aria-current={i === active ? 'true' : undefined}
        onClick={() => goTo(i)}
        // the visible dot stays 28px; vori-tap-min adds the 44px hit
        // area a finger needs (mobile-view R6) and nothing else
        className={`vori-tap-min flex h-7 w-7 items-center justify-center${windowed ? ' shrink-0' : ''}`}
      >
        <span className={dotClassName} style={dotStyle} />
      </button>
    );
  };

  const body = (
    <>
      <div
        ref={track}
        className="flex min-h-0 flex-1 overflow-x-auto overflow-y-hidden"
        // `pan-x`: tells the compositor up front that a horizontal drag
        // here is a scroll, not an ambiguous gesture to arbitrate — plain
        // `overflow-x-auto` scrolls fine without it, but the ambiguity
        // window it removes is exactly what an Android WebView's own
        // edge-swipe-back recognizer can win during (real-phone bug, : the
        // drag never reached this track at all). Harmless everywhere else — it
        // only narrows what this element claims, never widens it.
        style={{ scrollSnapType: 'x mandatory', scrollbarWidth: 'none', touchAction: 'pan-x' }}
      >
        {panes.map((p) => (
          <div
            key={p.key}
            data-pane={p.key}
            // `overflow-hidden`: a pane's own content (a long unwrapped
            // header row, an un-wrapped code span) has no business
            // painting past its own 100%-width box — without this a wide
            // child doesn't just scroll, it bleeds into the NEXT pane's
            // space, visible the moment a swipe brings that pane on
            // screen (task 15 found the scratchpad pane leaking into the
            // conversation pane this way).
            className="flex h-full min-w-0 flex-col overflow-hidden"
            style={{ flex: '0 0 100%', scrollSnapAlign: 'start', scrollSnapStop: 'always', overscrollBehaviorX: 'contain' }}
          >
            {p.content}
          </div>
        ))}
      </div>
      {n > 1 && (
        windowed ? (
          <div className="flex shrink-0 items-center justify-center py-2xs">
            <div style={{ width: windowWidth, overflow: 'hidden' }}>
              <div className="flex gap-2xs" style={{ transform: `translateX(${-railOffset}px)`, transition: railTransition }}>
                {panes.map((_, i) => dotButton(i))}
              </div>
            </div>
          </div>
        ) : (
          // phone only: the 28px buttons already carry 11px of air either side of
          // the 6px dot, so the row's own py-2xs is dropped and the margins pull it
          // into the space above and below; the 44px hit area is untouched
          <div className="flex shrink-0 items-center justify-center gap-2xs py-2xs max-md:-mb-2xs max-md:-mt-2xs max-md:py-0">
            {panes.map((_, i) => dotButton(i))}
          </div>
        )
      )}
    </>
  );

  return (
    // the phone's docked voice bar publishes the room it takes over the
    // bottom of the screen (VoiceBar, --phone-voicebar-clearance); the
    // dots sit at the bottom, so reserve it — 0 wherever there is no pill
    <div className={`flex min-h-0 flex-col ${className}`}
         style={{ paddingBottom: 'var(--phone-voicebar-clearance, 0px)' }}>
      {sheet ? (
        <Sheet level="sheet" className="flex min-h-0 flex-1 flex-col overflow-hidden">{body}</Sheet>
      ) : body}
    </div>
  );
}
