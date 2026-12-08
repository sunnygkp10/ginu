import type { ElementType, HTMLAttributes, ReactNode } from 'react';
import { Sheet } from './Sheet';

/**
 * The one raised box: a `Sheet level="raised"` with `p-xl`.
 *
 * Twenty pixels because that is what the majority of the boxes already used
 * (voice, engine platform, connections add, profile, memory: 20; a minority
 * sat at 16 and 24). The outline is `--edge`, painted by Sheet.
 *
 * `className` is for the layout of the contents (grid, flex, gap), never the
 * surface. Cards do not nest: an inner grouping inside a card is a plain
 * region, not another card.
 *
 * `size="compact"` is 12px (`p-md`): the board's task cards.
 *
 * `header` renders a `text-subhead font-semibold` title (with optional
 * `actions` at the right) above the body; `footer` sits below it.
 */
export function Card({
  as: Tag = 'div', dense, size, header, actions, footer, className = '', children, ...rest
}: {
  as?: ElementType;
  /** tighter padding (`p-lg`) for cards that sit several to a row */
  dense?: boolean;
  /** `compact`: 12px padding, same radius, border and surface — a card in a
   *  quarter-width lane, where 20px leaves a title too little room */
  size?: 'compact';
  header?: ReactNode;
  actions?: ReactNode;
  footer?: ReactNode;
  className?: string;
  children?: ReactNode;
  /** only meaningful with as="form". */
  noValidate?: boolean;
  /** only meaningful with as={Link}: the whole card is one link. */
  to?: string;
} & Omit<HTMLAttributes<HTMLElement>, 'className' | 'children'>) {
  const framed = header !== undefined || footer !== undefined;
  const surface = 'min-w-0';
  const pad = size === 'compact' ? 'p-md' : dense ? 'p-lg' : 'p-xl';
  return (
    <Sheet level="raised" as={Tag} {...rest} className={framed ? `${surface} ${pad} flex flex-col gap-lg` : `${surface} ${pad} ${className}`.trim()}>
      {header !== undefined && (
        <div className="flex items-center justify-between gap-md">
          <h2 className="text-subhead font-semibold text-fg">{header}</h2>
          {actions}
        </div>
      )}
      {framed ? <div className={className || undefined}>{children}</div> : children}
      {footer !== undefined && <div className="flex items-center justify-end gap-md">{footer}</div>}
    </Sheet>
  );
}
