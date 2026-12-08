/**
 * SHEET (design-system phase 5): the one surface primitive. It owns the
 * background, edge, radius and elevation, so a caller passes layout only.
 *
 *  - `sheet`   : --bg-sheet, --edge, --radius-sheet, --elev-sheet. Sits on the
 *                base, never inside another sheet.
 *  - `raised`  : --bg-raised, --edge, --radius-raised, --elev-raised. Sits on
 *                a sheet; does not nest in another raised item.
 *  - `overlay` : --bg-overlay, --line, --radius-raised, --elev-overlay. The
 *                solid recipe. Frosted glass is added by glass.css (keyed on
 *                `data-sheet="overlay"`, switched by app/glass.ts), never here
 *                and never by a caller. `corner="sheet"` is a dialog's larger
 *                radius; `flush="right"` an edge panel with only its left
 *                edge drawn; `dock="bottom"|"top"` a phone sheet on a screen edge; `phone="full"` fills the phone screen.
 *                Not for tooltips, toasts or the voice pill, which stay solid.
 *  - `well`    : --bg-sunken, --edge, --radius-control. Recessed.
 *
 * A caller's `className` cannot set a surface: any background, border, ring,
 * outline, shadow or radius utility in it (with or without a variant prefix)
 * is dropped, so the level is the only thing that decides how it looks.
 */

import { forwardRef, useEffect, type ElementType, type HTMLAttributes } from 'react';
import { overlayOpened } from '../app/glass';

export type SheetLevel = 'sheet' | 'raised' | 'overlay' | 'well';

const LEVEL: Record<SheetLevel, string> = {
  sheet: 'bg-sheet border border-edge rounded-sheet shadow-elev-sheet',
  raised: 'bg-raised border border-edge rounded-raised shadow-elev-raised',
  overlay: 'bg-overlay border border-line rounded-raised shadow-elev-overlay',
  well: 'bg-sunken border border-edge rounded-sm',
};

const SURFACE_UTILITY = /^(?:[\w-]+:)*!?-?(?:bg|border|ring|outline|shadow|rounded|divide)(?:-|$)/;

/** a className with every surface utility removed; layout classes pass through */
export function layoutOnly(className: string | undefined): string {
  if (!className) return '';
  return className.split(/\s+/).filter((c) => c && !SURFACE_UTILITY.test(c)).join(' ');
}

/** the overlay level's three shape variants, all solid-recipe radii and edges */
const OVERLAY_CORNER = 'bg-overlay border border-line rounded-sheet shadow-elev-overlay';
const OVERLAY_FLUSH_RIGHT = 'bg-overlay border-l border-line shadow-elev-overlay';
/** a phone sheet docked to the bottom (or top) of the screen: the two corners away
 *  from the edge are rounded, the edge it sits on is not drawn */
const OVERLAY_DOCK = {
  bottom: 'bg-overlay border-x border-t border-line rounded-t-sheet shadow-elev-overlay',
  top: 'bg-overlay border-x border-b border-line rounded-b-sheet shadow-elev-overlay',
} as const;
const PHONE_FULL = ' max-md:rounded-none max-md:border-0';

export interface SheetProps extends HTMLAttributes<HTMLElement> {
  level: SheetLevel;
  /** overlay only: the dialog radius (12) instead of the raised one (8) */
  corner?: 'sheet';
  /** overlay only: a panel flush to the right window edge, no radius */
  flush?: 'right';
  /** overlay only: a phone sheet docked to the bottom or top edge, round on the free side */
  dock?: 'bottom' | 'top';
  /** overlay only: below `md` it fills the screen, square and borderless */
  phone?: 'full';
  /** the element to render: `div` unless the surface is a landmark (`nav`) */
  as?: ElementType;
}

export const Sheet = forwardRef<HTMLElement, SheetProps>(function Sheet(
  { level, as, className, corner, flush, phone, dock, ...rest }, ref,
) {
  const Tag = (as ?? 'div') as ElementType;
  const extra = layoutOnly(className);
  // a frosted overlay tells app/glass.ts one is open, so the setting never flips under it
  useEffect(() => (level === 'overlay' ? overlayOpened() : undefined), [level]);
  const paint = level !== 'overlay' ? LEVEL[level]
    : `${dock ? OVERLAY_DOCK[dock] : flush === 'right' ? OVERLAY_FLUSH_RIGHT : corner === 'sheet' ? OVERLAY_CORNER : LEVEL.overlay}${phone === 'full' ? PHONE_FULL : ''}`;
  return <Tag ref={ref} data-sheet={level} className={`${paint}${extra ? ` ${extra}` : ''}`} {...rest} />;
});
