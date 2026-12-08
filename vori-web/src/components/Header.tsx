/**
 * The three header components. A screen may not hand-build a header bar, a
 * page title or a section heading: it composes one of these, and the
 * component owns height, padding, weight and face.
 *
 *   PaneHeader     the 36px bar on top of a pane (conversation, overview,
 *                  scratchpad, agents, IDE, info panel, task detail). Height
 *                  comes from `--pane-header-h` through the
 *                  `.vori-pane-header` class, which only PaneHeader applies
 *                  — two panes side by side keep their rules on one line.
 *   PageHeader     lives in ./PageHeader.tsx (re-exported here): the one page
 *                  header, title or breadcrumb, description, info, action.
 *   SectionHeader  an `h2` inside a page: `heading` (the default) or the
 *                  mono uppercase `eyebrow`.
 *
 * Slots, in order: title, count, info, actions. `children` is for a pane
 * whose left side is not a plain title (a tab strip, a metadata line); it
 * renders where the title would.
 */

import type { HTMLAttributes, ReactNode } from 'react';
import { ROW_RULE } from './Divider';

type PaneHeaderProps = Omit<HTMLAttributes<HTMLDivElement>, 'title'> & {
  title?: ReactNode;
  /** a number or short text beside the title (a count, not a status) */
  count?: ReactNode;
  /** the surface's info icon */
  info?: ReactNode;
  /** right-aligned controls */
  actions?: ReactNode;
};

export function PaneHeader({
  title, count, info, actions, children, className, ...rest
}: PaneHeaderProps) {
  // the one place `.vori-pane-header` is applied (see index.css)
  return (
    <div
      {...rest}
      className={`vori-pane-header flex shrink-0 items-center gap-md ${ROW_RULE.below} px-lg${className ? ` ${className}` : ''}`}
    >
      {title != null && (
        <span className="min-w-0 truncate text-heading font-semibold text-fg">{title}</span>
      )}
      {count != null && <span className="shrink-0 font-mono text-body text-fg-faint">{count}</span>}
      {children}
      {info}
      {actions != null && <div className="ml-auto flex shrink-0 items-center gap-sm">{actions}</div>}
    </div>
  );
}

export { PageHeader } from './PageHeader';

export type SectionHeaderVariant = 'heading' | 'eyebrow';

const SECTION_CLASS: Record<SectionHeaderVariant, string> = {
  heading: 'text-heading text-fg',
  eyebrow: 'font-mono text-label uppercase text-fg-faint',
};

export function SectionHeader({
  children, variant = 'heading', className, id,
}: {
  children: ReactNode;
  variant?: SectionHeaderVariant;
  className?: string;
  id?: string;
}) {
  return (
    <h2 id={id} className={`${SECTION_CLASS[variant]}${className ? ` ${className}` : ''}`}>
      {children}
    </h2>
  );
}
