/**
 * The step list (htmlpad design 15.2, task S.1): one row per step with its
 * number, its label and, for a recording's chapter list, a time column.
 * The current row is marked with `aria-current`; a tap calls `onPick`.
 * Pure — no store, no connection — so the stepper's disclosure and the
 * player's chapters (3E.6) are the same component with different props.
 *
 * Roving focus: one row is in the tab order (the current one, or the first
 * when nothing is current); ArrowUp/ArrowDown, Home and End move focus
 * between rows. Enter or Space on a row picks it (it is a button).
 *
 * Only `--doc-*` and `--font-*` tokens colour and face it; size is by
 * role (`text-body`), and a row is at least 44 px tall (`min-h-11`).
 */

import { useCallback, useRef } from 'react';
import type { KeyboardEvent } from 'react';

export interface StepRow {
  label: string;
  /** Seconds into a recording; the time column shows only when some row has one. */
  time?: number;
}

export interface StepListProps {
  steps: StepRow[];
  /** 0-based index of the current row; -1 or absent for none. */
  current?: number;
  onPick: (index: number) => void;
  /** Show the time column (a recording's chapter list). */
  showTime?: boolean;
}

/** `m:ss`, or `h:mm:ss` from an hour up. */
export function formatTime(seconds: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

export function StepList({ steps, current = -1, onPick, showTime = false }: StepListProps) {
  const rows = useRef<Array<HTMLButtonElement | null>>([]);
  const tabbable = current >= 0 && current < steps.length ? current : 0;

  const onKey = useCallback((e: KeyboardEvent, i: number) => {
    const last = steps.length - 1;
    let to = -1;
    if (e.key === 'ArrowDown') to = Math.min(i + 1, last);
    else if (e.key === 'ArrowUp') to = Math.max(i - 1, 0);
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = last;
    if (to < 0) return;
    e.preventDefault();
    rows.current[to]?.focus();
  }, [steps.length]);

  return (
    <ol
      className="m-0 list-none p-0"
      style={{ color: 'var(--doc-ink)', fontFamily: 'var(--font-label)' }}
      data-step-list=""
    >
      {steps.map((row, i) => {
        const isCurrent = i === current;
        return (
          <li key={i} className="m-0 p-0">
            <button
              type="button"
              ref={(el) => { rows.current[i] = el; }}
              tabIndex={i === tabbable ? 0 : -1}
              aria-current={isCurrent ? 'step' : undefined}
              onClick={() => onPick(i)}
              onKeyDown={(e) => onKey(e, i)}
              className="text-body flex min-h-11 w-full cursor-pointer items-center gap-sm border-0 bg-transparent px-sm text-left"
              style={{
                color: isCurrent ? 'var(--doc-heading)' : 'var(--doc-ink)',
                background: isCurrent ? 'var(--doc-quote-tint)' : 'transparent',
                boxShadow: isCurrent ? 'inset 2px 0 0 var(--doc-quote-bar)' : 'none',
                fontWeight: isCurrent ? 600 : 400,
                fontFamily: 'inherit',
                borderBottom: '1px solid var(--doc-rule)',
              }}
            >
              <span style={{ color: 'var(--doc-ink-muted)', minWidth: '2ch' }}>{i + 1}</span>
              <span className="min-w-0 flex-1">{row.label}</span>
              {showTime && row.time != null ? (
                <span style={{ color: 'var(--doc-ink-muted)', fontVariantNumeric: 'tabular-nums' }}>
                  {formatTime(row.time)}
                </span>
              ) : null}
            </button>
          </li>
        );
      })}
    </ol>
  );
}

export default StepList;
