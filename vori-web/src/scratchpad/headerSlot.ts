/**
 * homeheader's shared slot, owner-keyed exactly like `useViewFacet`
 * (../app/viewReport.ts) — the same collision, the same two guards.
 *
 * `CrossFade` (../app/motion.tsx) keeps the outgoing pane mounted for the
 * fade as a FRESH mount: an unmount and a remount, so every effect in it
 * runs again. A pane that unconditionally writes the header slot on mount
 * and clears it on unmount therefore reclaims the header on its way out
 * and then wipes it as the fade ends — taking whatever the incoming pane
 * just wrote with it. `useLeaving()` stops the outgoing copy from writing
 * at all; the owner id stops it from clearing a header it no longer owns
 * even if it somehow still tried.
 */

import { useEffect, useId } from 'react';
import type { DependencyList, ReactNode } from 'react';
import { useLeaving } from '../app/motion';

/** `owner` is a stable per-mount id (`useId()`); `node: null` clears the
 *  slot, but only if `owner` still holds it — see `HomeMarkSide`'s
 *  `setScratchpadHeader` for the check. */
export type HeaderSlot = (owner: string, node: ReactNode | null) => void;

/** `deps` names exactly what should make this pane re-push its header —
 *  never `node` itself, which is a fresh JSX literal every render and
 *  would re-fire (and re-render the parent holding the slot) on every
 *  unrelated render of this pane. */
export function useHeaderSlot(
  headerSlot: HeaderSlot | undefined,
  node: ReactNode | null,
  deps: DependencyList,
) {
  const me = useId();
  const leaving = useLeaving();
  useEffect(() => {
    if (!headerSlot || leaving) return;
    headerSlot(me, node);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [headerSlot, me, leaving, ...deps]);
  useEffect(() => {
    if (!headerSlot || leaving) return;
    return () => headerSlot(me, null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [headerSlot, me, leaving]);
}
