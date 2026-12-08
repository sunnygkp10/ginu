/**
 * Service notices, client half. The engine validates and caches; the clock
 * is read here, because the slice holds what was live at the last fetch and
 * the next fetch can be half an hour away — an expired notice must stop
 * showing the moment its `ends` passes, not at the next push.
 *
 * Every rule is a pure function so the panel, the bell and the banner agree
 * by construction: all three read `useLiveNotices()`.
 *
 * An old backend never sends the slice, and the store's empty default
 * renders nothing (frontend-must-tolerate-old-backend).
 */

import { useEffect, useState } from 'react';
import type { ServiceNotice } from 'vori-types';
import { useNotices } from '../store/slices';

const SEVERITY_RANK: Record<string, number> = { info: 0, warning: 1, outage: 2 };

/** setTimeout stores a signed 32-bit delay; anything larger fires at once. */
const MAX_TIMEOUT_MS = 2 ** 31 - 1;

const ms = (iso: unknown): number => (typeof iso === 'string' ? Date.parse(iso) : NaN);

/** Notices live at `nowMs` that this install has not closed. A time that
 *  does not parse drops the notice: showing one with no end is exactly what
 *  the file format forbids. Order is kept (the engine sends soonest-ending
 *  first). */
export function liveNotices(items: ServiceNotice[] | undefined,
                            dismissed: string[] | undefined,
                            nowMs: number): ServiceNotice[] {
  if (!Array.isArray(items)) return [];
  const closed = new Set(Array.isArray(dismissed) ? dismissed : []);
  return items.filter((n) => {
    if (!n || closed.has(n.id)) return false;
    const starts = ms(n.starts);
    const ends = ms(n.ends);
    return Number.isFinite(starts) && Number.isFinite(ends) && starts <= nowMs && nowMs < ends;
  });
}

/** The soonest start or end still ahead of `nowMs`, or null — when the
 *  live set next changes by itself. */
export function nextBoundary(items: ServiceNotice[] | undefined, nowMs: number): number | null {
  if (!Array.isArray(items)) return null;
  let best: number | null = null;
  for (const n of items) {
    for (const t of [ms(n?.starts), ms(n?.ends)]) {
      if (Number.isFinite(t) && t > nowMs && (best === null || t < best)) best = t;
    }
  }
  return best;
}

/** The one notice the thin banner shows: outage severity only, and when
 *  several are live the one ending last. */
export function outageBanner(live: ServiceNotice[]): ServiceNotice | null {
  let pick: ServiceNotice | null = null;
  for (const n of live) {
    if (n.severity !== 'outage') continue;
    if (!pick || ms(n.ends) > ms(pick.ends)) pick = n;
  }
  return pick;
}

export function severityRank(s: string): number {
  return SEVERITY_RANK[s] ?? 0;
}

/** Hook: the live, unclosed notices, re-evaluated at the next start or end
 *  so an expiry takes effect on time with no push. */
export function useLiveNotices(): ServiceNotice[] {
  const items = useNotices((s) => s.data.items);
  const dismissed = useNotices((s) => s.data.dismissed);
  const [now, setNow] = useState(() => Date.now());

  // Re-armed from the timer itself, never from `now`: an effect that
  // depends on `now` and sets it re-runs on its own write, which is an
  // endless render loop ("Maximum update depth exceeded" in the Bell).
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = () => {
      const t = Date.now();
      setNow(t);
      const next = nextBoundary(items, t);
      if (next === null) return;
      timer = setTimeout(arm, Math.min(next - t + 50, MAX_TIMEOUT_MS));
    };
    arm();
    return () => clearTimeout(timer);
  }, [items]);

  return liveNotices(items, dismissed, now);
}
