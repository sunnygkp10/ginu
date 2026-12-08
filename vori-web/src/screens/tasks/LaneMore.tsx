/**
 * The foot of a paged board lane (design §1.6): scrolling it into view loads
 * the next page, behind a loader, and a button does the same for anyone who
 * would rather press it. A failed fetch says so and offers Retry — a lane
 * that stops short with no way to go on is a bug.
 */

import { useEffect, useRef } from 'react';
import { Spinner } from '../../components/Loaders';
import type { LaneState } from './useBoardPages';

export function LaneMore({ state, label }: { state: LaneState; label: string }) {
  const sentinel = useRef<HTMLDivElement>(null);
  const { hasMore, loadingMore, error, loadMore } = state;

  // reaching the foot is the request; `loadMore` ignores one already in flight
  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasMore || error || typeof IntersectionObserver === 'undefined') return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) loadMore();
    }, { rootMargin: '200px' });
    io.observe(el);
    return () => io.disconnect();
  }, [hasMore, error, loadMore, state.rows.length]);

  if (state.loading) return <Spinner label={`Loading ${label}`} />;
  if (error) {
    return (
      <div role="alert" className="flex items-center gap-sm font-mono text-body text-fg-muted">
        Couldn’t load {label}.
        <button type="button" onClick={state.retry} className="text-fg underline">Retry</button>
      </div>
    );
  }
  if (loadingMore) return <Spinner label={`Loading more ${label}`} />;
  if (!hasMore) return null;
  return (
    <div ref={sentinel}>
      <button type="button" onClick={loadMore}
              className="text-left font-mono text-body" style={{ color: 'var(--listening)' }}>
        load more
      </button>
    </div>
  );
}
