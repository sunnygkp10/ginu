import { CategoryChip, useCategoryFilter } from './category';
import { PendingButton } from '../../components/PendingButton';
import { LoadingLine } from '../../components/Loaders';
import { EmptyLine } from '../../components/EmptyState';
import { PAGE_SIZES, Pagination } from '../../components/Pagination';
/**
 * T6.1 — History: `/tasks?tab=history`, the third tab on the Tasks screen.
 * Everything that has left the board or the backlog for good: every
 * terminal record, ticked `me` reminders (`status: 'done'`) included —
 * the six of them `archived_list`/`/agents?tab=archive` has always
 * dropped, because that query's own contract excludes `DONE` on purpose
 * (a reminder never ran). `history_list` (`vori/tasks.py`, T2.1) is the
 * query built to include them instead of moving that bug to a new URL.
 *
 * Reuses `ArchiveView`'s 20-per-page shape (`screens/agents/AgentsScreen.tsx`)
 * but the board's own vocabulary — title, executor, status (the T3.4
 * finished/failed split), merge verdict, summary — and the SAME `?project=`
 * filter the board and backlog already share (T5.2's popover). One page
 * fetched at a time, filter applied server-side before paging
 * (remote-state-transport design §6.3) — this screen used to pull every
 * closed record on mount to slice and filter in the browser, which is
 * what made `history_list` a multi-megabyte `ack` once the registry grew.
 *
 * Sorted by `terminal_at || done_at` descending, not `done_at` alone: R9's
 * `terminal_at` (`vori-types/schema.ts`) is stamped in `TaskStore.save()`
 * for every transition into a closed status, live records included —
 * `done_at` stays the reaper-only/ticked-reminder timestamp underneath it,
 * still the right field for the small set of records that predate
 * `terminal_at` and carry only the older one. This is the schema's own
 * documented fallback, not a new convention invented here.
 *
 * A row click only sets the shared `?task=` param; `TasksScreen`'s single
 * resolver (slice → `agent.record` → archive) owns the detail popup for
 * every tab, so this view never opens, toasts about or clears it.
 */

import { useIsDesktop } from '../../app/useBreakpoint';
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { connection } from '../../connection/connection';
import { NotWired } from '../../components/NotWired';
import { useProjects } from '../../store/slices';
import { useWired } from '../../store/wired';
import { StatusDot } from '../../components/StatusDot';
import { Divider } from '../../components/Divider';
import { outcomeNote, outcomeOf } from './outcome';
import { parseProjectFilter, serializeProjectFilter } from './shared';

/** the server's `history_list` status filter (applied before paging) */
export const STATUS_FILTERS = [
  { value: '', label: 'All' },
  { value: 'awaiting_review', label: 'Awaiting review' },
  { value: 'merged', label: 'Merged' },
  { value: 'failed', label: 'Failed or cancelled' },
  { value: 'reminders', label: 'Reminders' },
];

const DEFAULT_SIZE = 25;

/** "Today 12:32", "Yesterday 18:10", "3 Nov 09:05", and the year once it is another one */
export function whenCol(ts?: number, now: Date = new Date()): string {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  const clock = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  if (diff === 0) return `Today ${clock}`;
  if (diff === 1) return `Yesterday ${clock}`;
  const month = d.toLocaleString('en-GB', { month: 'short' });
  return `${d.getDate()} ${month}${d.getFullYear() === now.getFullYear() ? '' : ` ${d.getFullYear()}`} ${clock}`;
}

/** the schema's own documented fallback (`vori-types/schema.ts`'s
 *  `terminal_at` doc comment) — never `updated_at`, which every
 *  `TaskStore.save()` bumps regardless of whether anything ended. */
function terminalTime(r: AgentRecord): number {
  return r.terminal_at || r.done_at || 0;
}

interface HistoryPage {
  rows: AgentRecord[];
  total: number;
  projects: string[];
}

