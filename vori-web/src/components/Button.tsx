/**
 * BUTTON, per the export's component inventory: primary (solid fg fill) /
 * secondary (muted text, muted-text-coloured border) / danger (error text,
 * error-tinted border) / ghost (faint text, borderless). 500 Lexend,
 * radius 4, one label per intent, page-wide. Press feedback (scale 0.97,
 * dur-micro, enter curve) comes from the token-based global pressable rule
 * in index.css.
 */

import { PendingButton, type PendingButtonProps } from './PendingButton';

export const VARIANTS = {
  primary: {
    // The VS Code host sets --btn-* to the editor's own button colours.
    color: 'var(--btn-fg, var(--bg))',
    background: 'var(--btn-bg, var(--fg))',
    border: '1px solid transparent',
  },
  secondary: {
    color: 'var(--fg-muted)',
    background: 'transparent',
    // the old `--border-strong` read under 2:1 against `--bg` in void/ink/paper
    // (measured against the WCAG 1.4.11 non-text 3:1 floor) — on a
    // borderless, unfilled button that's the only shape cue there is, so a
    // secondary button (every onboarding Skip/Decline/Import-nothing) can
    // read as no button at all. `--fg-muted` is the same ink the label
    // already uses, and it clears 3:1 against `--bg` in all seven themes.
    border: '1px solid var(--fg-muted)',
  },
  danger: {
    color: 'var(--error)',
    background: 'transparent',
    border: '1px solid color-mix(in srgb, var(--error) 30%, var(--bg))',
  },
  ghost: {
    color: 'var(--fg-muted)',
    background: 'transparent',
    border: '1px solid transparent',
  },
} as const;

/** Height comes from the control-height tokens in index.css, as a min-height
 *  (so a type zoom can still grow a control); the phone breakpoint is the
 *  tokens' business, not this component's. */
export const MIN_H = {
  compact: 'min-h-[var(--control-h-compact)]',
  default: 'min-h-[var(--control-h)]',
  touch: 'min-h-[var(--control-h-touch)]',
} as const;

export type ControlSize = keyof typeof MIN_H;

const SIZES = {
  compact: `${MIN_H.compact} px-md`,
  default: `${MIN_H.default} px-lg`,
  touch: `${MIN_H.touch} px-lg`,
} as const;

export function Button({ variant = 'secondary', size = 'default', style, className, ...rest }: {
  variant?: keyof typeof VARIANTS;
  size?: ControlSize;
} & PendingButtonProps) {
  return (
    <PendingButton
      {...rest}
      className={`vori-tap-min min-w-11 md:min-w-0 rounded-sm text-body font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${SIZES[size]} ${className ?? ''}`}
      style={{ ...VARIANTS[variant], ...style }}
    />
  );
}
