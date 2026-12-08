import type { CSSProperties } from 'react';

/** One pulsing placeholder block. Give it a `label` and it announces itself
 *  as a status; leave it off when it sits inside a labelled group. Use
 *  `tone="on-raised"` when the block sits on a raised surface. */
export function Skeleton({ label, tone = 'default', inline = false, className = '', style }: {
  label?: string;
  tone?: 'default' | 'on-raised';
  /** sits in a line of text instead of on its own line */
  inline?: boolean;
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <span role={label ? 'status' : undefined} aria-label={label}
         className={`vori-skeleton ${inline ? 'inline-block align-middle' : 'block'} rounded-sm ${tone === 'on-raised' ? 'bg-hover-raised' : 'bg-raised'} ${className}`.trim()}
         style={style} />
  );
}

/**
 * A surface's own loader (remote-state-transport design §8.3, build L5):
 * shown while a slice is wired — the server serves it — but not yet
 * `useReceived` (`version === -1`, most often the window between a
 * reconnect's `resetVersions()` and the fresh hello landing). Bars, not a
 * spinner over blank, never the surface's own empty-state copy — the
 * distinction the design draws by name, because "no agents" and "don't know
 * yet" read as the same screen otherwise.
 *
 * The row count is the only per-surface knob: enough of them, sized like
 * the content that is coming, to read as that surface's own shape rather
 * than a generic placeholder borrowed from somewhere else. `WorkScreen`'s
 * `DetailSkeleton` predates this and keeps its own copy — same shape, not
 * migrated, to keep this change to the surfaces that had no guard at all.
 *
 * Built from `Skeleton`, the one placeholder block.
 */
export function SurfaceSkeleton({ label, rows = 4 }: { label: string; rows?: number }) {
  return (
    <div role="status" aria-label={`Loading ${label}`} className="flex flex-1 flex-col gap-md p-2xs">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-9 shrink-0" style={{ width: `${92 - (i % 3) * 14}%` }} />
      ))}
    </div>
  );
}
