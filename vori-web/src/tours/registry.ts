/**
 * Tour id → definition. Hand-written tours come from definitions.ts;
 * what's-new is built from the CHANGELOG (whatsNew.ts) against what the user
 * last saw and the build they are running.
 */

import { TOURS } from './definitions';
import { whatsNewTour } from './whatsNew';
import type { Tour } from './types';

export interface TourContext {
  /** `tours.seen` from the server slot */
  seen?: Record<string, string>;
  /** the running version (updates slice `current`) */
  current?: string;
}

export function findTour(id: string, ctx: TourContext = {}): Tour | null {
  if (id === 'whats-new' || id.startsWith('whats-new-')) {
    return whatsNewTour({ seen: ctx.seen?.['whats-new'], current: ctx.current });
  }
  return TOURS[id] ?? null;
}
