import { forwardRef, type CSSProperties, type HTMLAttributes } from 'react';

/**
 * The one small label chip, and the plain count that sits beside a title.
 *
 * `Tag` tones:
 *  - `neutral`: a soft `--hover` fill, faint text. A property of the row (a
 *    trigger kind, a scope, a tool name).
 *  - `accent`: a soft accent fill, accent text. Something waiting on you (a
 *    version ready to install).
 *  - `status`: a soft fill of a theme colour, named by token
 *    (`color="thinking"` reads `var(--thinking)`), for a state that has its
 *    own colour.
 *
 * No tone draws an outline (design-system phase 12). The border stays in the
 * box, transparent, so a chip is the size it always was.
 *
 * The type rule says `text-label` is uppercase only, and this is where that
 * is decided: every tone sets `uppercase`. A tag that holds the user's own
 * text (a vocabulary word, a file name) must not be shouted at them, so
 * `verbatim` renders it at body size, case untouched.
 *
 * `NavBadge` is a different component with its own two kinds and is not part
 * of this.
 */

export type TagTone = 'neutral' | 'accent' | 'status';

const BASE = 'inline-flex items-center rounded-sm border border-transparent font-mono';

const TONES: Record<TagTone, string> = {
  neutral: 'bg-hover-soft px-xs py-3xs text-fg-faint',
  accent: 'bg-[color-mix(in_srgb,var(--accent)_14%,transparent)] px-2xs py-px font-medium leading-none text-accent',
  status: 'bg-[color-mix(in_srgb,var(--tag-tint,currentColor)_14%,transparent)] px-xs py-3xs font-medium',
};

/** Forwards its ref: `Tooltip` wraps a tag with Radix `asChild`, which needs one. */
export const Tag = forwardRef<HTMLSpanElement, {
  tone?: TagTone;
  /** Theme colour token name, without `--`. Only read when `tone="status"`. */
  color?: string;
  /** The tag holds the user's own text: body size, no uppercase. */
  verbatim?: boolean;
} & HTMLAttributes<HTMLSpanElement>>(function Tag({
  tone = 'neutral',
  color,
  verbatim = false,
  className,
  style,
  ...rest
}, ref) {
  const statusStyle =
    tone === 'status' && color
      ? ({
          color: `var(--${color})`,
          '--tag-tint': `var(--${color})`,
        } as CSSProperties)
      : undefined;
  return (
    <span
      {...rest}
      ref={ref}
      className={`${BASE} ${TONES[tone]} ${verbatim ? 'text-body' : 'text-label uppercase'}${className ? ` ${className}` : ''}`}
      style={{ ...statusStyle, ...style }}
    />
  );
});

/** A plain count beside a title. Digits only, so casing never applies. */
export const Count = forwardRef<HTMLSpanElement, HTMLAttributes<HTMLSpanElement>>(function Count({ className, ...rest }, ref) {
  return (
    <span
      {...rest}
      ref={ref}
      className={`font-mono text-label text-fg-faint${className ? ` ${className}` : ''}`}
    />
  );
});
