/**
 * PageHeader: the one header every page uses (design review X2). A title, an
 * optional one-line description, the surface's info icon, and one slot at the
 * right for the page's primary action.
 *
 * The title is one of two things, never both: `children` when the page needs
 * a name the route does not give it (an `h1` at the title role: Work, Help),
 * otherwise the route's own breadcrumb, whose last crumb is the page's name
 * (Tasks, Memory, Settings and Extensions). So a page with a side column never
 * shows its name twice.
 */

import type { ReactNode } from 'react';
import { Breadcrumb } from '../app/crumbs';

export type PageHeaderProps = {
  /** a title the route does not already give; omit to let the breadcrumb be it */
  children?: ReactNode;
  info?: ReactNode;
  /** the one primary action, right-aligned */
  actions?: ReactNode;
  /** a string becomes the standard muted line; a node is rendered as given */
  description?: ReactNode;
  className?: string;
};

export function PageHeader({ children, info, actions, description, className }: PageHeaderProps) {
  return (
    <header className={`flex shrink-0 flex-col gap-2xs${className ? ` ${className}` : ''}`}>
      <div className="flex items-center gap-md empty:hidden">
        {children != null ? <h1 className="min-w-0 text-title font-semibold text-fg">{children}</h1> : <Breadcrumb />}
        {info}
        {actions != null && <div className="ml-auto flex shrink-0 items-center gap-sm">{actions}</div>}
      </div>
      {typeof description === 'string'
        ? <p className="text-body text-fg-muted">{description}</p>
        : description}
    </header>
  );
}
