/**
 * The draggable boundary between a secondary nav column and its content
 * (Shell's `ShellNav`, and the manifest `ChildNav` behind Settings, Work
 * and Extensions — all three already share the one composition point in
 * `app/App.tsx`, so wiring it in there is every surface adopting it at
 * once). Below the desktop breakpoint this renders `nav` and `children`
 * in plain document order with no wrapper and no handle at all — a
 * draggable divider is meaningless once the nav has already collapsed to
 * its mobile row/index behaviour.
 *
 * Dragging writes the new width straight to the DOM (a ref, not state)
 * on every pointermove, rAF-throttled — React only re-renders once, on
 * pointerup, to commit and persist. That's what keeps the content pane
 * from re-rendering on every pixel of movement: `nav`/`children` are
 * elements the caller already built, so this component's own re-renders
 * never touch their subtree.
 *
 * Collapsing to 0 width was previously reachable only by dragging past
 * the midpoint of `min`, or by focusing the (invisible until hover)
 * separator and pressing Enter — nothing at rest told anyone it was
 * there. The chevron button on the boundary is the one, discoverable
 * path to the same `commit`; drag and keyboard both still work. It's
 * pinned to the TOP of the column, not centred on it — that's where a
 * person looks for a panel control, and it keeps its place regardless of
 * how tall the nav's own content happens to be.
 *
 * The nav column is a floating `Sheet` (design system §4.1, the sibling of
 * the content sheet), and the 8px handle column is the gutter between the
 * two, so the base shows through between them even at rest.
 *
 * `useNavSplitFrame` (exported below) hands the current width/collapsed
 * state and an `expandTo(min)` down to whatever's rendered as `nav` — the
 * one way that content asks its own frame to widen, through the same
 * clamp/persist `commit` a drag already goes through. Work's card view is
 * the first caller (it wants more room than the list ever needed); any
 * other nav column can reach for the same hook rather than this file
 * growing a per-surface case for each one that wants it.
 */

import { PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { useIsDesktop } from '../app/useBreakpoint';
import { IconButton } from './IconButton';
import { PaneHeader } from './Header';
import { Sheet } from './Sheet';
import { Tooltip } from './Tooltip';
import { ICON } from './icons'

const STEP = 24;

/** Width of the collapsed column: a slim rail holding the expand control
 *  and, where the nav supplies them, one icon per section. */
const RAIL_W = 56;

function clamp(n: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, n));
}

function storageKey(surface: string): string {
  return `vori.navsplit.${surface}`;
}

interface Stored { w: number; collapsed: boolean }

interface NavSplitFrame {
  /** current width in px, 0 when collapsed */
  width: number;
  collapsed: boolean;
  toggle: () => void;
  /** widen (and un-collapse) the column to at least `min` px, through the
   *  same clamp/persist path a drag or a keyboard resize goes through —
   *  for nav content that needs room it doesn't have yet (so far: Work's
   *  card view), never a second way to set an arbitrary width. A no-op
   *  once the column is already at least that wide. */
  expandTo: (min: number) => void;
}

const NavSplitFrameContext = createContext<NavSplitFrame | null>(null);

/** null outside a `NavSplit`, and on the phone/narrow layout
 *  where the split never mounts — there's no frame to widen there, the
 *  column is already the full, unconstrained width. Both slots share the
 *  frame so a content toolbar can toggle the same persisted split. */
export function useNavSplitFrame(): NavSplitFrame | null {
  return useContext(NavSplitFrameContext);
}

function readStored(surface: string, defaultWidth: number, min: number, max: number): Stored {
  try {
    const raw = localStorage.getItem(storageKey(surface));
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<Stored>;
      if (typeof parsed.w === 'number') {
        return { w: clamp(parsed.w, min, max), collapsed: Boolean(parsed.collapsed) };
      }
    }
  } catch { /* corrupt or blocked storage — fall through to the default */ }
  return { w: defaultWidth, collapsed: false };
}

