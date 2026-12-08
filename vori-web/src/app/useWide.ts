import { useSyncExternalStore } from 'react';

/** Tailwind's `lg` breakpoint: where Backlog has room for a third pane. Kept
 *  out of `useBreakpoint.ts` on purpose — the many tests that stub that module
 *  for `useIsDesktop` should not have to know about a second hook. */
const wideQuery = matchMedia('(min-width: 1024px)');

export function useIsWide(): boolean {
  return useSyncExternalStore(
    (cb) => {
      wideQuery.addEventListener('change', cb);
      return () => wideQuery.removeEventListener('change', cb);
    },
    () => wideQuery.matches,
  );
}
