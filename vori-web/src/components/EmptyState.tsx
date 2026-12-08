/**
 * The zero-item shape (extshell brief): an icon, one sentence, and a
 * say-it hint — the same `◉‿◉ say it: “…”` convention
 * ExtensionsScreen.tsx already uses (creation across every Extensions
 * area is conversational first; the hint says what to say, not where to
 * click).
 * `sayItHint` is optional because an area whose creation door does not
 * exist yet must not print one. A hint that names a door nobody built is
 * worse than no hint: the honest ones are what teach the user to believe the
 * next one. Every area has one now — Integrations was the last without,
 * and got its create/edit/delete door in B3 (`integrationsdoor`).
 */
import { forwardRef, type ReactNode } from 'react';

export function EmptyState({ icon, heading, description, message, action, sayItHint, role, plain }: {
  role?: 'status';
  /** sits straight on the surface it is in: no dashed box and no radius. For a
   *  state inside a sheet, where a box would be a box inside a box. */
  plain?: boolean;
  icon?: ReactNode;
  /** bold one-line title: sentence case, no full stop ("No matches"). */
  heading?: string;
  /** one sentence under the heading. */
  description?: string;
  /** alias for `description`, kept so Extensions callers only change an import path. */
  message?: string;
  /** a button or link offered under the copy. */
  action?: ReactNode;
  /** the phrase to say out loud, e.g. “make an agent that triages alarms”.
   *  Omitted when the area has no creation door yet. */
  sayItHint?: string;
}) {
  return (
    <div role={role} className={`flex flex-1 flex-col items-center justify-center gap-md p-3xl text-center${plain ? '' : ' rounded-md border border-dashed border-line'}`}>
      {icon && <span className="text-fg-faint">{icon}</span>}
      {heading && <h3 className="max-w-sm text-body font-medium text-fg">{heading}</h3>}
      {(description ?? message) && <p className="max-w-sm text-body text-fg-muted">{description ?? message}</p>}
      {action}
      {sayItHint && (
        <span className="flex items-center gap-sm font-mono text-body text-fg-faint">
          <span className="font-mono text-body font-semibold" style={{ color: 'var(--listening)' }}>◉‿◉</span>
          say it: {sayItHint}
        </span>
      )}
    </div>
  );
}

/** One quiet line for an empty list inside a larger surface. Sentence case,
 *  no full stop on a heading-style line ("No matches"). Not an error. */
export const EmptyLine = forwardRef<HTMLParagraphElement, { children: ReactNode; className?: string }>(
  function EmptyLine({ children, className = '' }, ref) {
    return <p ref={ref} className={`text-body text-fg-muted ${className}`.trim()}>{children}</p>;
  },
);
