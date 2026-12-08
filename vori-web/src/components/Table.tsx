/**
 * TABLE: one real table (ARIA, built of divs so it can reflow) for a list of
 * things that each have the same few facts and an action. A screen passes the
 * columns and renders a `TableRow` of `TableCell`s per item; it never draws
 * its own grid, rule or phone layout.
 *
 * The `primary` column is the thing's name; the `action` column is always the
 * last one, right-aligned, so a button sits in the same place on every row.
 * At 620px of the table's own width it becomes two columns, primary and action,
 * with the other facts stacked under the name, each carrying its label.
 */

import './table.css';
import type { CSSProperties, ReactNode } from 'react';
import { ROW_RULE } from './Divider';

export interface TableColumn {
  label: string;
  /** CSS track for this column, e.g. 'minmax(0, 2fr)' or 'auto' */
  width: string;
  kind?: 'primary' | 'action';
}

const KIND_CLASS = { primary: ' vori-table-primary', action: ' vori-table-action' } as const;

export function Table({ columns, label, children, className = '' }: {
  columns: readonly TableColumn[]; label: string; children: ReactNode; className?: string;
}) {
  const style = { '--table-cols': columns.map((c) => c.width).join(' ') } as CSSProperties;
  return (
    <div role="table" aria-label={label} style={style} className={`vori-table ${ROW_RULE.between} ${className}`.trim()}>
      <div role="row" className="vori-table-row vori-table-head">
        {columns.map((c) => (
          <div role="columnheader" key={c.label} className={`vori-table-cell text-label font-medium uppercase text-fg-muted${c.kind ? KIND_CLASS[c.kind] : ''}`}>{c.label}</div>
        ))}
      </div>
      {children}
    </div>
  );
}

export function TableRow({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div role="row" className={`vori-table-row ${className}`.trim()}>{children}</div>;
}

export function TableCell({ label, kind, children, className = '' }: {
  /** the column's label, repeated here for the stacked phone layout */
  label: string; kind?: 'primary' | 'action'; children: ReactNode; className?: string;
}) {
  return (
    <div role={kind === 'primary' ? 'rowheader' : 'cell'} className={`vori-table-cell${kind ? KIND_CLASS[kind] : ''} ${className}`.trim()}>
      {kind !== 'action' && kind !== 'primary' && <span className="vori-table-label text-label uppercase text-fg-muted" aria-hidden="true">{label}</span>}
      {kind === 'primary' || kind === 'action' ? children : <div className="min-w-0">{children}</div>}
    </div>
  );
}
