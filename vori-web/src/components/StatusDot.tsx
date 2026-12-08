import { forwardRef, type CSSProperties, type HTMLAttributes } from 'react';

/**
 * The one status dot. Two sizes, one shape.
 *
 *  - `sm`: 6px. Beside a name or on an icon corner.
 *  - `md`: 8px. A standalone marker that has to read at a glance.
 *
 * `color` is a theme token name without the `--` (`color="ok"` reads
 * `var(--ok)`). Leave it off to take the colour from the surrounding text
 * (`bg-current`) or from a class that animates it (`vori-glyph-running`).
 * `hollow` draws a ring in that colour instead of a fill: the border is
 * inside the box, so a hollow dot is the same size as a filled one.
 * `label` makes it a named image; without one it is decoration, hidden from
 * assistive tech.
 */

export type DotSize = 'sm' | 'md';

const SIZE: Record<DotSize, string> = {
  sm: 'h-1.5 w-1.5',
  md: 'h-2 w-2',
};

export const StatusDot = forwardRef<HTMLSpanElement, {
  size?: DotSize;
  color?: string;
  hollow?: boolean;
  label?: string;
} & HTMLAttributes<HTMLSpanElement>>(function StatusDot({
  size = 'sm',
  color,
  hollow = false,
  label,
  className,
  style,
  ...rest
}, ref) {
  const c = color ? `var(--${color})` : undefined;
  const paint: CSSProperties = hollow
    ? { border: '1px solid', borderColor: c ?? 'currentColor' }
    : c ? { background: c } : {};
  const a11y = label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true as const };
  return (
    <span
      {...a11y}
      {...rest}
      ref={ref}
      className={`inline-block shrink-0 rounded-pill ${SIZE[size]}${!color && !hollow ? ' bg-current' : ''}${className ? ` ${className}` : ''}`}
      style={{ ...paint, ...style }}
    />
  );
});
