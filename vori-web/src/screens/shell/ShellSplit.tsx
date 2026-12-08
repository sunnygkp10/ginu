/**
 * The pane grid (design D2), the Agents wall's own arrangement: columns =
 * min(picked, panes, ⌊width / 340⌋, floor 1), rows = ⌈panes / columns⌉, each row an
 * equal share of the height down to a row floor, after which the grid scrolls.
 * A short last row keeps an inert filler per missing column so its panes stay
 * the width a full row would give them (AgentsScreen's `LiveGrid`, pointed at
 * rather than extracted). It shows exactly the shells it is given; a gap is
 * never filled.
 *
 * Panes keep stable keys by shell id, so a reassignment elsewhere never
 * remounts a terminal that didn't change.
 */

import { useEffect, useRef, useState } from 'react';
import type { ShellGroup, ShellRow } from 'vori-types';
import { PaneSwipe } from '../../components/PaneSwipe';
import { SplitPanels } from '../../components/SplitPanels';
import { useIsDesktop } from '../../app/useBreakpoint';
import { ShellPane } from './ShellPane';

/** the Agents wall's card width, so the two walls fit the same columns */
const MIN_PANE_WIDTH = 340;
const ROW_FLOOR = 280;

function useMeasuredWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null as unknown as T);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

/** The rows a grid of `columns` makes of `ids`: ceil(n / columns) rows, the last
 *  one short, every shell kept. Pure, so the arrangement is testable on its own. */
export function gridRows(ids: string[], columns: number): string[][] {
  const per = Math.max(1, Math.min(columns, ids.length || 1));
  const rows: string[][] = [];
  for (let i = 0; i < ids.length; i += per) rows.push(ids.slice(i, i + per));
  return rows;
}

export function ShellSplit({ ids, columns: asked, onFits, shells, groups, focused, onFocus, onChange, onNewShell, onClosePane }: {
  /** the shells to show, one per pane, already resolved */
  ids: string[];
  /** the picked column count; shells wrap into rows, none is hidden */
  columns: number;
  /** how many columns this width can carry, so the picker offers only those */
  onFits?: (n: number) => void;
  shells: ShellRow[];
  groups: ShellGroup[];
  focused: string;
  onFocus: (id: string) => void;
  /** the new ordered id list for the route */
  onChange: (ids: string[]) => void;
  /** New shell here: opens in the focused pane, which the click has just focused */
  onNewShell: () => void;
  /** Close pane — the shell keeps running */
  onClosePane: (id: string) => void;
}) {
  const isDesktop = useIsDesktop();
  const [paneRef, paneWidth] = useMeasuredWidth<HTMLDivElement>();
  // one pane filling the area; held by id, so the layout underneath is never touched
  const [maxId, setMaxId] = useState<string | null>(null);
  const maximised = isDesktop && ids.length > 1 && maxId && ids.includes(maxId) ? maxId : null;
  const fits = Math.max(1, Math.floor(paneWidth / MIN_PANE_WIDTH) || 1);
  useEffect(() => { onFits?.(fits); }, [fits, onFits]);
  const columns = Math.max(1, Math.min(asked, ids.length, fits));

  const assign = (slot: number, id: string) => {
    const next = [...ids];
    const elsewhere = next.indexOf(id);
    // picking a shell another pane holds swaps the two, never duplicates
    if (elsewhere >= 0 && elsewhere !== slot) next[elsewhere] = next[slot] ?? '';
    next[slot] = id;
    onChange(next.filter(Boolean));
  };
  const pane = (id: string, slot: number) => (
    <ShellPane key={id} id={id} row={shells.find((s) => s.id === id)} shells={shells} groups={groups} onScreen={ids}
               focus={ids.length > 1 ? (id === focused ? 'focused' : 'other') : undefined} onFocus={() => onFocus(id)}
               onReassign={(picked) => assign(slot, picked)} onNewShell={onNewShell} onClose={ids.length > 1 ? () => onClosePane(id) : undefined}
               maximised={maximised === id} onToggleMaximise={isDesktop && ids.length > 1 ? () => setMaxId(maximised === id ? null : id) : undefined} />
  );

  if (!isDesktop) {
    // mobile-view R3: one shell at a time, a swipe between them
    return (
      <div ref={paneRef} className="shell-split flex min-h-0 flex-1 flex-col">
        <PaneSwipe className="min-h-0 flex-1" panes={ids.map((id, slot) => ({
          key: id,
          label: shells.find((s) => s.id === id)?.name ?? id,
          content: pane(id, slot),
        }))} />
      </div>
    );
  }

  if (maximised) {
    return <div ref={paneRef} className="shell-split flex min-h-0 flex-1 flex-col">{pane(maximised, ids.indexOf(maximised))}</div>;
  }

  const rows = gridRows(ids, columns);
  return (
    <div ref={paneRef} className="shell-split flex min-h-0 flex-1 flex-col gap-md overflow-y-auto">
      {rows.map((row, r) => (
        <div key={r} className="flex" style={{ minHeight: ROW_FLOOR, flex: '1 1 0%' }}>
          <SplitPanels className="flex-1" minWidth={MIN_PANE_WIDTH} panes={[
            ...row.map((id, c) => ({ key: id, content: pane(id, r * columns + c) })),
            ...Array.from({ length: columns - row.length }, (_, i) => ({ key: `__filler-${i}`, content: null })),
          ]} />
        </div>
      ))}
    </div>
  );
}