export function NavSplit({ surface, title, nav, rail, children, defaultWidth = 220, min = 160, max = 420 }: {
  /** persistence key — a terminal list and a settings list want different
   *  widths, so this is per surface, never global */
  surface: string;
  /** heading of the column's own header row, which carries the collapse control;
   *  leave off when the nav draws its own header (Shell) and place `NavCollapseButton` in it */
  title?: string;
  nav: ReactNode;
  /** what the collapsed rail shows under the expand control (icons only) */
  rail?: ReactNode;
  children: ReactNode;
  defaultWidth?: number;
  min?: number;
  max?: number;
}) {
  const isDesktop = useIsDesktop();
  const initial = useRef(readStored(surface, defaultWidth, min, max)).current;
  const [width, setWidth] = useState(initial.collapsed ? 0 : initial.w);
  const [collapsed, setCollapsed] = useState(initial.collapsed);
  const [dragging, setDragging] = useState(false);
  const navBoxRef = useRef<HTMLElement>(null);
  const lastExpanded = useRef(initial.w);

  useLayoutEffect(() => {
    const el = navBoxRef.current;
    if (!el) return;
    el.style.setProperty('--navsplit-dur', collapsed ? 'var(--dur-exit)' : 'var(--dur-enter)');
    el.style.width = `${collapsed ? RAIL_W : width}px`;
  }, [width, collapsed]);

  const commit = (w: number) => {
    const next = clamp(w, 0, max);
    const isCollapsed = next < min / 2;
    const finalWidth = isCollapsed ? 0 : Math.max(next, min);
    setCollapsed(isCollapsed);
    setWidth(finalWidth);
    if (!isCollapsed) lastExpanded.current = finalWidth;
    try {
      localStorage.setItem(storageKey(surface), JSON.stringify({ w: lastExpanded.current, collapsed: isCollapsed }));
    } catch { /* private mode or full storage — the width just won't survive a reload */ }
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    e.preventDefault();
    const handle = e.currentTarget;
    handle.focus();
    handle.setPointerCapture(e.pointerId);
    setDragging(true);
    const startX = e.clientX;
    const startWidth = collapsed ? 0 : width;
    let pending = startWidth;
    let raf = 0;
    const apply = () => {
      raf = 0;
      if (navBoxRef.current) {
        const shown = pending < min / 2 ? RAIL_W : clamp(pending, min, max);
        navBoxRef.current.style.width = `${shown}px`;
      }
    };
    const onMove = (ev: PointerEvent) => {
      pending = clamp(startWidth + (ev.clientX - startX), 0, max);
      if (!raf) raf = requestAnimationFrame(apply);
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      if (raf) cancelAnimationFrame(raf);
      setDragging(false);
      commit(pending);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const current = collapsed ? 0 : width;
    if (e.key === 'ArrowLeft') { e.preventDefault(); commit(clamp(current - STEP, min, max)); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); commit(clamp(current + STEP, min, max)); }
    else if (e.key === 'Home') { e.preventDefault(); commit(0); }
    else if (e.key === 'End') { e.preventDefault(); commit(max); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); commit(collapsed ? lastExpanded.current : 0); }
  };

  // Phone/narrow: no split concept at all — nav and content stack in the
  // parent's own flex-col, exactly as they did before this component
  // existed, and the handle never mounts.
  if (!isDesktop) return <>{nav}{children}</>;

  const toggle = <NavCollapseButton frame={{ collapsed, toggle: () => commit(collapsed ? lastExpanded.current : 0) }} name={title ?? surface} />;

  const frame: NavSplitFrame = {
    width: collapsed ? 0 : width,
    collapsed,
    toggle: () => commit(collapsed ? lastExpanded.current : 0),
    expandTo: (min) => { if ((collapsed ? 0 : width) < min) commit(min); },
  };

  return (
    <NavSplitFrameContext.Provider value={frame}>
      <Sheet
        ref={navBoxRef}
        level="sheet"
        className={`flex h-full shrink-0 flex-col overflow-hidden ${dragging ? '' : 'vori-navsplit-collapse'}`}
        style={{ width: collapsed ? RAIL_W : width }}
      >
        {collapsed ? (
          <>
            <PaneHeader className="justify-center !px-0">{toggle}</PaneHeader>
            {rail != null && <div className="flex min-h-0 flex-1 flex-col items-center gap-3xs overflow-y-auto py-sm">{rail}</div>}
          </>
        ) : (
          <div className="flex h-full min-h-0 flex-col" style={{ minWidth: width }}>
            {title != null && <PaneHeader title={title} actions={toggle} className="!pr-sm" />}
            <div className="min-h-0 flex-1 overflow-hidden">{nav}</div>
          </div>
        )}
      </Sheet>
      {/* The edge belongs to the drag alone: a 1px line with a 20px invisible
       *  grab zone (the ::before reaches into both sheets). The collapse
       *  control lives in the list's header, never here. */}
      <div className="relative z-10 flex h-full shrink-0">
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label={`resize the ${surface} list`}
          aria-valuenow={collapsed ? 0 : width}
          aria-valuemin={0}
          aria-valuemax={max}
          tabIndex={0}
          onPointerDown={onPointerDown}
          onKeyDown={onKeyDown}
          className="group relative flex h-full w-2 cursor-col-resize touch-none select-none items-center justify-center before:absolute before:inset-y-0 before:-left-sm before:-right-sm before:content-['']"
        >
          <span
            aria-hidden
            className={`h-full w-px transition-colors duration-micro ${dragging ? 'bg-focus' : 'bg-transparent group-hover:bg-line group-focus-visible:bg-focus'}`}
          />
        </div>
      </div>
      {children}
    </NavSplitFrameContext.Provider>
  );
}

/** The collapse/expand control: a ghost IconButton at the normal tap size.
 *  NavSplit puts it in the list's header row, and in the slim rail when
 *  collapsed; a nav with its own header places it there itself. */
export function NavCollapseButton({ frame, name }: { frame: { collapsed: boolean; toggle: () => void }; name: string }) {
  const { collapsed } = frame;
  return (
    <Tooltip content={collapsed ? 'Expand the list' : 'Collapse the list'} side={collapsed ? 'right' : 'bottom'}>
      <IconButton
        variant="ghost"
        tooltip={false}
        label={`${collapsed ? 'Expand' : 'Collapse'} the ${name.toLowerCase()} list`}
        aria-expanded={!collapsed}
        onClick={frame.toggle}
      >
        {collapsed ? <PanelLeftOpen size={ICON.control} strokeWidth={1.5} /> : <PanelLeftClose size={ICON.control} strokeWidth={1.5} />}
      </IconButton>
    </Tooltip>
  );
}
