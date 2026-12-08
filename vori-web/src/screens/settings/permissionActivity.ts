/** The permission log, as people read it (permission modes §6.3): which rows
 *  Ginu decided, which asked you, and the words each outcome is shown as.
 *  One table for the Activity list and the task detail's count. */
import type { PermissionRow } from 'vori-types';

export type ActivityFilter = 'All' | 'Ginu decided' | 'Asked you';
export const FILTERS: readonly ActivityFilter[] = ['All', 'Ginu decided', 'Asked you'];

const GINU = new Set([
  'judged_allow', 'judged_deny', 'judged_escalate', 'judge_failed', 'judge_skipped',
  'granted', 'granted_tool', 'granted_server', 'notify', 'mode_allowed', 'denied_by_mode',
  'redecided', 'ungated',
]);
const YOU = new Set([
  'ask', 'allowed', 'denied', 'dropped', 'always_allowed', 'always_allowed_server',
]);

export const ginuDecided = (r: PermissionRow) => GINU.has(r.outcome);
export const askedYou = (r: PermissionRow) => YOU.has(r.outcome);

export function matches(r: PermissionRow, f: ActivityFilter): boolean {
  return f === 'All' || (f === 'Ginu decided' ? ginuDecided(r) : askedYou(r));
}

const WORDS: Record<string, string> = {
  judged_allow: 'Ginu: ok', judged_deny: 'Ginu: no', judged_escalate: 'Ginu asked you',
  judge_failed: 'Ginu couldn’t check', judge_skipped: 'Ginu unsure',
  granted: 'standing grant', granted_tool: 'standing grant', granted_server: 'standing grant',
  notify: 'done, mentioned', mode_allowed: 'allowed by mode', denied_by_mode: 'refused by mode',
  redecided: 're-decided', ungated: 'ungated',
  ask: 'asked you', allowed: 'you allowed', denied: 'you denied', dropped: 'dropped',
  always_allowed: 'you: always', always_allowed_server: 'you: always',
  hook_blocked: 'hook blocked',
};
export const outcomeWords = (o: string) => WORDS[o] ?? o.replace(/_/g, ' ');

export function clock(ts: number): string {
  const d = new Date(ts * 1000);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/** How many decisions Ginu made for one task, in the recent ring. */
export function ginuCount(rows: PermissionRow[] | undefined, label: string): number {
  return (rows ?? []).filter((r) => r.label === label && ginuDecided(r)).length;
}
