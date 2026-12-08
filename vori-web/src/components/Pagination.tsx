/**
 * PAGINATION: the Material table footer, the one pager in the app.
 *
 *     Rows per page: [25 ▾]    26–50 of 143    |<  <  >  >|
 *
 * Rows-per-page select, the range, then first / previous / next / last icon
 * buttons — no numbered page buttons, however many records there are. Pages
 * are zero-free for the caller (`page` is 1-based, as the URL carries it).
 * Hidden when everything fits on the smallest page size. On a phone only the
 * range and previous / next remain.
 */

import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight } from 'lucide-react';
import { Dropdown } from './Dropdown';
import { IconButton } from './IconButton';
import { ICON } from './icons';
import { ROW_RULE } from './Divider';

export const PAGE_SIZES = [10, 25, 50] as const;

export function Pagination({ page, pageSize, total, onPage, onPageSize, sizes = PAGE_SIZES }: {
  /** 1-based */
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
  /** omit to drop the rows-per-page select */
  onPageSize?: (size: number) => void;
  sizes?: readonly number[];
}) {
  if (total <= Math.min(...sizes)) return null;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const at = Math.min(Math.max(1, page), pages);
  const from = (at - 1) * pageSize + 1;
  const to = Math.min(total, at * pageSize);
  const icon = { size: ICON.control, strokeWidth: 1.5, 'aria-hidden': true } as const;
  const first = at <= 1;
  const last = at >= pages;
  return (
    <nav aria-label="Pagination"
         className={`flex shrink-0 flex-wrap items-center justify-end gap-md pt-sm text-body text-fg-muted ${ROW_RULE.above}`}>
      {onPageSize && (
        <span className="hidden items-center gap-sm whitespace-nowrap md:flex">
          Rows per page:
          <Dropdown aria-label="Rows per page" value={String(pageSize)}
                    onChange={(v) => onPageSize(Number(v))}
                    options={sizes.map((s) => ({ value: String(s), label: String(s) }))} />
        </span>
      )}
      <span aria-live="polite">{from}–{to} of {total}</span>
      <span className="flex items-center gap-2xs">
        <IconButton variant="ghost" size="compact" label="First page" disabled={first}
                    className="hidden md:inline-flex" onClick={() => onPage(1)}>
          <ChevronsLeft {...icon} />
        </IconButton>
        <IconButton variant="ghost" size="compact" label="Previous page" disabled={first}
                    onClick={() => onPage(at - 1)}>
          <ChevronLeft {...icon} />
        </IconButton>
        <IconButton variant="ghost" size="compact" label="Next page" disabled={last}
                    onClick={() => onPage(at + 1)}>
          <ChevronRight {...icon} />
        </IconButton>
        <IconButton variant="ghost" size="compact" label="Last page" disabled={last}
                    className="hidden md:inline-flex" onClick={() => onPage(pages)}>
          <ChevronsRight {...icon} />
        </IconButton>
      </span>
    </nav>
  );
}
