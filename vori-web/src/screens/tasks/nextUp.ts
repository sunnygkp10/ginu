/**
 * Next up, derived (tasks-board design §4.2, Q1): what runs next, not a list
 * somebody keeps.
 *  1. each active project's Run-next task — the first open line, in file
 *     order, whose card is queued and not a reminder (`nextRunnable`, the one
 *     rule Work uses). The project active for voice first, then by project
 *     `updated_at`;
 *  2. loose tasks due within 7 days, overdue included, newest created first
 *     (the oldest-first lists were entirely stale).
 *
 * Nothing else: an old undated reminder stays in Backlog › No project. This is
 * the browser's twin of `WorkerPool.tasks_page`'s `next_up` filter; the paged
 * phone board asks the server, everyone else computes it here.
 */

import type { AgentRecord, WorkProject } from 'vori-types';
import { nextRunnable, taskRecordFor } from '../work/taskBinding';

export const NEXT_UP_DUE_DAYS = 7;
const PRIORITY_BAND: Record<string, number> = { high: 0, normal: 1, low: 2 };

/** `2026-11-14` (or an ISO datetime) is within `days` of today, overdue
 *  included; anything that is not a date is not due — never a guess */
export function dueWithin(due: string | undefined, days: number, now: Date = new Date()): boolean {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec((due ?? '').trim());
  if (!m) return false;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  if (Number.isNaN(d.getTime())) return false;
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((d.getTime() - today.getTime()) / 86_400_000) <= days;
}

export function nextUpRecords({ records, agents, projects, activeSlug, now }: {
  /** what the board may show (after the project and workflow filters) */
  records: AgentRecord[];
  /** every record, for resolving a line to its card */
  agents: Record<string, AgentRecord>;
  projects: WorkProject[];
  /** the project active for voice, '' for none */
  activeSlug: string;
  now?: Date;
}): AgentRecord[] {
  const visible = new Map(records.map((r) => [r.label, r]));
  const ordered = projects
    .filter((p) => p.status === 'active')
    .sort((a, b) => Number(b.slug === activeSlug) - Number(a.slug === activeSlug)
      || (b.updated_at ?? 0) - (a.updated_at ?? 0));
  const out: AgentRecord[] = [];
  const seen = new Set<string>();
  for (const p of ordered) {
    const row = nextRunnable(p.tasks.rows ?? [], p.slug, agents);
    const rec = row ? taskRecordFor(row, p.slug, agents) : undefined;
    const shown = rec ? visible.get(rec.label) : undefined;
    if (shown && !seen.has(shown.label)) { seen.add(shown.label); out.push(shown); }
  }
  const loose = records
    .filter((r) => r.status === 'queued' && !r.project_slug && !seen.has(r.label)
      && dueWithin(r.due, NEXT_UP_DUE_DAYS, now))
    .sort((a, b) => (PRIORITY_BAND[a.priority ?? 'normal'] ?? 1) - (PRIORITY_BAND[b.priority ?? 'normal'] ?? 1)
      || (b.queued_at ?? 0) - (a.queued_at ?? 0));
  return [...out, ...loose];
}
