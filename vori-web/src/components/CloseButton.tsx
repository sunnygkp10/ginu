/**
 * The one close control (mobile-view: every surface's × was hand-drawn and
 * none of them could be hit on a phone). Below `md` this is a real 44×44
 * touch target — `bg-hover-raised` + a border give it contrast against
 * whatever raised surface it sits on, since an invisible hit-box (the
 * `vori-tap-min` pattern) still leaves nothing for the eye to find. At `md`
 * and up it's whatever bespoke look the caller's row already used (a bare
 * faint icon by default, or `desktopClassName` for a caller whose row boxes
 * its sibling controls, e.g. Mermaid's zoom/reset) — desktop does not
 * visibly change.
 *
 * Positioning (top-right of the surface it closes) stays the caller's job:
 * `className` is for layout only (`ml-auto`) and applies at every width;
 * it never carries the button's own box/border, which would collide with
 * the phone target's built-in look.
 */

import { X } from 'lucide-react';
import { ICON } from './icons';
import { useIsDesktop } from '../app/useBreakpoint';

const DEFAULT_DESKTOP = 'text-fg-faint transition hover:text-fg disabled:cursor-not-allowed disabled:opacity-50';

/** The 44×44 phone tap target this button pioneered (mobile-view: every
 *  surface's × was hand-drawn and none of them could be hit on a phone) —
 *  exported so any OTHER icon-only control that needs the identical
 *  mobile touch size (e.g. the scratchpad's copy button) reuses this one
 *  standard rather than inventing a second box/border/size combination. */
export const MOBILE_TAP_TARGET = 'flex h-11 w-11 shrink-0 items-center justify-center rounded-pill border border-line bg-hover-raised text-fg-muted transition hover:text-fg disabled:cursor-not-allowed disabled:opacity-50';

/** The close control reads as the primary exit, so on a phone its glyph takes
 *  full foreground rather than the muted tone the other icon targets use. */
const MOBILE_CLOSE_TARGET = MOBILE_TAP_TARGET.replace('text-fg-muted', 'text-fg');

export function CloseButton({
  onClose, ariaLabel = 'close', size = ICON.inline, disabled, className = '', desktopClassName = DEFAULT_DESKTOP,
}: {
  onClose: () => void;
  ariaLabel?: string;
  /** glyph size at `md` and up; the phone target uses a slightly larger
   *  glyph of its own regardless, so it stays legible in the bigger box */
  size?: number;
  disabled?: boolean;
  /** always applied, at every width — layout in the caller's row (`ml-auto`),
   *  never the button's own box/border */
  className?: string;
  /** desktop-only visual, replacing the plain faint-icon default */
  desktopClassName?: string;
}) {
  const isDesktop = useIsDesktop();
  return (
    <button
      type="button"
      aria-label={ariaLabel}
      onClick={onClose}
      disabled={disabled}
      className={`${isDesktop ? desktopClassName : MOBILE_CLOSE_TARGET} ${className}`}
    >
      <X size={isDesktop ? size : Math.max(size, ICON.nav)} strokeWidth={1.5} />
    </button>
  );
}
