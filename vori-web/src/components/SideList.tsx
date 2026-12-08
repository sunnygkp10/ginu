/**
 * SIDE LIST — the one left-hand list of places: Backlog's folders, Memory's
 * topics. Rows are a label and an optional count; the chosen one carries
 * `aria-current` and the shared selection treatment (`vori-selection`, the
 * accent wash and edge every selected row in the app uses).
 *
 *  - `hideEmpty` drops rows whose count is 0 (never the selected one, so the
 *    list cannot lose the place you are standing on). Rows without a count
 *    are never "empty".
 *  - `collapsible` (a phone's use: the list sits above the content it
 *    drives) adds a header showing where you are, `aria-expanded`, that
 *    folds the rows away. Choosing a row folds it; it starts open unless
 *    `defaultFolded`.
 *
 *  - `framed` puts the whole list in a raised `Sheet` card with a faint
 *    `ROW_RULE` between rows (Memory's topics).
 *  - `ruled` is the same faint rule between rows with no card of its own, for
 *    a list already inside one (Backlog's folders, in NavSplit's Sheet): one
 *    card, never a card in a card.
 *
 * It renders a `<nav>` of buttons and nothing else — no scrolling or width
 * of its own, so the caller's column decides both.
 */

import { ChevronDown } from 'lucide-react';
import { useState } from 'react';
import { ROW_RULE } from './Divider';
import { ICON } from './icons';
import { Sheet } from './Sheet';
import { Count } from './Tag';

export interface SideListItem {
  key: string;
  label: string;
  count?: number;
  /** a small marker after the label, e.g. a status dot */
  badge?: React.ReactNode;
}

export interface SideListProps {
  items: SideListItem[];
  selected: string;
  onSelect: (key: string) => void;
  'aria-label': string;
  hideEmpty?: boolean;
  collapsible?: boolean;
  /** with `collapsible`: start folded, so a long list does not push the
   *  content it drives off a small screen. The header still shows where you are. */
  defaultFolded?: boolean;
  /** the list as one card, a faint rule between rows */
  framed?: boolean;
  /** the faint row rules without a card: for a list already inside one */
  ruled?: boolean;
  className?: string;
}

export function SideList({ items, selected, onSelect, 'aria-label': ariaLabel, hideEmpty, collapsible, defaultFolded, framed, ruled, className = '' }: SideListProps) {
  const [folded, setFolded] = useState(!!defaultFolded);
  const shown = hideEmpty ? items.filter((i) => i.key === selected || i.count === undefined || i.count > 0) : items;
  const current = items.find((i) => i.key === selected);
  const open = !collapsible || !folded;
  const body = (
    <>
      {collapsible && (
        <button type="button" aria-expanded={open} onClick={() => setFolded(open)}
                className="flex min-h-9 items-center gap-sm rounded-sm px-md text-left text-body text-fg transition hover:bg-hover">
          <span className="min-w-0 flex-1 truncate">{current?.label ?? ariaLabel}</span>
          {current?.count !== undefined && <Count className="shrink-0">{current.count}</Count>}
          <ChevronDown aria-hidden size={ICON.micro} strokeWidth={1.5}
                       className={`shrink-0 text-fg-faint transition ${open ? 'rotate-180' : ''}`} />
        </button>
      )}
      {open && shown.map((i) => {
        const on = i.key === selected;
        return (
          <button key={i.key} type="button" aria-current={on ? 'true' : undefined}
                  onClick={() => { onSelect(i.key); if (collapsible) setFolded(true); }}
                  className={`flex min-h-9 items-center gap-sm rounded-sm px-md text-left text-body transition ${on ? 'vori-selection text-fg' : 'text-fg-muted hover:bg-hover'}`}>
            <span className="min-w-0 flex-1 truncate">{i.label}</span>
            {i.badge}
            {i.count !== undefined && <Count className="shrink-0">{i.count}</Count>}
          </button>
        );
      })}
    </>
  );
  return framed
    ? <Sheet level="raised" as="nav" aria-label={ariaLabel} className={`flex w-full flex-col p-md ${ROW_RULE.between} ${className}`}>{body}</Sheet>
    : <nav aria-label={ariaLabel} className={`flex w-full flex-col ${ruled ? ROW_RULE.between : 'gap-2xs'} ${className}`}>{body}</nav>;
}
