/**
 * The Backlog's Sort control. `null` is "no choice yet" and means the order
 * each folder already had (a project's task-list order, No project's
 * hand-ordered newest-first); the control shows it as "Folder order", an
 * option of its own (`'default'`, never stored or put in the URL) that clears
 * the remembered sort. Any other chosen value is an explicit sort.
 *
 * The choice rides `?sort=` like the filters do, and is also remembered in
 * this browser so a fresh visit to the tab comes back the way it was left.
 */

import type { AgentRecord } from 'vori-types';

export const SORTS = ['newest', 'oldest', 'priority', 'due', 'title'] as const;
export type BacklogSort = typeof SORTS[number];
/** the control's "no sort chosen" value; never stored, never in `?sort=` */
export const DEFAULT_SORT = 'default' as const;
export type SortOption = typeof DEFAULT_SORT | BacklogSort;
export const SORT_OPTIONS: readonly SortOption[] = [DEFAULT_SORT, ...SORTS];
export const SORT_LABEL: Record<SortOption, string> = {
  default: 'Folder order',
  newest: 'Newest first',
  oldest: 'Oldest first',
  priority: 'Priority',
  due: 'Due date',
  title: 'Title A-Z',
};

const KEY = 'vori.backlog.sort';

export function parseSort(v: string | null | undefined): BacklogSort | null {
  return (SORTS as readonly string[]).includes(v ?? '') ? (v as BacklogSort) : null;
}

export function loadSort(): BacklogSort | null {
  try { return parseSort(localStorage.getItem(KEY)); } catch { return null; }
}

export function saveSort(s: BacklogSort): void {
  try { localStorage.setItem(KEY, s); } catch { /* unavailable storage */ }
}

/** forget the remembered sort, so the folders come back in their own order */
export function clearSort(): void {
  try { localStorage.removeItem(KEY); } catch { /* unavailable storage */ }
}

const created = (r: AgentRecord) => r.queued_at || 0;
const newest = (a: AgentRecord, b: AgentRecord) => created(b) - created(a);
const rank = (r: AgentRecord) => (r.priority === 'high' ? 0 : r.priority === 'low' ? 2 : 1);
const dueKey = (r: AgentRecord): string | null => {
  const m = /^\d{4}-\d{2}-\d{2}/.exec(r.due ?? '');
  return m ? m[0] : null;
};

/** a sorted copy; ties fall back to newest first so the order is stable */
export function sortRows(rows: AgentRecord[], sort: BacklogSort): AgentRecord[] {
  const cmp: Record<BacklogSort, (a: AgentRecord, b: AgentRecord) => number> = {
    newest,
    oldest: (a, b) => created(a) - created(b),
    priority: (a, b) => rank(a) - rank(b) || newest(a, b),
    due: (a, b) => {
      const da = dueKey(a); const db = dueKey(b);
      if (da && db) return da < db ? -1 : da > db ? 1 : newest(a, b);
      return da ? -1 : db ? 1 : newest(a, b);
    },
    title: (a, b) => (a.title || a.label).localeCompare(b.title || b.label, undefined, { sensitivity: 'base' }),
  };
  return [...rows].sort((a, b) => cmp[sort](a, b) || newest(a, b));
}
