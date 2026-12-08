/**
 * Reduced motion: the device decides, the person may override.
 *
 * `motion` in the view store is 'system' (follow the OS's
 * prefers-reduced-motion, the default) or 'reduce' (always reduce). The
 * store writes `data-motion` on the root; index.css reads it to stop
 * movement for the 'reduce' override, and the OS media queries keep doing the
 * same job for 'system'. JS that picks a motion path asks here, never at
 * matchMedia directly, so both sources agree.
 */

import { useView } from '../store/view';

export const OS_REDUCED_QUERY = '(prefers-reduced-motion: reduce)';

export function osReducedMotion(): boolean {
  return typeof matchMedia === 'function' && matchMedia(OS_REDUCED_QUERY).matches;
}

export function prefersReducedMotion(): boolean {
  return useView.getState().motion === 'reduce' || osReducedMotion();
}
