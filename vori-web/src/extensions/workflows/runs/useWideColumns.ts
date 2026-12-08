import { useSyncExternalStore } from 'react';

/** Tailwind's `lg` (1024px): where parallel branches become columns. Guarded
 *  so a renderer with no `matchMedia` falls back to stacked groups. */
const QUERY = '(min-width: 1024px)';

function query(): MediaQueryList | null {
  return typeof matchMedia === 'function' ? matchMedia(QUERY) : null;
}

export function useWideColumns(): boolean {
  return useSyncExternalStore(
    (cb) => {
      const q = query();
      q?.addEventListener('change', cb);
      return () => q?.removeEventListener('change', cb);
    },
    () => query()?.matches ?? false,
  );
}
