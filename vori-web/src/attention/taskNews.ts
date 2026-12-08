/**
 * A live task waiting on a person, for the bell's fallback against a
 * backend that serves no ranked `items` (stage.ts). It resolves by being
 * answered, never by being read, so it has no read state.
 * There is no "news" here any more: a finished, failed or cancelled lane
 * never reaches the bell by itself. The
 * tasks board is where finishes live; a lane's result reaches the bell only
 * when someone raises it as an action.
 */

import type { AgentRecord } from 'vori-types';

export interface BlockedItem {
  label: string;
  title: string;
  question: string;
  since: number;           // blocked_since || updated_at
}

/** every live record waiting on a person, oldest first. A task whose block
 *  IS a pending permission ask is left to the ask's own card (stage.ts),
 *  not shown twice. Only the fallback for a backend that serves no `items`
 *  reads this; otherwise the server's ranked list already holds the
 *  question. */
export function deriveBlocked(agents: Record<string, AgentRecord>,
                              askingLabels: ReadonlySet<string> = new Set()): BlockedItem[] {
  const out: BlockedItem[] = [];
  for (const r of Object.values(agents)) {
    if (r.status !== 'blocked') continue;
    if (askingLabels.has(r.label)) continue;
    out.push({
      label: r.label, title: r.title || r.label,
      question: r.question || '',
      since: r.blocked_since || r.updated_at,
    });
  }
  out.sort((a, b) => a.since - b.since);
  return out;
}
