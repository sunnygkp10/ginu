/**
 * Backlog: three panes (tasks-board design §4.1) — Outlook's folders, message
 * list and reading pane; Linear's dense one-line rows. It is the Backlog tab's
 * panel inside `TasksScreen`, mounted once opened.
 *
 *   Folders        one per project with queued items, plus every active
 *                  project (zero, muted), plus **No project**, first.
 *   List           the folder's items as 40px rows: state, title, executor,
 *                  one fact, ↑ high. Run (or ☐) and Delete on hover or focus.
 *   Detail         `TaskDetail` for `?task=`, beside the list.
 *
 * URL: `?tab=backlog&folder=<slug>&task=<label>&page=&size=` (`folder=none` is
 * No project). Old links keep working: `?project=<slug>` is read as the folder,
 * `?open=none` as `folder=none`, and a bare `?task=` selects the folder that
 * holds it. A project folder follows its `tasks.md` order; No project is
 * newest-created first and can be reordered by hand. Below `lg` there is no
 * third pane — the item opens in the shared dialog (`TasksScreen` owns the one
 * `?task=` resolver and that dialog); on a phone the folders are a select.
 *
 * Run and Run next ask Ginu for a project task (`runTask.tsx`), exactly as
 * Work does, and use Work's own `nextRunnable` rule to pick the next one.
 */

