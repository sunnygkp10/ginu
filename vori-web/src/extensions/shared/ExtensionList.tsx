import { SectionHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * The list scaffold every Extensions area screen sits inside (extshell
 * brief): a header slot (title + actions), the rows themselves — the
 * caller composes them from `ExtensionRow`, so grouping (task 13's
 * "Yours" / "vori's team") is free without this component knowing about
 * groups — and an empty-state slot shown instead of the rows when
 * `isEmpty`.
 */
import type { ReactNode } from 'react';

export function ExtensionList({ title, actions, isEmpty, emptyState, children }: {
  /** omit it when the page's own header already names the list */
  title?: string;
  /** header action slot — "+ new", "install", "audit", etc. A page that has a
   *  PageHeader puts its primary action there instead. */
  actions?: ReactNode;
  isEmpty: boolean;
  emptyState: ReactNode;
  /** the rows, already composed by the caller from `ExtensionRow` */
  children?: ReactNode;
}) {
  return (
    <section className="flex w-full max-w-3xl flex-col gap-md">
      {(title || actions) && (
        <div className="flex items-center gap-md">
          {title && <SectionHeader>{title}</SectionHeader>}
          <span className="flex-1" />
          <Presence>{actions && <div className="flex shrink-0 items-center gap-sm">{actions}</div>}</Presence>
        </div>
      )}
      {isEmpty ? emptyState : <div className="vori-list-enter flex flex-col">{children}</div>}
    </section>
  );
}