export function HistoryView() {
  const wired = useWired({ acts: ['history_list'] });
  const [loaded, setLoaded] = useState<HistoryPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const isDesktop = useIsDesktop();
  const projects = useProjects((st) => st.data?.projects);

  const page = Math.max(1, parseInt(searchParams.get('page') ?? '1', 10) || 1);
  const sizeParam = parseInt(searchParams.get('size') ?? '', 10);
  const PAGE_SIZE = (PAGE_SIZES as readonly number[]).includes(sizeParam) ? sizeParam : DEFAULT_SIZE;
  const projectFilter = useMemo(
    () => parseProjectFilter(searchParams.get('project')), [searchParams]);
  const projectParam = serializeProjectFilter(projectFilter);
  const categoryFilter = useCategoryFilter();
  const statusParam = STATUS_FILTERS.some((f) => f.value === searchParams.get('status'))
    ? (searchParams.get('status') ?? '') : '';

  // One page at a time (remote-state-transport design §6.3), the project
  // filter applied on the server before paging rather than after — a
  // filtered page must not fetch wider than it needs to just to throw
  // most of it away in the browser.
  const load = useCallback(() => {
    if (!wired.wired) return;
    setRetrying(true);
    connection.act(
      'history_list',
      { page: page - 1, size: PAGE_SIZE, project: projectParam || undefined, status: statusParam || undefined, category: categoryFilter.param || undefined },
      (ok, why, data) => {
        setRetrying(false);
        const d = data as { rows?: AgentRecord[]; total?: number; projects?: string[] } | undefined;
        if (ok && d && Array.isArray(d.rows)) {
          setError(null); setLoaded({ rows: d.rows, total: d.total ?? d.rows.length, projects: d.projects ?? [] });
        } else {
          setError(why || 'could not load history');
        }
      },
    );
  }, [wired.wired, page, projectParam, statusParam, categoryFilter.param, PAGE_SIZE]);

  useEffect(load, [load]);

  // A URL page beyond what the server actually has (a stale link, a
  // project filter just narrowed it, a record aged off) is corrected to
  // the real last page — the old client-side slice used to clamp this
  // silently; the server can only say how many there are after a page
  // has come back, so the correction is a step behind here instead.
  const pages = loaded ? Math.max(1, Math.ceil(loaded.total / PAGE_SIZE)) : 1;
  useEffect(() => {
    if (loaded && page > pages) {
      const next = new URLSearchParams(searchParams);
      if (pages === 1) next.delete('page'); else next.set('page', String(pages));
      setSearchParams(next);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, page, pages]);

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (value === null) next.delete(key);
    else next.set(key, value);
    setSearchParams(next);
  };
  const setTask = (label: string | null) => setParam('task', label);

  if (!wired.wired) return <NotWired what="history" />;
  if (error) {
    return (
      <div className="flex flex-col items-start gap-xs font-mono text-body">
        <span style={{ color: 'var(--error)' }}>{error}</span>
        <PendingButton pending={retrying} style={{ color: 'var(--listening)' }} onClick={load}>retry ›</PendingButton>
      </div>
    );
  }
  if (loaded === null) return <LoadingLine>Loading history…</LoadingLine>;

  // T5.2's filter, the same set-membership test the board and backlog use —
  // never a second resolver. That shared resolver is now the server-resolved
  // `project_slug` (unified-state §1.2c): `projectOf`'s client-side id-scan was
  // deleted with that row, and re-deriving a project in the browser by
  // re-parsing the board index is exactly what it stopped doing. Filtering
  // again here is a no-op once the server has already narrowed the page by
  // `project`; kept as the belt for a server (or a test double standing in
  // for one) that hands back a page it did not filter itself.
  const filtered = projectFilter.size === 0
    ? loaded.rows
    : loaded.rows.filter((r) => projectFilter.has(r.project_slug ?? ''));
  const sorted = [...filtered].sort((a, b) => terminalTime(b) - terminalTime(a));
  const clamped = Math.min(page, pages);
  const visible = sorted;

  // A column that is empty for the whole page is dropped, not shown as a
  // column of dashes. A phone has room for the title and the one word that
  // matters: where it ended up.
  const hasProject = visible.some((r) => !!r.project_slug);
  const hasSummary = visible.some((r) => !!r.summary);
  const cols = [
    { key: 'title', width: 'minmax(160px,2fr)', show: true },
    { key: 'project', width: 'minmax(100px,1fr)', show: hasProject },
    { key: 'executor', width: '100px', show: true },
    { key: 'status', width: 'minmax(150px,1fr)', show: true },
    { key: 'summary', width: 'minmax(160px,2fr)', show: hasSummary },
    { key: 'finished', width: '130px', show: true },
  ].filter((c) => c.show);
  const has = (k: string) => cols.some((c) => c.key === k);
  const grid = { display: 'grid', gap: '0 12px', gridTemplateColumns: isDesktop
    ? cols.map((c) => c.width).join(' ')
    : 'minmax(0,3fr) minmax(0,2fr)' };
  const wide = isDesktop ? '' : 'hidden';
  const projectName = (slug: string) => (projects ?? []).find((p) => p.slug === slug)?.name || slug;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-md">
      {sorted.length === 0 ? (
        <EmptyLine>{statusParam || projectParam || categoryFilter.param ? 'Nothing in history matches that filter' : 'Nothing in history yet'}</EmptyLine>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="pb-sm font-mono text-label font-semibold uppercase text-fg-faint" style={grid}>
            <span>title</span>
            {has('project') && <span className={wide}>project</span>}
            <span className={wide}>executor</span>
            <span>status</span>
            {has('summary') && <span className={wide}>summary</span>}
            <span className={wide}>finished</span>
          </div>
          <Divider placement="row" />
          <div className="vori-list-enter min-h-0 flex-1 overflow-y-auto">
            {visible.map((r, i) => {
              const out = outcomeOf(r);
              return (
                <Fragment key={r.label}>
                {i > 0 && <Divider placement="row" />}
                <button
                  onClick={() => setTask(r.label)}
                  className="w-full items-center py-sm text-left text-body text-fg-muted hover:bg-hover"
                  style={grid}
                >
                  <span className="flex min-w-0 items-center gap-xs">
                    <span className="truncate text-fg">{r.title || r.label}</span>
                    <CategoryChip r={r} />
                  </span>
                  {has('project') && <span className={`truncate ${wide}`}>{r.project_slug ? projectName(r.project_slug) : ''}</span>}
                  <span className={wide}>{r.executor === 'me' ? 'me' : (r.executor || r.role || 'assistant')}</span>
                  {/* the server's one word, as a dot and the word: where the work ended up, merge folded in */}
                  <span className="inline-flex min-w-0 items-center gap-xs" title={outcomeNote(r)}>
                    <StatusDot color={out.color.replace(/^var\(--(.+)\)$/, '$1')} />
                    <span className="truncate">{out.label}</span>
                  </span>
                  {has('summary') && <span className={`truncate ${wide}`}>{r.summary || ''}</span>}
                  <span className={`text-fg-faint ${wide}`}>{whenCol(terminalTime(r))}</span>
                </button>
                </Fragment>
              );
            })}
          </div>
          <Pagination
            page={clamped}
            pageSize={PAGE_SIZE}
            total={loaded.total}
            onPage={(n) => setParam('page', n === 1 ? null : String(n))}
            onPageSize={(n) => {
              // a new size returns to page 1 (the old page number means
              // something else at the new size)
              const next = new URLSearchParams(searchParams);
              next.delete('page');
              if (n === DEFAULT_SIZE) next.delete('size'); else next.set('size', String(n));
              setSearchParams(next);
            }}
          />
        </div>
      )}
    </div>
  );
}
