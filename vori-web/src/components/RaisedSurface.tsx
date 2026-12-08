/**
 * The two surface recipes for things that are not a `Sheet` element (a
 * Radix or hand-positioned box cannot take a wrapper). They are the same
 * recipes `Sheet` paints, one constant each so the look lives in one place.
 *
 * RAISED_SURFACE  : a card on a sheet (bg-raised, --edge, --radius-raised,
 *                   --elev-raised). The overview's node cards, the
 *                   Extensions tiles and the workflow step inspector.
 * OVERLAY_SURFACE : floats above everything (bg-overlay, --line,
 *                   --radius-raised, --elev-overlay). Tooltip, popover,
 *                   command menu, search dialog. Solid; glass is phase 10.
 */
export const RAISED_SURFACE = 'rounded-raised border border-edge bg-raised shadow-elev-raised';
export const OVERLAY_SURFACE = 'rounded-raised border border-line bg-overlay shadow-elev-overlay';

/**
 * The tooltip's notch, standalone. Radix's `TooltipPrimitive.Arrow` only
 * works inside a Radix-positioned `Content` (it reads the popper's own
 * transform-origin); a surface placed by hand — fixed geometry, not
 * hover-tracked, not portaled — draws its own: a small square rotated 45°,
 * filled with `bg-raised`. No border of its own — Radix's Arrow has none
 * either. It reads as a notch because it overlaps the surface's own
 * bordered edge, not because it's outlined.
 */
export function RaisedNotch({ side, offset, hidden }: {
  /** which edge of the box the notch sits on — the edge nearest whatever
   *  the surface is attached to. left/right notches point sideways
   *  (desktop); top/bottom point up/down (phone, card above/below its
   *  node instead of beside it). */
  side: 'left' | 'right' | 'top' | 'bottom';
  /** the notch's centre along the edge, px from the box's own top
   *  (left/right sides) or from the box's own left (top/bottom sides) */
  offset: number;
  /** fades the notch out rather than unmounting it (Orbital's expanded
   *  card, taller than the notch's fixed target y, has nowhere for it to
   *  keep pointing) — an opacity transition on the file's own enter/exit
   *  pair, so it settles rather than pops alongside the resize */
  hidden?: boolean;
}) {
  const size = 8;
  const along = side === 'left' || side === 'right'
    ? { top: offset - size / 2 }
    : { left: offset - size / 2 };
  return (
    <span
      aria-hidden
      className="absolute bg-raised"
      style={{
        width: size, height: size, ...along,
        [side]: -size / 2,
        transform: 'rotate(45deg)',
        opacity: hidden ? 0 : 1,
        transition: hidden
          ? 'opacity var(--dur-exit) var(--ease-move)'
          : 'opacity var(--dur-enter) var(--ease-enter)',
      }}
    />
  );
}
