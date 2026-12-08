/**
 * DIVIDER (design-system phase 4): the one separator. Always painted in
 * `--line`, faint, short and centred; it never reaches the edge of the surface
 * it sits in, and there is no strong variant. Three placements, nothing else:
 *
 *  - `bar`  : vertical, half the bar tall, centred (top bar, scratchpad header,
 *             voice pill);
 *  - `rail` : horizontal, 60% of the rail's width, centred (between side-nav
 *             items);
 *  - `row`  : horizontal, inset on both sides (the `md` space step) under a pane header or between rows.
 *
 * `className` is for layout only (flex size, visibility); a caller never passes
 * a colour. `DividerGroup` is the bar placement for a cluster whose members may
 * render nothing: it draws the line between the DOM children that exist, so an
 * item that renders null leaves no stray line.
 *
 * `ROW_RULE` is the `row` placement drawn as a pseudo-element instead of an
 * element, for the places an extra child would move the layout: between the
 * rows of a list, above a footer, below a header, before a docked pane. Same
 * line, same inset, never touching an edge. A one-sided `border-*` in `--line`
 * is a separator written by hand, and `scripts/lint-dividers.mjs` fails it;
 * the only one-sided border allowed is the `--edge` of a surface docked to a
 * screen edge, or a coloured state or selection edge.
 */

import type { ReactNode } from 'react';

export type DividerPlacement = 'bar' | 'rail' | 'row';

const SHAPE: Record<DividerPlacement, string> = {
  bar: 'w-px h-[calc(var(--pane-header-h)/2)] shrink-0 self-center bg-line',
  rail: 'h-px w-3/5 shrink-0 self-center bg-line',
  row: 'h-px shrink-0 bg-line mx-md',
};

/** The `row` line as a class: `between` goes on a list (a line above every
 *  child but the first), the others on the element itself. Each one sets
 *  `relative` on the element that draws the line. */
export const ROW_RULE = {
  between: "[&>*+*]:relative [&>*+*]:before:pointer-events-none [&>*+*]:before:absolute [&>*+*]:before:left-[var(--space-md)] [&>*+*]:before:right-[var(--space-md)] [&>*+*]:before:top-0 [&>*+*]:before:h-px [&>*+*]:before:bg-line [&>*+*]:before:content-['']",
  above: "relative before:pointer-events-none before:absolute before:left-[var(--space-md)] before:right-[var(--space-md)] before:top-0 before:h-px before:bg-line before:content-['']",
  below: "relative after:pointer-events-none after:absolute after:left-[var(--space-md)] after:right-[var(--space-md)] after:bottom-0 after:h-px after:bg-line after:content-['']",
  start: "relative before:pointer-events-none before:absolute before:top-[var(--space-md)] before:bottom-[var(--space-md)] before:left-0 before:w-px before:bg-line before:content-['']",
} as const;

export type RowRuleSide = keyof typeof ROW_RULE;

export function Divider({ placement, className }: { placement: DividerPlacement; className?: string }) {
  return (
    <span
      aria-hidden="true"
      data-divider={placement}
      className={`block ${SHAPE[placement]}${className ? ` ${className}` : ''}`}
    />
  );
}

/** A flex cluster with a `bar` line between each pair of rendered children
 *  (desktop only; the phone bar has no cluster). Tailwind draws the line from
 *  the second child's leading edge, half a gap to the left. */
export function DividerGroup({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <span
      data-divider-group=""
      className={`items-center ${className ?? 'flex'} md:[&>*+*]:relative md:[&>*+*]:after:pointer-events-none md:[&>*+*]:after:absolute md:[&>*+*]:after:left-[calc(var(--space-md)/-2)] md:[&>*+*]:after:top-1/2 md:[&>*+*]:after:h-[calc(var(--pane-header-h)/2)] md:[&>*+*]:after:w-px md:[&>*+*]:after:-translate-x-1/2 md:[&>*+*]:after:-translate-y-1/2 md:[&>*+*]:after:bg-line md:[&>*+*]:after:content-['']`}
    >
      {children}
    </span>
  );
}
