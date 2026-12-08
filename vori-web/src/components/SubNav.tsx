/**
 * THE SUB-NAV FAMILY: the second column beside a section's content (Settings,
 * Extensions, Work, Shell). One reference, `ChildNav`'s: rows `px-lg py-sm`
 * (`px-lg` below md) behind a 2px transparent edge, a 16px icon at 1.5 stroke on the name's line, a
 * `text-body` name with an optional muted `text-body` description, and the
 * selection already defined by `.vori-selection` (accent tint plus the 3px
 * inset accent edge).
 *
 *   SubNav        the column: flex column, full height, a scroll region
 *   SubNavHeader  PaneHeader, so its rule lines up with every neighbouring pane
 *   SubNavGroup   an optional eyebrow, optional collapse, trailing actions
 *   SubNavRow     a link or a button; `depth` indents one level
 *
 * A screen composes these; it does not write its own second-column chrome.
 * Type follows the scope the column sits in, so mount a SubNav outside any
 * surface that re-bases the type ramp.
 */

import { ChevronDown, ChevronRight } from 'lucide-react';
import { forwardRef, useState, type HTMLAttributes, type ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { IconButton } from './IconButton';
import { PaneHeader, SectionHeader } from './Header';
import { ICON } from './icons'
import { ROW_RULE } from './Divider';

export function SubNav({ label, header, footer, className, children, ...rest }: {
  /** accessible name of the navigation landmark */
  label: string;
  /** a `SubNavHeader`, plus anything pinned under it (a search field) */
  header?: ReactNode;
  /** pinned under the scroll region, ruled off (a view toggle) */
  footer?: ReactNode;
  className?: string;
  children: ReactNode;
} & Omit<HTMLAttributes<HTMLElement>, 'children'>) {
  return (
    <nav
      {...rest}
      aria-label={label}
      className={`flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden${className ? ` ${className}` : ''}`}
    >
      {header}
      <div className="flex min-h-0 flex-1 flex-col gap-3xs overflow-y-auto overflow-x-hidden py-sm">{children}</div>
      {footer != null && <div className={`shrink-0 py-sm ${ROW_RULE.above}`}>{footer}</div>}
    </nav>
  );
}

export const SubNavHeader = PaneHeader;

export function SubNavGroup({
  label, collapsible = false, defaultCollapsed = false, collapsed: controlled, onCollapsedChange,
  actions, className, children, ...rest
}: {
  /** the eyebrow; leave off for a group with no heading */
  label?: ReactNode;
  /** a chevron on the heading folds the group */
  collapsible?: boolean;
  defaultCollapsed?: boolean;
  /** controlled fold state; `onCollapsedChange` is then required to move it */
  collapsed?: boolean;
  onCollapsedChange?: (collapsed: boolean) => void;
  /** trailing controls on the heading line */
  actions?: ReactNode;
  className?: string;
  children?: ReactNode;
} & Omit<HTMLAttributes<HTMLElement>, 'children'>) {
  const [own, setOwn] = useState(defaultCollapsed);
  const collapsed = collapsible && (controlled ?? own);
  const toggle = () => { onCollapsedChange?.(!collapsed); if (controlled === undefined) setOwn(!collapsed); };
  const name = typeof label === 'string' ? label : 'group';
  return (
    <section {...rest} className={`flex flex-col gap-3xs${className ? ` ${className}` : ''}`}>
      {(label != null || actions != null) && (
        <div className="vori-subnav-head flex min-h-7 items-center gap-sm px-lg pt-sm">
          <SectionHeader variant="eyebrow" className="min-w-0 truncate">{label}</SectionHeader>
          {collapsible && (
            <IconButton
              size="compact" variant="ghost" label={`${collapsed ? 'Expand' : 'Collapse'} ${name}`}
              aria-expanded={!collapsed} onClick={toggle}
            >
              {collapsed ? <ChevronRight size={ICON.control} strokeWidth={1.5} /> : <ChevronDown size={ICON.control} strokeWidth={1.5} />}
            </IconButton>
          )}
          {actions != null && <div className="ml-auto flex shrink-0 items-center">{actions}</div>}
        </div>
      )}
      {!collapsed && children}
    </section>
  );
}

const ROW_BASE =
  'vori-subnav-row flex min-w-0 shrink-0 items-center gap-md border-l-2 border-transparent px-lg py-sm text-left transition md:items-start md:px-lg';

export interface SubNavRowProps {
  /** a route: renders a Link, selected while it matches */
  to?: string;
  /** no `to`: renders a button */
  onClick?: (e: React.MouseEvent<HTMLElement>) => void;
  icon?: ReactNode;
  label: ReactNode;
  description?: ReactNode;
  /** below md the description is dropped (a horizontal row has no room) */
  descriptionDesktopOnly?: boolean;
  /** a count, a dot: after the name, inside the link */
  trailing?: ReactNode;
  /** controls beside the link (a menu, a fold toggle), outside it */
  actions?: ReactNode;
  /** forces the selected look; a `to` row is selected by its route otherwise */
  selected?: boolean;
  /** a quieter second state: present elsewhere (a shell showing in a pane) */
  marked?: boolean;
  /** one level of indent */
  depth?: 0 | 1;
  className?: string;
}

/** Link-level props a caller may add (`data-*`, `aria-*`, drag and key handlers). */
type RowRest = Omit<HTMLAttributes<HTMLElement>, 'onClick' | 'children' | 'className'>;

export const SubNavRow = forwardRef<HTMLElement, SubNavRowProps & RowRest>(function SubNavRow({
  to, onClick, icon, label, description, descriptionDesktopOnly = false, trailing, actions,
  selected, marked, depth = 0, className, ...rest
}, ref) {
  const indent = depth === 1 ? ' pl-2xl md:pl-3xl' : '';
  const body = (
    <>
      {icon != null && <span className="flex w-4 shrink-0 justify-center md:pt-3xs">{icon}</span>}
      <span className="flex min-w-0 flex-1 flex-col gap-3xs">
        <span className="secondary-nav-label text-body">{label}</span>
        {description != null && (
          <span className={`secondary-nav-description text-body text-fg-muted${descriptionDesktopOnly ? ' hidden md:block' : ''}`}>
            {description}
          </span>
        )}
      </span>
      {trailing != null && <span className="flex shrink-0 items-center gap-sm md:pt-3xs">{trailing}</span>}
    </>
  );
  const { pathname } = useLocation();
  const on = selected ?? (to != null && (pathname === to || pathname.startsWith(`${to}/`)));
  // with `actions` the frame carries selection, so the tint runs under the controls
  const framed = actions != null;
  const state = `${on ? 'vori-selection text-fg' : 'text-fg-muted'}${marked && !on ? ' vori-subnav-marked' : ''}`;
  const linkClass = `${ROW_BASE}${indent}${framed ? ' flex-1' : ` ${state}${className ? ` ${className}` : ''}`}`;

  // the outermost element carries the state hooks, whichever it is
  const hooks = { 'data-subnav-row': '', 'data-selected': on || undefined, 'data-marked': (marked && !on) || undefined };
  const link = to != null ? (
    <Link
      {...(framed ? {} : hooks)}
      {...(rest as HTMLAttributes<HTMLAnchorElement>)}
      ref={ref as React.Ref<HTMLAnchorElement>}
      to={to}
      onClick={onClick}
      className={linkClass}
      aria-current={on ? 'page' : undefined}
    >
      {body}
    </Link>
  ) : (
    <button
      {...(framed ? {} : hooks)}
      {...(rest as HTMLAttributes<HTMLButtonElement>)}
      ref={ref as React.Ref<HTMLButtonElement>}
      type="button"
      onClick={onClick}
      aria-current={on ? 'true' : undefined}
      className={`${linkClass} w-full`}
    >
      {body}
    </button>
  );
  if (!framed) return link;
  return (
    <div className={`flex min-w-0 shrink-0 items-start ${state}${className ? ` ${className}` : ''}`} data-subnav-frame {...hooks}>
      {link}
      <div className="flex shrink-0 items-center self-center pr-sm">{actions}</div>
    </div>
  );
});

/** A row-shaped place for something that is not a link: an inline rename, an
 *  inline confirmation. Same padding and indent as a row, no interaction. */
export function SubNavSlot({ icon, selected = false, depth = 0, className, children }: {
  icon?: ReactNode; selected?: boolean; depth?: 0 | 1; className?: string; children: ReactNode;
}) {
  return (
    <div className={`${ROW_BASE.replace(' transition', '')}${depth === 1 ? ' pl-2xl md:pl-3xl' : ''} ${selected ? 'vori-selection' : ''}${className ? ` ${className}` : ''}`}>
      {icon != null && <span className="flex w-4 shrink-0 justify-center md:pt-3xs">{icon}</span>}
      {children}
    </div>
  );
}
