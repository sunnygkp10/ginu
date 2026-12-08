import { useCatchingUp } from '../store/catchup';

/**
 * Two loaders for "fetching more": a ring for a surface with nothing to
 * show yet, a thin bar for one that is showing what it held and catching
 * up. Pending work always shows one of them — never a silently stale view
 * and never a dead end (design §1.6).
 */

export function Spinner({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label}
         className="flex items-center justify-center gap-sm py-lg text-label text-fg-faint">
      <span className="vori-spinner" aria-hidden="true" />
      {label}
    </div>
  );
}

/** A text loader: the house ring and a sentence-case label ending in "…".
 *  Not for a pressed button (that is PendingButton's spinner). */
export function LoadingLine({ children = 'Loading…', className = '' }: { children?: string; className?: string }) {
  return (
    <div role="status" className={`flex items-center gap-sm text-body text-fg-muted ${className}`.trim()}>
      <span className="vori-spinner" aria-hidden="true" />
      {children}
    </div>
  );
}

/** a thin indeterminate bar along the top edge of a held-but-stale surface */
export function UpdatingBar({ label = 'Updating' }: { label?: string }) {
  return <div role="status" aria-label={label} data-testid="updating-bar" className="vori-updating-bar shrink-0" />;
}

/** The thin bar over a surface whose slices are held but catching up after
 *  its screen was re-entered on a scoped link (design §3.1). Renders nothing
 *  at any other time — never for a slice that was never held, which has the
 *  skeleton, and never against a server that is not scoped. */
export function CatchingUp({ slices, label = 'Updating' }: { slices: string[]; label?: string }) {
  const catching = useCatchingUp(...slices);
  return catching ? <UpdatingBar label={label} /> : null;
}
