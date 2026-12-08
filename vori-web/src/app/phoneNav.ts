/**
 * Phone back (mobile nav v2 C4), in one place: the top bar's arrow, the
 * left-edge swipe and Android's system back all call this, so they cannot
 * disagree. Where "back" goes is the chrome table's `parentTo`, except for
 * the two special cases the contract names:
 *
 * - a tab root other than Home goes Home (replacing, like a tab tap);
 * - the Attention page goes to wherever the bell was tapped from — the
 *   previous entry — when this app made one (`history.state.idx > 0`),
 *   else Home. It is a page reached from anywhere, so it has no fixed parent.
 *
 * Returns whether it did anything, which is what the Android shell asks:
 * on Home it returns false and the OS backgrounds the app as before.
 */

import type { NavigateFunction } from 'react-router-dom';
import { isTabRoot, phoneChromeFor } from './phoneChrome';

export function goBack(navigate: NavigateFunction, pathname: string): boolean {
  if (pathname === '/') return false;
  if (isTabRoot(pathname)) {
    navigate('/', { replace: true });
    return true;
  }
  if (pathname === '/attention') {
    const idx = (window.history.state as { idx?: number } | null)?.idx;
    if (typeof idx === 'number' && idx > 0) navigate(-1);
    else navigate('/', { replace: true });
    return true;
  }
  const { parentTo } = phoneChromeFor(pathname);
  if (!parentTo) return false;
  navigate(parentTo);
  return true;
}
