import { useSyncExternalStore } from 'react';

/** Tailwind's `md` breakpoint — the one line the phone/desktop layouts
 *  split on everywhere (nav rail, shell's pane picker, settings' index). */
const desktopQuery = matchMedia('(min-width: 768px)');

export function useIsDesktop(): boolean {
  return useSyncExternalStore(
    (cb) => {
      desktopQuery.addEventListener('change', cb);
      return () => desktopQuery.removeEventListener('change', cb);
    },
    () => desktopQuery.matches,
  );
}
