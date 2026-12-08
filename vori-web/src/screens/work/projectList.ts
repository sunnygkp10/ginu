/** The Projects list's rules in one place: filter, order, page (design §2, §3).
 *  Paging is client-side (Q3) — the projects slice already carries every project. */
import type { WorkProject } from 'vori-types';

export const PAGE_SIZE = 12;
export type StatusFilter = 'active' | 'finished' | 'archived' | 'all';
export const STATUS_FILTERS: readonly StatusFilter[] = ['active', 'finished', 'archived', 'all'];
export const STATUS_LABEL: Record<StatusFilter, string> = { active: 'Active', finished: 'Finished', archived: 'Archived', all: 'All' };

/** `none` in `?product=` means standalone only. */
export const STANDALONE = 'none';

export function statusFilterFrom(raw: string | null): StatusFilter {
  return (STATUS_FILTERS as readonly string[]).includes(raw ?? '') ? (raw as StatusFilter) : 'active';
}
export function pageFrom(raw: string | null): number {
  const n = Number.parseInt(raw ?? '', 10);
  return Number.isFinite(n) && n >= 1 ? n : 1;
}

/** Finished holds complete and cancelled work; archived is a separate shelf (Q5). */
export function matchesStatus(p: WorkProject, f: StatusFilter): boolean {
  if (f === 'all') return true;
  if (f === 'finished') return p.status === 'complete' || p.status === 'cancelled';
  return p.status === f;
}

export function filterProjects(projects: WorkProject[], f: { status: StatusFilter; product: string }): WorkProject[] {
  return projects
    .filter((p) => matchesStatus(p, f.status))
    .filter((p) => !f.product || (f.product === STANDALONE ? !p.product : p.product === f.product))
    // updated_at already covers the note and every stage file, tasks.md included
    .sort((a, b) => b.updated_at - a.updated_at);
}

export function pageOf<T>(rows: T[], page: number): { rows: T[]; page: number; pages: number } {
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const at = Math.min(page, pages);
  return { rows: rows.slice((at - 1) * PAGE_SIZE, at * PAGE_SIZE), page: at, pages };
}

/** done / (done + open); null when there are no checkboxes to count. */
export function taskProgress(p: WorkProject): { done: number; total: number } | null {
  const done = p.tasks?.done ?? 0;
  const total = done + (p.tasks?.open ?? 0);
  return p.stages?.tasks?.exists && total > 0 ? { done, total } : null;
}
