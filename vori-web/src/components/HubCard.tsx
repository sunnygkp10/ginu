/**
 * A hub card (phone Live and Library, mobile nav v2 §4 D1/D2): icon, name,
 * chevron, one big number with its caption, then up to three lines. The whole
 * card is a link to the surface it summarises. `accent` draws the left edge
 * that says "this one needs you".
 *
 * `loading` replaces the number and the lines with bars. It is the card's
 * answer to "the slice has not arrived, or is catching up": a guessed zero or
 * an old number would read as a fact, so there is no in-between state.
 */

import type { LucideIcon } from 'lucide-react';
import { Skeleton } from './SurfaceSkeleton';
import { EmptyLine } from './EmptyState';
import { ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Sheet } from './Sheet';
import { ICON } from './icons'
import { ROW_RULE } from './Divider';

export function HubCard({ to, icon: Icon, name, loading, number, caption, accent, children }: {
  to: string;
  icon: LucideIcon;
  name: string;
  loading: boolean;
  /** the big number; omitted for a card whose headline is a sentence */
  number?: ReactNode;
  /** omitted for a card that is only its lines */
  caption?: ReactNode;
  accent?: boolean;
  /** the lines — `HubLine`s, or one faint `HubEmpty` */
  children?: ReactNode;
}) {
  return (
    <Sheet
      level="raised"
      as={Link}
      {...{ to }}
      data-hub-card={name.toLowerCase()}
      data-accent={accent ? '' : undefined}
      // the "needs you" edge is a width and a colour, neither of which a
      // Sheet's className may carry
      style={accent ? { borderLeftWidth: 2, borderLeftColor: 'var(--accent)' } : undefined}
      className="flex flex-col gap-md px-lg pb-md pt-lg text-fg"
    >
      <span className="flex items-center gap-md">
        <Icon size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
        <span className="flex-1 text-subhead font-semibold">{name}</span>
        <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
      </span>
      {loading ? (
        <span role="status" aria-label={`Loading ${name}`} className="flex flex-col gap-md">
          <Skeleton className="h-6 w-2/5" />
          <span className={`flex flex-col pt-sm ${ROW_RULE.above}`}>
            <Skeleton className="h-4 w-4/5" />
          </span>
        </span>
      ) : (
        <>
          {(number !== undefined || caption) && (
            <span className="flex items-baseline gap-sm">
              {number !== undefined && (
                <b data-hub-number className="font-mono text-heading font-semibold"
                   style={accent ? { color: 'var(--accent-text)' } : undefined}>{number}</b>
              )}
              {caption && <span className="text-body text-fg-muted">{caption}</span>}
            </span>
          )}
          {children && <span className={`flex flex-col ${number !== undefined || caption ? ROW_RULE.above : ''}`}>{children}</span>}
        </>
      )}
    </Sheet>
  );
}

/** one line of a card: glyph, text, and a faint mono tail (a timer, a state) */
export function HubLine({ glyph, children, tail }: {
  glyph?: ReactNode; children: ReactNode; tail?: ReactNode;
}) {
  return (
    <span data-hub-line className={`flex min-h-[30px] items-center gap-sm last:after:hidden ${ROW_RULE.below}`}>
      {glyph}
      <span className="min-w-0 flex-1 truncate text-body">{children}</span>
      {tail && <span className="shrink-0 font-mono text-label text-fg-faint">{tail}</span>}
    </span>
  );
}

/** the one faint line a card with nothing to show says so with */
export function HubEmpty({ children }: { children: ReactNode }) {
  return <EmptyLine className="py-xs">{children}</EmptyLine>;
}
