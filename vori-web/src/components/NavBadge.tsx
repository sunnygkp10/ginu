import type { CSSProperties, MouseEventHandler } from 'react';

/**
 * The one count badge for every nav item, rail and phone tab bar alike: one
 * shape, one size, one corner of the icon. Only the colour says what it means.
 *
 *  - `attention`: filled accent. Needs you (Tasks, the Live tab).
 *  - `count`: faint, outlined. A plain running count (Agents, Shell).
 *
 * Brightness encodes importance, so nothing else varies. Both kinds carry the
 * same 1px border (transparent on the filled one) so their boxes are equal.
 * `knockout` is the surface the item sits on, painted under the faint count so
 * the icon doesn't show through it.
 */
export function NavBadge({
  kind,
  children,
  knockout = 'var(--bg-raised)',
  onClick,
  ...aria
}: {
  kind: 'attention' | 'count';
  children: React.ReactNode;
  knockout?: string;
  onClick?: MouseEventHandler<HTMLSpanElement>;
  role?: string;
  'aria-label'?: string;
}) {
  const style: CSSProperties =
    kind === 'attention'
      ? { background: 'var(--accent-fill)', color: 'var(--on-accent)' }
      : { background: knockout };
  return (
    <span
      {...aria}
      onClick={onClick}
      style={style}
      className={`absolute -right-2 -top-1.5 min-w-4 rounded-sm border px-2xs text-center font-mono text-label font-semibold leading-tight ${
        kind === 'attention' ? 'border-transparent' : 'border-line text-fg-faint'
      }`}
    >
      {children}
    </span>
  );
}
