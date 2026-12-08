/**
 * PAGER — the one way a long list is paged (Memory's Sessions, Notes and
 * Dreamer passes): previous, "Page N of M", next. The buttons are icon-only so
 * the row fits a list narrowed to 30% of the screen, or a phone. `pageCount`
 * is optional: a source that cannot say how many pages exist reads "Page N"
 * and enables next only while it knows there is more. A list that fits on one
 * page shows no pager at all.
 */

import { ChevronLeft, ChevronRight } from 'lucide-react';
import { Button } from './Button';
import { ICON } from './icons';

export function Pager({ page, pageCount, hasNext, onPrev, onNext, pending = false, className = '' }: {
  /** 1-based */
  page: number;
  pageCount?: number | null;
  hasNext: boolean;
  onPrev: () => void;
  onNext: () => void;
  /** a page is being fetched: the pressed button spins and both are held */
  pending?: boolean;
  className?: string;
}) {
  if (page <= 1 && !hasNext) return null;
  return (
    <nav aria-label="Pagination" className={`flex items-center justify-between gap-sm pt-md ${className}`}>
      <Button variant="ghost" size="compact" aria-label="Previous page" disabled={page <= 1 || pending} onClick={onPrev}>
        <ChevronLeft size={ICON.inline} aria-hidden="true" />
      </Button>
      <span className="text-body text-fg-faint" aria-live="polite">
        {pageCount ? `Page ${page} of ${pageCount}` : `Page ${page}`}
      </span>
      <Button variant="ghost" size="compact" aria-label="Next page" disabled={!hasNext || pending} onClick={onNext}>
        <ChevronRight size={ICON.inline} aria-hidden="true" />
      </Button>
    </nav>
  );
}