import { Divider } from '../../components/Divider';
import { CategoryChip, UNTAGGED, useCategories, useCategoryFilter } from '../tasks/category';
import { FilterChips, TasksFilter, type FilterGroup } from '../tasks/TasksFilter';
import { Play, Search, Square, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { AgentRecord, WorkProject } from 'vori-types';
import { useIsDesktop } from '../../app/useBreakpoint';
import { Button } from '../../components/Button';
import { SearchField } from '../../components/Field';
import { Card } from '../../components/Card';
import { EmptyLine } from '../../components/EmptyState';
import { LoadingLine } from '../../components/Loaders';
import { SplitView } from '../../components/SplitView';
import { IconButton } from '../../components/IconButton';
import { NavSplit } from '../../components/NavSplit';
import { PAGE_SIZES, Pagination } from '../../components/Pagination';
import { SideList } from '../../components/SideList';
import { StatusDot } from '../../components/StatusDot';
import { ICON } from '../../components/icons';
import { pendingAct } from '../../components/pendingAction';
import { connection } from '../../connection/connection';
import { useAgents, useProjects } from '../../store/slices';
import { useWired } from '../../store/wired';
import { CreateTaskDialog } from '../tasks/CreateTaskDialog';
import { useCanRun, useRunTask } from '../tasks/runTask';
import { TaskDetail } from '../tasks/TaskDetail';
import { looseSort, queueSort } from '../tasks/shared';
import {
  DEFAULT_SORT, SORT_LABEL, SORT_OPTIONS, clearSort, loadSort, parseSort, saveSort, sortRows, type BacklogSort,
} from './backlogSort';
import { taskProgress } from '../work/projectList';
import { groupByPriority, groupBySection, matchesQuery, pageOf, rowLine, splitNumber } from './backlogView';
import { plainTitle } from '../tasks/plainTitle';
import { nextRunnable, runNextReason, taskRecordFor } from '../work/taskBinding';

const NO_AGENTS: Record<string, AgentRecord> = {};
const NONE = 'none';
const DEFAULT_SIZE = 25;
const FILTERS = ['All', 'Agent tasks', 'Reminders'] as const;
type Filter = typeof FILTERS[number];

interface Folder { key: string; slug: string; name: string; count: number; voice: boolean }

/** the board's `reorderTo` math, for a list sorted NEWEST first: a midpoint
 *  `sort_key` between the dragged row's new neighbours. Above the first row
 *  means a larger key than it, below the last a smaller one. */
const bandOf = (r: AgentRecord) => (r.priority === 'high' || r.priority === 'low' ? r.priority : 'normal');

function reorderWithin(rows: AgentRecord[], label: string, index: number, banded = false) {
  const rest = rows.filter((r) => r.label !== label);
  const above = rest[index - 1];
  const below = rest[index];
  // under priority headings a row stays in its band: a drop with neither
  // neighbour in the row's own band would cross a heading, so it is refused
  if (banded) {
    const own = rows.find((r) => r.label === label);
    if (own && !((above && bandOf(above) === bandOf(own)) || (below && bandOf(below) === bandOf(own)))) return;
  }
  const keyOf = (r?: AgentRecord) => (r ? (r.sort_key || r.queued_at || 0) : null);
  const ak = keyOf(above);
  const bk = keyOf(below);
  let key: number;
  if (ak !== null && bk !== null) key = (ak + bk) / 2;
  else if (bk !== null) key = bk + 60;    // above everything
  else if (ak !== null) key = ak - 60;    // below everything
  else key = Date.now() / 1000;
  connection.act('task_reorder', { label, sort_key: key });
}

function moveWithin(rows: AgentRecord[], label: string, delta: number, banded = false) {
  const i = rows.findIndex((r) => r.label === label);
  if (i < 0) return;
  const target = Math.max(0, Math.min(rows.length - 1, i + delta));
  if (target === i) return;
  reorderWithin(rows, label, target > i ? target + 1 : target, banded);
}

function Row({ r, selected, phone, draggable, showPriority, numbered, onSelect, onRun, onMove, onDragStart, rowRef }: {
  r: AgentRecord; selected: boolean; phone: boolean; draggable: boolean;
  /** the row says its own priority only when no heading above it does */
  showPriority: boolean;
  /** a project folder's rows put the task number in its own faint column */
  numbered: boolean;
  onSelect: () => void; onRun: () => void;
  onMove?: (delta: number) => void;
  onDragStart: (e: DragEvent) => void;
  rowRef: (el: HTMLButtonElement | null) => void;
}) {
  const doneWired = useWired({ acts: ['task_done'] });
  const canRun = useCanRun(r);
  const me = r.executor === 'me';
  const full = plainTitle(r.title || r.label);
  const split = numbered ? splitNumber(full) : { num: '', rest: full };
  const title = full;
  const line = rowLine(r, Date.now() / 1000, showPriority);
  const reveal = phone ? '' : 'md:opacity-0 md:group-focus-within:opacity-100 md:group-hover:opacity-100';
  // The buttons sit over the right end of the meta line and its reserve
  // follows the control size (44px on touch), not a guess at it. On a phone in
  // reorder mode there are four 44px buttons: they form one row under the text.
  const below = phone && !!onMove;
  const actionCount = me ? 0 : 1;
  return (
    <div role="listitem" data-brow="" draggable={draggable} onDragStart={onDragStart}
         className={`group relative flex items-start ${below ? 'flex-wrap' : ''} ${selected ? 'bg-hover' : 'hover:bg-hover'}`}
         style={{ borderLeft: `2px solid ${selected ? 'var(--accent)' : 'transparent'}` }}>
      {/* the leading slot is a reminder's tick box; an agent task has none */}
      {me && (
        <IconButton variant="ghost" size="compact" label={`done: ${title}`} disabled={!doneWired.wired}
                    className="ml-xs mt-xs shrink-0"
                    onClick={() => pendingAct('task_done', { label: r.label })}>
          <Square aria-hidden size={ICON.control} strokeWidth={1.5} />
        </IconButton>
      )}
      <button type="button" data-brow-select="" ref={rowRef} onClick={onSelect} aria-current={selected ? 'true' : undefined}
              aria-label={title}
              className={`flex min-h-9 min-w-0 flex-1 items-start gap-md py-sm text-left ${me ? 'pl-0' : 'pl-md'} ${below ? 'pr-md' : ''}`}
              // the actions sit over the right end of the row: keep the text clear of them
              style={below ? undefined : { paddingRight: `calc(var(--control-h-compact) * ${actionCount} + var(--space-md))` }}>
        {/* two lines: the title, then one muted line — created (exact date on hover),
            who it is for, due, priority, comments — and the category chip */}
        {numbered && <span className="w-12 shrink-0 font-mono text-body text-fg-faint">{split.num}</span>}
        <span data-brow-text="" className="flex min-w-0 flex-1 flex-col gap-2xs">
          <span className="line-clamp-2 min-w-0 text-body text-fg">{split.rest}</span>
          <span data-brow-meta="" className="flex min-w-0 items-center gap-sm overflow-hidden whitespace-nowrap text-body text-fg-faint">
            {line.created && <span className="shrink-0" title={line.createdTitle}>{line.created}</span>}
            {line.context && (
              <span className="min-w-0 truncate" style={line.overdue ? { color: 'var(--error)' } : undefined}>
                {line.created ? '· ' : ''}{line.context}
              </span>
            )}
            <CategoryChip r={r} />
          </span>
        </span>
      </button>
      {/* the actions sit at the right end of the meta line, so the title owns
          the whole row width: on hover or focus from md up, always on touch */}
      <span className={below ? 'flex w-full shrink-0 items-center justify-end gap-3xs pb-xs pr-xs' : `absolute flex items-center gap-3xs ${reveal}`}
            style={below ? undefined : { right: 'var(--space-md)', top: 'var(--space-3xs)' }}>
        {below && (
          <>
            <IconButton variant="ghost" size="compact" label={`move ${title} up`} onClick={() => onMove(-1)}>↑</IconButton>
            <IconButton variant="ghost" size="compact" label={`move ${title} down`} onClick={() => onMove(+1)}>↓</IconButton>
          </>
        )}
        {!me && (
          <IconButton variant="ghost" size="compact" label={`run ${title} now`} disabled={!canRun} onClick={onRun}>
            <Play aria-hidden size={ICON.micro} strokeWidth={1.5} />
          </IconButton>
        )}
      </span>
    </div>
  );
}

export function BacklogScreen({ openTask = null, onOpenLog = () => {}, creating = false, onCreatingChange = () => {} }: {
  /** the record `?task=` resolved to (TasksScreen's one resolver) */
  openTask?: AgentRecord | null;
  onOpenLog?: (runId: string) => void;
  /** New task is the page header's button, so the create dialog is open or
   *  not by the caller's say; it opens here because only this screen knows the
   *  folder (and so the project) the new task belongs in */
  creating?: boolean;
  onCreatingChange?: (open: boolean) => void;
}) {
  const agents = useAgents((s) => s.data.agents ?? NO_AGENTS);
  const projectsSlice = useProjects((s) => s.data);
  const reorderWired = useWired({ acts: ['task_reorder'] });
  const isDesktop = useIsDesktop();
  const [searchParams, setSearchParams] = useSearchParams();
  const { run, confirm } = useRunTask(agents);
  const categoryFilter = useCategoryFilter();
  // `?sort=` wins; else what this browser last chose; else the folder's own order
  const sort: BacklogSort | null = parseSort(searchParams.get('sort')) ?? loadSort();
  // the type filter lives in the URL (`?type=`), set from the page's one Filter control
  const typeParam = searchParams.get('type');
  const filter: Filter = typeParam === 'agent' ? 'Agent tasks' : typeParam === 'reminders' ? 'Reminders' : 'All';
  const [dragLabel, setDragLabel] = useState('');
  const [insertAt, setInsertAt] = useState(-1);
  const rowRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const paneRef = useRef<HTMLDivElement | null>(null);

  const projects: WorkProject[] = projectsSlice?.projects ?? [];
  const activeSlug = projectsSlice?.active ?? '';
  const queued = useMemo(
    () => Object.values(agents).filter((r) => r.status === 'queued' && r.kind !== 'ide'),
    [agents],
  );

  // ---- folders ----------------------------------------------------------
  // The filter belongs to the whole backlog, not to one folder: a folder's
  // count is what the list would show under it, and a folder with none is
  // not offered (the one exception to "every active project is listed" this
  // screen used to make — a row you can only open to read "nothing here" is
  // clutter).
  const query = searchParams.get('q') ?? '';
  const passes = (r: AgentRecord) => (filter === 'All'
    || (filter === 'Reminders' ? r.executor === 'me' : r.executor !== 'me'))
    && categoryFilter.matches(r) && matchesQuery(r, query);
  const folders = useMemo<Folder[]>(() => {
    const counts = new Map<string, number>();
    for (const r of queued) {
      if (!passes(r)) continue;
      counts.set(r.project_slug ?? '', (counts.get(r.project_slug ?? '') ?? 0) + 1);
    }
    const slugs = new Set<string>(counts.keys());
    slugs.delete('');
    const meta = new Map(projects.map((p) => [p.slug, p]));
    const named = Array.from(slugs).map((slug) => ({
      key: slug, slug, name: meta.get(slug)?.name || slug,
      count: counts.get(slug) ?? 0, voice: slug === activeSlug,
      at: meta.get(slug)?.updated_at ?? 0,
    })).sort((a, b) => b.at - a.at || a.slug.localeCompare(b.slug));
    const none = { key: NONE, slug: '', name: 'No project', count: counts.get('') ?? 0, voice: false };
    return [none, ...named].filter((f) => f.count > 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queued, projects, activeSlug, filter, categoryFilter.matches, query]);

  // `?folder=` wins; then the old links (`?project=`, `?open=none`), then the
  // folder that holds `?task=`, then the first folder. One that is wanted but
  // has nothing under this filter is not there to select: the first that does
  // stands in, and with none at all `folder` is a placeholder the empty state
  // never reads from.
  const taskParam = searchParams.get('task') ?? '';
  const holder = taskParam ? (agents[taskParam] ?? (openTask?.label === taskParam ? openTask : null)) : null;
  const wanted = searchParams.get('folder')
    ?? (searchParams.get('open') === 'none' ? NONE : null)
    ?? (searchParams.get('project') ? searchParams.get('project')!.split(',')[0].trim() : null)
    ?? (holder ? (holder.project_slug || NONE) : null);
  const nothing = folders.length === 0;
  const folder: Folder = folders.find((f) => f.key === wanted) ?? folders[0]
    ?? { key: NONE, slug: '', name: 'Backlog', count: 0, voice: false };
  const isNone = folder.key === NONE;
  const project = isNone ? undefined : projects.find((p) => p.slug === folder.slug);

  const setParams = (edit: (p: URLSearchParams) => void, replace = false) => {
    const next = new URLSearchParams(searchParams);
    edit(next);
    setSearchParams(next, { replace });
  };
  const pickFolder = (key: string) => setParams((p) => {
    p.set('folder', key); p.delete('task'); p.delete('page'); p.delete('open');
  });

  // ---- the folder's rows ------------------------------------------------
  const ordered = useMemo(() => {
    const inFolder = queued.filter((r) => (r.project_slug ?? '') === folder.slug);
    if (sort) return sortRows(inFolder, sort);
    if (isNone) return [...inFolder].sort(looseSort);
    // file order; a record whose line is gone goes last, in queue order
    const index = new Map((project?.tasks.rows ?? []).map((row, i) => [row.task_line_id, i]));
    const at = (r: AgentRecord) => (r.task_line_id && index.has(r.task_line_id) ? index.get(r.task_line_id)! : Infinity);
    return [...inFolder].sort((a, b) => {
      const d = at(a) - at(b);
      return Number.isNaN(d) || d === 0 ? queueSort(a, b) : d;
    });
  }, [queued, folder.slug, isNone, project, sort]);
  const rows = ordered.filter(passes);

  const sizeParam = parseInt(searchParams.get('size') ?? '', 10);
  const size = (PAGE_SIZES as readonly number[]).includes(sizeParam) ? sizeParam : DEFAULT_SIZE;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const page = Math.min(Math.max(1, parseInt(searchParams.get('page') ?? '1', 10) || 1), pages);
  const shown = rows.slice((page - 1) * size, page * size);
  const selectedLabel = taskParam;
  // the detail is hidden until an item is chosen; then it is the reader beside (phone: over) the list
  const readerOpen = !!taskParam;
  // Priority headings: only where the page is already in priority order (Folder
  // order of No project, or the Priority sort), so a heading never reorders
  // anything; a project folder in its own file order simply shows none.
  const bands = useMemo(() => {
    if (sort && sort !== 'priority') return [];
    const rank = (r: AgentRecord) => (bandOf(r) === 'high' ? 0 : bandOf(r) === 'low' ? 2 : 1);
    if (shown.some((r, i) => i > 0 && rank(r) < rank(shown[i - 1]))) return [];
    const got = groupByPriority(shown);
    return got[0]?.heading ? got : [];
  }, [shown, sort]);
  const headed = bands.length > 0;
  // A project folder in its own file order is grouped by the project's own
  // sections ("3. Homepage sections · 3 left"), the structure the project page
  // already shows. Any other sort, or a folder with no sections, stays flat.
  const projectRows = project?.tasks.rows ?? [];
  const rowOf = useMemo(() => new Map(projectRows.map((row) => [row.task_line_id, row])), [projectRows]);
  const sectioned = !!project && !sort && projectRows.some((row) => row.heading);
  const sections = useMemo(
    () => (sectioned ? groupBySection(shown, (r) => rowOf.get(r.task_line_id ?? '')?.heading ?? '') : []),
    [sectioned, shown, rowOf]);
  const leftIn = (heading: string) => projectRows.filter((row) => row.heading === heading && !row.done).length;

  // ---- run next ---------------------------------------------------------
  let nextRec: AgentRecord | undefined;
  let nextReason = '';
  if (project) {
    const row = nextRunnable(project.tasks.rows ?? [], project.slug, agents);
    nextRec = row ? taskRecordFor(row, project.slug, agents) : undefined;
    nextReason = runNextReason(project.tasks.rows ?? [], project.status, row);
  } else if (isNone) {
    nextRec = queued.filter((r) => !r.project_slug).sort(looseSort).find((r) => r.executor !== 'me');
    nextReason = nextRec ? '' : 'Nothing queued to run.';
  } else {
    nextReason = 'Nothing queued to run.';
  }
  const nextCanRun = useCanRun(nextRec ?? ({} as AgentRecord));
  const counted = project ? taskProgress(project) : null;
  const progress = !project ? '' : counted
    ? `${counted.done} of ${counted.total} done`
    : `${(project.tasks.rows ?? []).filter((row) => row.done).length} of ${(project.tasks.rows ?? []).length} done`;

  // ---- selection and keys ----------------------------------------------
  // a row click or arrow key already has its row on screen; any other change
  // of `?task=` (a link, the bell, the global search) is brought into view below
  const pickedHere = useRef('');
  const select = (label: string, replace = false) => {
    pickedHere.current = label;
    setParams((p) => p.set('task', label), replace);
  };
  const clearSelection = () => setParams((p) => p.delete('task'), true);
  const [scrollTo, setScrollTo] = useState('');
  // `located` is 0 until the item is among the rows, so a link opened on a cold
  // load (the list still empty at mount) is brought into view when it arrives
  const located = taskParam ? pageOf(rows, taskParam, size) : 0;
  const handled = useRef('');
  useEffect(() => {
    if (!taskParam) { handled.current = ''; return; }
    if (taskParam === pickedHere.current || handled.current === taskParam || located === 0) return;
    handled.current = taskParam;
    if (located !== page) setParams((p) => { if (located === 1) p.delete('page'); else p.set('page', String(located)); }, true);
    setScrollTo(taskParam);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskParam, located]);
  useEffect(() => {
    if (!scrollTo) return;
    const el = rowRefs.current[scrollTo];
    if (!el) return;
    el.scrollIntoView?.({ block: 'nearest' });
    setScrollTo('');
  }, [scrollTo, shown]);
  const openHidden = !!holder && holder.status === 'queued' && !rows.some((r) => r.label === holder.label)
    && ((holder.project_slug ?? '') === folder.slug || !folders.some((f) => f.slug === (holder.project_slug ?? '')));
  const clearFilters = () => {
    setParams((p) => { p.delete('q'); p.delete('category'); p.delete('type'); p.delete('page'); }, true);
  };
  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const labels = shown.map((r) => r.label);
    const at = labels.indexOf(selectedLabel);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const focused = labels.findIndex((l) => rowRefs.current[l] === document.activeElement);
      const from = focused >= 0 ? focused : at;
      const to = Math.max(0, Math.min(labels.length - 1, from + (e.key === 'ArrowDown' ? 1 : -1)));
      if (labels[to] === undefined) return;
      select(labels[to], true);
      rowRefs.current[labels[to]]?.focus();
    } else if (e.key === 'Enter') {
      const focused = labels.find((l) => rowRefs.current[l] === document.activeElement);
      if (focused && focused === selectedLabel && readerOpen) { e.preventDefault(); paneRef.current?.focus(); }
    } else if (e.key === 'Escape' && selectedLabel) {
      clearSelection();
    }
  };

  const reorderable = isNone && !sort && isDesktop && reorderWired.wired && filter === 'All' && categoryFilter.selected.size === 0 && !query.trim();
  const onListDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!dragLabel) return;
    e.preventDefault();
    const cards = Array.from(e.currentTarget.querySelectorAll('[data-brow]'));
    let idx = cards.length;
    for (let i = 0; i < cards.length; i++) {
      const box = (cards[i] as HTMLElement).getBoundingClientRect();
      if (e.clientY < box.top + box.height / 2) { idx = i; break; }
    }
    setInsertAt(idx);
  };

  // ---- panes ------------------------------------------------------------
  const foldersNav = (
    <div className="h-full min-h-0 overflow-y-auto p-md">
      <SideList aria-label="Folders" ruled selected={folder.key}
                onSelect={pickFolder} hideEmpty
                items={folders.map((f) => ({
                  key: f.key, label: f.name, count: f.count,
                  badge: f.voice ? <StatusDot color="listening" label="active project" /> : undefined,
                }))} />
    </div>
  );

  // The toolbar is three things: one search box, one Filter button (project,
  // type, category, order) and Run next. The type and category filters live in
  // the URL; the project is the folder.
  const categoryList = useCategories();
  const setQueryParam = (key: string, value: string) => setParams((p) => {
    if (value) p.set(key, value); else p.delete(key);
    p.delete('page');
  }, true);
  const filterGroups: FilterGroup[] = [
    // always "set" at the folder you are in, so the button counts only real filters
    { kind: 'single', id: 'project', label: 'Project', off: folder.key, value: folder.key,
      options: folders.map((f) => ({ value: f.key, label: `${f.name} · ${f.count}` })), onChange: pickFolder },
    { kind: 'single', id: 'type', label: 'Type', off: '', value: typeParam ?? '',
      options: [{ value: '', label: 'All' }, { value: 'agent', label: 'Agent tasks' }, { value: 'reminders', label: 'Reminders' }],
      onChange: (v) => setQueryParam('type', v) },
    { kind: 'multi', id: 'category', label: 'Category',
      options: Array.from(new Set([...categoryList, UNTAGGED, ...categoryFilter.selected]))
        .map((c) => ({ value: c, label: c === UNTAGGED ? 'No category' : c })),
      selected: categoryFilter.selected, onToggle: categoryFilter.toggle },
    { kind: 'single', id: 'order', label: 'Order', off: DEFAULT_SORT, value: sort ?? DEFAULT_SORT,
      options: SORT_OPTIONS.map((o) => ({ value: o, label: SORT_LABEL[o] })),
      onChange: (v) => {
        const next = parseSort(v);
        if (!next) {
          // Folder order: forget the choice, so each folder shows its own order again
          clearSort();
          setParams((p) => { p.delete('sort'); p.delete('page'); }, true);
          return;
        }
        saveSort(next);
        setParams((p) => { p.set('sort', next); p.delete('page'); }, true);
      } },
  ];
  // chips for what narrows the list; the folder and the order are not filters
  const chipGroups = filterGroups.filter((g) => g.id === 'type' || g.id === 'category');

  const hiddenNote = openHidden && (
    <p className="flex flex-wrap items-baseline gap-sm text-body text-fg-muted">
      The open item is hidden by the filters.
      <button type="button" onClick={clearFilters} className="text-accent underline underline-offset-4">Clear filters</button>
    </p>
  );

  const empty = rows.length === 0 && (
    // (New task is the header's, one button for the folder)
    <EmptyLine>{nothing
      ? (query.trim() ? `Nothing in the backlog matches “${query.trim()}”.` : 'Nothing queued.')
      : query.trim()
        ? `Nothing in ${folder.name} matches “${query.trim()}”.`
        : categoryFilter.selected.size > 0 ? `Nothing in ${folder.name} matches that category.` : `No ${filter.toLowerCase()} in ${folder.name}.`}</EmptyLine>
  );

  const runNextBlocked = !nextRec || !nextCanRun || !!nextReason;
  const toolbar = (
    <div className={`flex flex-col gap-sm ${readerOpen ? 'max-md:hidden' : ''}`}>
      <div data-testid="backlog-toolbar" className="flex flex-wrap items-center gap-md">
        <div className="relative flex w-full items-center md:w-72">
          <SearchField aria-label="Search backlog" placeholder="Search" value={query}
                     leading={<Search aria-hidden size={ICON.control} strokeWidth={1.5} />}
                     onChange={(e) => setQueryParam('q', e.target.value)}
                     className="pr-2xl" />
          {query && (
            <IconButton variant="ghost" size="compact" label="clear search" className="absolute"
                        style={{ right: 'var(--space-3xs)' }}
                        onClick={() => setQueryParam('q', '')}>
              <X aria-hidden size={ICON.micro} strokeWidth={1.5} />
            </IconButton>
          )}
        </div>
        <TasksFilter groups={filterGroups} />
        <span className="ml-auto shrink-0" title={nextReason || (nextRec ? `Next: ${plainTitle(nextRec.title || nextRec.label)}` : undefined)}>
          <Button variant="primary" size="compact" disabled={runNextBlocked}
                  onClick={() => nextRec && run(nextRec.label)}>
            <span className="flex items-center gap-xs">
              <Play aria-hidden size={ICON.micro} strokeWidth={1.5} />
              Run next
            </span>
          </Button>
        </span>
      </div>
      <FilterChips groups={chipGroups} />
      {project && (
        <p className="flex flex-wrap items-baseline gap-x-sm text-body text-fg-muted">
          <span>{folder.name} · {progress}</span>
          <Link to={`/work/projects/${encodeURIComponent(project.slug)}`}
                className="text-fg underline underline-offset-4">Open project ›</Link>
        </p>
      )}
      {hiddenNote}
    </div>
  );

  const listCard = (
    <Card size="compact" as="section" aria-label={`${folder.name} items`}
          className="flex min-h-0 flex-col md:h-full">
      {rows.length > 0 && (
        <div role="list" aria-label={`${folder.name} items`}
             className="flex flex-col md:min-h-0 md:flex-1 md:overflow-y-auto"
             onKeyDown={onListKey} onDragOver={onListDragOver}
             onDrop={(e) => {
               if (!dragLabel) return;
               e.preventDefault();
               reorderWithin(shown, dragLabel, insertAt < 0 ? shown.length : insertAt, headed);
               setDragLabel(''); setInsertAt(-1);
             }}>
          {(sectioned
            ? sections.map((g) => ({ key: g.key, heading: g.heading, section: true, rows: g.rows }))
            : (headed ? bands.map((b) => ({ key: b.priority, heading: b.heading, section: false, rows: b.rows }))
                      : [{ key: 'all', heading: null as string | null, section: false, rows: shown }])
          ).map((band, bandAt) => (
            <div key={band.key} role="none">
              {band.section && band.heading && (
                <div role="none" data-section-heading="" className={`flex items-baseline gap-sm px-md pb-2xs ${bandAt === 0 ? 'pt-2xs' : 'pt-lg'}`}>
                  <span className="min-w-0 truncate text-body font-medium text-fg">{band.heading}</span>
                  <span className="ml-auto shrink-0 text-body text-fg-faint">{leftIn(band.heading)} left</span>
                </div>
              )}
              {!band.section && band.heading && (
                <div role="none" data-band-heading="" className={`px-md pb-3xs text-label uppercase text-fg-faint ${bandAt === 0 ? 'pt-2xs' : 'pt-md'}`}>{band.heading}</div>
              )}
              {band.rows.map((r) => {
                const i = shown.indexOf(r);
                return (
                  <div key={r.label}>
                    {dragLabel && insertAt === i && <div className="h-0.5 rounded-pill" style={{ background: 'var(--listening)' }} />}
                    <Row r={r} selected={r.label === selectedLabel} phone={!isDesktop}
                         draggable={reorderable} showPriority={!headed} numbered={sectioned}
                         rowRef={(el) => { rowRefs.current[r.label] = el; }}
                         onSelect={() => select(r.label)}
                         onRun={() => run(r.label)}
                         onMove={isNone ? (d) => moveWithin(shown, r.label, d, headed) : undefined}
                         onDragStart={(e) => { setDragLabel(r.label); e.dataTransfer.effectAllowed = 'move'; }} />
                    <Divider placement="row" />
                  </div>
                );
              })}
            </div>
          ))}
          {dragLabel && insertAt >= shown.length && <div className="h-0.5 rounded-pill" style={{ background: 'var(--listening)' }} />}
        </div>
      )}
      {empty}
      <Pagination page={page} pageSize={size} total={rows.length}
                  onPage={(n) => setParams((p) => { if (n === 1) p.delete('page'); else p.set('page', String(n)); }, true)}
                  onPageSize={(n) => setParams((p) => {
                    p.delete('page');
                    if (n === DEFAULT_SIZE) p.delete('size'); else p.set('size', String(n));
                  }, true)} />
    </Card>
  );

  const reader = (
    <div ref={paneRef} tabIndex={-1} aria-label="Task detail" className="flex h-full min-h-0 flex-col outline-none">
      {openTask
        ? <TaskDetail r={openTask} onClose={clearSelection} onOpenLog={onOpenLog} onRun={run} />
        : <LoadingLine className="p-lg">Loading task…</LoadingLine>}
    </div>
  );

  const content = (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-sm px-lg pt-md max-md:overflow-y-auto" style={{ flexBasis: 0 }}>
      {toolbar}
      <SplitView className="max-md:shrink-0 md:min-h-0 md:flex-1 md:pb-lg"
                 open={readerOpen} onClose={clearSelection} label="task"
                 title={openTask ? plainTitle(openTask.title || openTask.label) : ''}
                 list={listCard} reader={reader} />
    </div>
  );

  return (
    <div className="flex h-full min-h-0 flex-1">
      {isDesktop ? (
        <NavSplit surface="backlog folders" nav={foldersNav} defaultWidth={220}>
          {content}
        </NavSplit>
      ) : content}
      {confirm}
      <CreateTaskDialog open={creating} onClose={() => onCreatingChange(false)}
        project={project ? {
          slug: project.slug, name: project.name || project.slug,
          lines: (project.tasks.rows ?? []).filter((r) => !r.done && !r.board && r.task_line_id),
        } : undefined} />
    </div>
  );
}
