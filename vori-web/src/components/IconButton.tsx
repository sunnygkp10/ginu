/**
 * ICON BUTTON: a Button with one icon and no text. Same four variants and the
 * same three sizes; square at the control height (min-width and min-height
 * both come from the control-height tokens, so it grows to the 44px touch
 * target below md along with every other control). `label` is required: it is
 * the accessible name and the tooltip, because an icon alone names nothing.
 *
 * `variant="ghost"` is the look every quiet icon button takes (design system
 * §4.3, the scratchpad header is the model): a plain icon, no outline, a soft
 * `--hover` fill on hover, focus and while pressed (`aria-pressed`). The
 * compact ghost sits a `--space-2xs` shorter than the control height on
 * desktop, so it has air above and below inside a 36px pane header. `GHOST`
 * is exported for the few raw controls (the close ×, the copy button) that
 * cannot be an IconButton but must look like one.
 */

import { forwardRef, type ReactNode } from 'react';
import { MIN_H, VARIANTS, type ControlSize } from './Button';
import { PendingButton, type PendingButtonProps } from './PendingButton';

const SQUARE: Record<ControlSize, string> = {
  compact: 'min-w-[var(--control-h-compact)]',
  default: 'min-w-[var(--control-h)]',
  touch: 'min-w-[var(--control-h-touch)]',
};

/** The ghost look as classes. Colour and fill only; the box comes from the caller. */
export const GHOST =
  'border-0 bg-transparent text-fg-muted hover:bg-hover-soft hover:text-fg focus-visible:bg-hover-soft focus-visible:text-fg focus-visible:outline-offset-0 data-[ok]:text-ok aria-pressed:bg-hover-soft aria-pressed:text-accent-text';

/** The compact ghost box: the compact control height on a phone, 2xs shorter above it. */
export const GHOST_COMPACT =
  'min-h-[var(--control-h-compact)] min-w-[var(--control-h-compact)] md:min-h-[calc(var(--control-h-compact)-var(--space-2xs))] md:min-w-[calc(var(--control-h-compact)-var(--space-2xs))]';

export const IconButton = forwardRef<HTMLButtonElement, {
  /** accessible name and tooltip */
  label: string;
  size?: ControlSize;
  variant?: keyof typeof VARIANTS;
  /** native title tooltip; turn off where a <Tooltip> already wraps the button */
  tooltip?: boolean;
  /** the one icon */
  children: ReactNode;
} & Omit<PendingButtonProps, 'children' | 'aria-label' | 'title'>>(function IconButton(
  { label, size = 'default', variant = 'secondary', tooltip = true, children, style, className, ...rest }, ref,
) {
  const ghost = variant === 'ghost';
  const box = ghost && size === 'compact' ? GHOST_COMPACT : `${MIN_H[size]} ${SQUARE[size]}`;
  return (
    <PendingButton
      {...rest}
      ref={ref}
      aria-label={label}
      title={tooltip ? label : undefined}
      className={`vori-tap-min ${box} inline-flex items-center justify-center rounded-sm p-0 text-body font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${ghost ? GHOST : ''} ${className ?? ''}`}
      style={ghost ? style : { ...VARIANTS[variant], ...style }}
    >
      {children}
    </PendingButton>
  );
});
