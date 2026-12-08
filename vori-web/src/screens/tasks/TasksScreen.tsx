/**
 * Tasks: one screen, three tabs (tasks-board design). **Board** is four lanes —
 * Next up · Running · Blocked · Done. Next up is derived, not kept
 * (`nextUp.ts`): each active project's Run-next task, plus loose tasks due
 * within a week. Running and Blocked reflect runtime state and never contradict
 * the process; Done holds agent runs that closed in the last 24 hours
 * (`inFinishedWindow`, the same rule the server applies). Each lane head shows
 * its name and ONE number: the cards in that lane. **New task** (a dialog) is
 * the one way to file work from the board; ▶ on a card asks Ginu for a project
 * task (`runTask.tsx`). Nothing drags: order is derived, and reorder lives in
 * Backlog › No project.
 *
 * **Backlog** (`screens/backlog/BacklogScreen.tsx`) is every queued record, by
 * folder. **History** (`HistoryView.tsx`) is every closed record. `?tab=`
 * switches; `/backlog` is a redirect here. Panels stay mounted once opened so a
 * switch never loses state.
 *
 * ONE detail serves every tab: `?task=<label>` opens `DetailPopup` (slice →
 * `agent.record` → archive, `useTaskResolver`), so a link from Home, the bell,
 * search or a project's Work page opens the same dialog wherever it lands.
 * Finished ≠ acknowledged: a closed card carries a dot and an ok-tinted border
 * until its detail is opened (which writes seen_at); unseen sorts first.
 * Phone: stacked Blocked · Running · Next up · Done, Done behind `Done · N`,
 * the detail a full-screen sheet.
 *
 * `screens/tasks/shared.tsx` holds what the tabs read the same way: the lane
 * classifier, the project resolver and the delete modal.
 */

import { Page } from '../../components/Page';
import { CatchingUp, Spinner } from '../../components/Loaders';
import { useTaskResolver } from '../../store/useTaskResolver';
import { TaskFetchStatus, useCloseUnknownTask } from '../../components/TaskFetchStatus';
import { useLiveAgents } from '../../store/projections';
import { BOARD_LANES, useBoardIsPaged, useBoardPages } from './useBoardPages';
import { LaneMore } from './LaneMore';
import { useMemo, useRef, useState } from 'react';
import { useAction } from '../../keys/useAction';
import { useSearchParams } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { useIsDesktop } from '../../app/useBreakpoint';
import { CheckCheck } from 'lucide-react';
import { Button } from '../../components/Button';
import { ICON } from '../../components/icons';
import { connection } from '../../connection/connection';
import { NotWired } from '../../components/NotWired';
import { SurfaceSkeleton } from '../../components/SurfaceSkeleton';
import { Segmented } from '../../components/Segmented';
import { IdeBoardGroup, isIdeTab } from '../../ide/IdeBoardGroup';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useAgents, useProjects, useReceived } from '../../store/slices';
import { useOverlay } from '../../store/overlays';
import { useWired } from '../../store/wired';
import { TaskCard } from './TaskCard';
import { DetailPopup } from './DetailPopup';
import { useRunTask } from './runTask';
import { CreateTaskDialog } from './CreateTaskDialog';
import { nextUpRecords } from './nextUp';
import { BacklogScreen } from '../backlog/BacklogScreen';
import { HistoryView, STATUS_FILTERS } from './HistoryView';
import { Divider } from '../../components/Divider';
import { FilterChips, TasksFilter, type FilterGroup } from './TasksFilter';
import { UNTAGGED, useCategories, useCategoryFilter } from './category';
import {
  ConfirmDeleteTaskModal,
  inFinishedWindow, lane, needsReview, parseProjectFilter, queueSort,
  serializeProjectFilter, unseen, useExecutorOptions,
} from './shared';
import type { Lane } from './shared';

export {
  ConfirmDeleteTaskModal, DetailPopup,
  inFinishedWindow, lane, parseProjectFilter, queueSort,
  serializeProjectFilter, unseen, useExecutorOptions,
};
export type { Lane };

/** the board's columns: the four lanes, with Review split out of Done — the
 *  finished work that is waiting for you is not filed under the word that says
 *  nothing is */
type Column = Lane | 'review';
const LANES: Array<{ lane: Column; head: string }> = [
  { lane: 'queued', head: 'Next up' },
  { lane: 'running', head: 'Running' },
  { lane: 'blocked', head: 'Blocked' },
  { lane: 'review', head: 'Review' },
  { lane: 'done', head: 'Done' },
];

const NO_AGENTS: Record<string, AgentRecord> = {};

type Tab = 'board' | 'backlog' | 'history';

export function TasksScreen() {
  // the slice ROOT, not a field on a record: today's server always sends
  // the key, but the frontend versions independently of the Python side
  // and `Object.values(undefined)` below would take the whole screen out.
  // The fallback is a shared constant — a fresh `{}` per call would be a
  // new selector result on every store update.
  const sliceAgents = useAgents((s) => s.data.agents ?? NO_AGENTS);
  // A scoped phone's board is paged (`tasks.page`): the registry is not
  // pushed to it, so it reads loaded pages instead of the slice.
  const paged = useBoardIsPaged();
  const sliceWired = useWired({ slices: ['agents'] });
  const seenWired = useWired({ acts: ['task_seen'] });
  const wired = paged ? { ...sliceWired, wired: true } : sliceWired;
  const sliceReceived = useReceived('agents');
  const isDesktop = useIsDesktop();
  const openLog = useOverlay((s) => s.openLog);
  const [searchParams, setSearchParams] = useSearchParams();
  const [doneOpen, setDoneOpen] = useState(false);
  const [creating, setCreating] = useState(false);

  // §3.1: a tab filters one collection; a path segment would collide with
  // a future detail route the same way Agents' `?tab=archive` avoids
  // colliding with `/agents/:label`. T6.1 adds `history` as a third value
  // on the same param, not a fourth mechanism.
  const tabParam = searchParams.get('tab');
  const tab: Tab = tabParam === 'backlog' ? 'backlog' : tabParam === 'history' ? 'history' : 'board';
  const setTab = (t: Tab) => {
    const next = new URLSearchParams(searchParams);
    if (t === 'board') next.delete('tab'); else next.set('tab', t);
    setSearchParams(next);
  };
  // Panels stay mounted-and-hidden so a switch never loses a draft
  // (Segmented's own contract) — but Board's NEXT UP and Backlog's own
  // "No project" group can hold the very same loose records (§3.4: a
  // loose task is always in both places), so eagerly mounting Backlog
  // before it's ever been opened would paint every loose card twice, one
  // of them merely hidden. Mounting it the first time the tab is actually
  // reached, then never unmounting it, gets the same "survives a switch"
  // guarantee without that — a ref because the mount itself must not cost
  // a render. History gets the same lazy-mount-once treatment so its own
  // `history_list` fetch never fires until the tab is actually opened.
  const backlogEverActive = useRef(tab === 'backlog');
  if (tab === 'backlog') backlogEverActive.current = true;
  const historyEverActive = useRef(tab === 'history');
  if (tab === 'history') historyEverActive.current = true;

  // D5: a project filter — `?project=<slug>` from a project page's "open
  // board", `?project=<a>,<b>` from the popover below, and "all" (no
  // param at all) is the way back. Shared across both tabs (§3.1): the
  // same param, so the two never disagree about which project is in view.
  const categoryFilter = useCategoryFilter();
  const categoryList = useCategories();
  const projectFilter = useMemo(
    () => parseProjectFilter(searchParams.get('project')), [searchParams]);
  // THE one place this screen asks a record what project it belongs to:
  // the server-resolved `project_slug` (unified-state §1.2c) — never
  // `project`, which is empty on almost every live record, and never a
  // client-side id-scan (`projectOf`, deleted with this row).
  const filterProjectOf = (r: AgentRecord) => r.project_slug ?? '';
  const setProjects = (slugs: Set<string>) => {
    const next = new URLSearchParams(searchParams);
    const v = serializeProjectFilter(slugs);
    if (v) next.set('project', v); else next.delete('project');
    next.delete('page');   // a changed filter is a different list
    setSearchParams(next);
  };
  const toggleProject = (slug: string) => {
    const next = new Set(projectFilter);
    if (next.has(slug)) next.delete(slug); else next.add(slug);
    setProjects(next);
  };
  // decision 10b: a workflow-spawned task (`source: "workflow:<slug>"`,
  // task 58) is tagged and hidden by default — the board was already too
  // noisy, and nothing is lost, since the tasks stay queryable and still
  // show up in the workflow's own run record either way. `?workflow=1`
  // reveals them, the same URL-param mechanism `project` already uses.
  const showWorkflowTasks = searchParams.get('workflow') === '1';
  const setShowWorkflowTasks = (v: boolean) => {
    const next = new URLSearchParams(searchParams);
    if (v) next.set('workflow', '1'); else next.delete('workflow');
    next.delete('page');
    setSearchParams(next);
  };
  const isWorkflowSpawned = (r: AgentRecord) => (r.source ?? '').startsWith('workflow:');

  // the loaded pages (paged) or the slice (everyone else) — the board below
  // derives its lanes from `agents` either way
  const board = useBoardPages(serializeProjectFilter(projectFilter), showWorkflowTasks, categoryFilter.param);
  const received = paged ? board.ready : sliceReceived;
  const loadedRows = useMemo(() => {
    const out: Record<string, AgentRecord> = {};
    for (const l of BOARD_LANES) for (const r of board.lanes[l].rows) out[r.label] = r;
    return out;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [board.lanes.queued.rows, board.lanes.running.rows, board.lanes.blocked.rows, board.lanes.done.rows]);
  const agents = paged ? loadedRows : sliceAgents;
  const liveAgents = useLiveAgents().agents;
  const { run: runTask, confirm: runConfirm } = useRunTask(agents);
  // the server hides workflow-spawned tasks and says how many only to the
  // slice; a paged board offers the toggle without a count
  const workflowHiddenCount = paged ? 1 : Object.values(agents).filter(isWorkflowSpawned).length;
  // everything the board would show with no project filter — what the
  // filter's own option list is derived from, so the list can only ever
  // offer a project that has a card behind it
  // a VS Code chat tab is not a lane: it has its own group above them
  // (`IdeBoardGroup`) and never counts toward the lanes or their filters
  const onBoard = Object.values(agents)
    .filter((r) => r.kind !== 'ide')
    .filter((r) => showWorkflowTasks || !isWorkflowSpawned(r));
  const records = (projectFilter.size === 0
    ? onBoard
    : onBoard.filter((r) => projectFilter.has(filterProjectOf(r))))
    .filter(categoryFilter.matches);
  // the URL's own slugs are kept in the list even when nothing on the
  // board resolves to them: a filter arriving by link must show a row
  // that can be switched off, not vanish and leave an empty board with
  // no visible cause.
  const projectsOnBoard = Array.from(new Set([
    ...(paged ? board.projects : onBoard.map(filterProjectOf).filter(Boolean)),
    ...projectFilter,
  ])).sort();

  const projectsSlice = useProjects((s) => s.data);
  const byLane = (l: Column): AgentRecord[] => {
    if (l === 'queued') {
      // a paged board's rows ARE the server's `next_up` page, in its order
      if (paged) return board.lanes.queued.rows;
      return nextUpRecords({
        records, agents, projects: projectsSlice?.projects ?? [], activeSlug: projectsSlice?.active ?? '',
      });
    }
    let rows = records.filter((r) => (l === 'review' ? lane(r) === 'done' : lane(r) === l));
    if (l === 'done' || l === 'review') {
      // Review is finished work awaiting you; Done is the rest of it
      rows = rows.filter((r) => needsReview(r) === (l === 'review'));
      // the rolling 24h window — what it excludes is what History serves
      rows = rows.filter((r) => inFinishedWindow(r));
      // unseen first, then newest
      return rows.sort((a, b) =>
        Number(unseen(b)) - Number(unseen(a))
        || (b.updated_at ?? 0) - (a.updated_at ?? 0));
    }
    return rows.sort((a, b) => (b.spawned_at ?? 0) - (a.spawned_at ?? 0));
  };
  // one number per lane head: the cards in that lane. A paged board has not
  // loaded every page, so it reads the server's count for the same filter.
  const laneRows: Record<Column, AgentRecord[]> = {
    queued: byLane('queued'), running: byLane('running'), blocked: byLane('blocked'),
    review: byLane('review'), done: byLane('done'),
  };
  const laneCount = (l: Column) => {
    // the server counts Review and Done as one lane; Review is what is loaded of it
    if (paged && board.counts) {
      if (l === 'review') return laneRows.review.length;
      if (l === 'done') return Math.max(0, board.counts.done - laneRows.review.length);
      return l === 'queued' ? board.counts.next_up : board.counts[l];
    }
    return laneRows[l].length;
  };
  // the tab strip's own counts (§3.1): Board is the live set, running
  // plus blocked; Backlog is every queued record — both under whatever
  // `?project=` currently narrows to.
  const boardCount = paged && board.counts
    ? board.counts.running + board.counts.blocked
    : records.filter((r) => lane(r) === 'running' || lane(r) === 'blocked').length;
  const backlogCount = paged && board.counts
    ? board.counts.queued
    : records.filter((r) => r.status === 'queued').length;

  const openLabel = searchParams.get('task') ?? '';
  // A paged board holds slim rows; the popup and the edit form want the
  // whole record (prompt, result), so each is one `agent.record` — the edit
  // form above all, which must never open on a row missing its prompt.
  // ONE resolver for `?task=` on every tab: slice → agent.record → archive.
  // History no longer has its own (it used to toast and clear the param for
  // any label not on its page, even while hidden behind another tab).
  const { rec: openTask, fetch: openFetch } = useTaskResolver(
    openLabel, openLabel ? agents[openLabel] ?? null : null, paged);
  useCloseUnknownTask(openFetch, !openLabel, openLabel, () => setTask(null));
  const setTask = (label: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (label === null) next.delete('task');
    else next.set('task', label);
    setSearchParams(next);
  };

  // Esc closes the popup — mirrors browser back (the ?-param pattern)
  useAction('overlay.close', () => setTask(null), { enabled: !!searchParams.get('task') });

  // R2: each lane scrolls on its own — a tall Done must never hold Running
  // or Blocked hostage to its height. `scroll` is desktop-only: the phone
  // layout is a single stacked column with its own page scroll already.
  const projectName = (r: AgentRecord) =>
    (projectsSlice?.projects ?? []).find((p) => p.slug === r.project_slug)?.name || r.project_slug || '';
  const laneBody = (l: Column, scroll?: boolean) => {
    const rows = laneRows[l];
    // Review and Done are two views of the server's one done lane
    const feed = board.lanes[l === 'review' ? 'done' : l];
    return (
      <div className={scroll
        ? 'flex min-h-0 flex-1 flex-col gap-sm overflow-y-auto'
        : 'flex min-h-8 flex-col gap-sm'}>
        {rows.map((r) => (
          <TaskCard
            key={r.label}
            r={r}
            phone={!isDesktop}
            projectName={projectName(r)}
            plainExecutor={l === 'review' || l === 'done'}
            onOpen={() => setTask(r.label)}
            onRun={() => runTask(r.label)}
          />
        ))}
        {rows.length === 0 && !(paged && feed.loading) && (
          <span className="text-body text-fg-faint">
            {l === 'queued' ? 'Nothing queued to run.' : '—'}
          </span>
        )}
        {paged && l !== 'review' && <LaneMore state={board.lanes[l]} label={l} />}
        {l === 'queued' && (
          <Button variant="ghost" size="compact" onClick={() => setTab('backlog')} className="self-start">
            Open backlog →
          </Button>
        )}
        {/* every closed record stays one hop away once it ages off this lane */}
        {l === 'done' && (
          <button onClick={() => setTab('history')}
                  className="text-left text-body text-accent-text">
            View all in History →
          </button>
        )}
      </div>
    );
  };

  // one line, name and count only, identical height across all four
  const unseenIn = (l: Column) => laneRows[l].filter(unseen);
  const markAllSeen = (l: Column) => {
    for (const r of unseenIn(l)) connection.act('task_seen', { label: r.label });
  };
  const laneHead = (spec: { lane: Column; head: string }) => {
    const unseenDone = unseenIn(spec.lane);
    const markable = (spec.lane === 'done' || spec.lane === 'review') && unseenDone.length >= 2;
    return (
    <div className="flex min-h-7 shrink-0 flex-col">
      <div className="my-auto flex min-w-0 flex-wrap items-center gap-x-sm">
        <span className={`font-mono text-label font-semibold uppercase text-fg-muted ${markable ? 'shrink-0' : 'min-w-0 flex-1 truncate'}`}>
          {spec.head} · {laneCount(spec.lane)}
        </span>
        {markable && seenWired.wired && (
          <Button variant="ghost" size="compact" className="ml-auto" title="Mark all seen" style={{ minHeight: 0 }} onClick={() => markAllSeen(spec.lane)}>
            {/* icon alone below lg, where the lane is too narrow for the words */}
            <CheckCheck aria-hidden size={ICON.micro} strokeWidth={1.5} className="lg:hidden" />
            <span className="max-lg:sr-only">Mark all seen</span>
          </Button>
        )}
      </div>
      <Divider placement="row" />
    </div>
    );
  };

  if (!wired.wired || !received) {
    return (
      <Page>
        <div className="flex items-center gap-md empty:hidden">
          <Breadcrumb />
          <InfoIcon surface={tab === 'backlog' ? 'backlog' : tab === 'history' ? 'tasks-history' : 'tasks'} />
        </div>
        {wired.wired ? <SurfaceSkeleton label="tasks" rows={5} /> : <NotWired what="tasks" />}
      </Page>
    );
  }

  // phone: stacked groups, BLOCKED first, NEXT UP ahead of DONE (research
  // §5 item 2) — a queue of any length still cannot push RUNNING down
  const phoneOrder: Column[] = ['blocked', 'review', 'running', 'queued', 'done'];

  // One Filter control for all three tabs (TasksFilter): which groups it
  // holds depends on the tab. Project names, never slugs; the URL keeps the
  // slugs. History offers every project there is, since its own page is
  // fetched a page at a time and cannot say which projects it has.
  const nameOfProject = (slug: string) => (projectsSlice?.projects ?? []).find((p) => p.slug === slug)?.name || slug;
  const historyProjects = Array.from(new Set([
    ...(projectsSlice?.projects ?? []).map((p) => p.slug), ...projectFilter,
  ])).sort((a, b) => nameOfProject(a).localeCompare(nameOfProject(b)));
  const projectGroup = (slugs: string[]): FilterGroup => ({
    kind: 'multi', id: 'project', label: 'Project',
    options: slugs.map((slug) => ({ value: slug, label: nameOfProject(slug) })),
    selected: projectFilter, onToggle: toggleProject,
  });
  const categoryGroup: FilterGroup = {
    kind: 'multi', id: 'category', label: 'Category',
    options: Array.from(new Set([...categoryList, UNTAGGED, ...categoryFilter.selected]))
      .map((c) => ({ value: c, label: c === UNTAGGED ? 'No category' : c })),
    selected: categoryFilter.selected, onToggle: categoryFilter.toggle,
  };
  const setQueryParam = (key: string, value: string) => {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(key, value); else next.delete(key);
    next.delete('page');
    setSearchParams(next);
  };
  const filterGroups: FilterGroup[] = tab === 'board'
    ? [
        projectGroup(projectsOnBoard), categoryGroup,
        ...(workflowHiddenCount > 0
          ? [{ kind: 'flag', id: 'workflow', label: 'Include workflow tasks', on: showWorkflowTasks, onChange: setShowWorkflowTasks } as FilterGroup]
          : []),
      ]
    : tab === 'backlog'
      // Backlog draws its own toolbar (search, Filter, Run next) beside its list
      ? []
      : [projectGroup(historyProjects), categoryGroup, {
          kind: 'single', id: 'status', label: 'Status', off: '', value: searchParams.get('status') ?? '',
          options: STATUS_FILTERS, onChange: (v) => setQueryParam('status', v),
        }];

  const newTaskButton = (
    <Button variant="primary" size="compact" onClick={() => setCreating(true)}>New task</Button>
  );

  return (
    <Page>
      <CatchingUp slices={!paged || tab === 'backlog' ? ['agents'] : []} />
      {/* desktop: the trail and the ⓘ share a row above the tabs. A phone has no
          trail, so its ⓘ (only the backlog's, which the top bar does not carry)
          rides the tab row instead of taking a row of its own */}
      <div className="hidden items-center gap-md empty:hidden md:flex">
        <Breadcrumb />
        <InfoIcon surface={tab === 'backlog' ? 'backlog' : tab === 'history' ? 'tasks-history' : 'tasks'} />
        {/* the page's one primary action, in the page header */}
        {isDesktop && <span className="ml-auto flex shrink-0 items-center">{newTaskButton}</span>}
      </div>

      <div className="flex items-center gap-md">
        <div className="min-w-0 flex-1">
          <Segmented
            options={['board', 'backlog', 'history'] as const}
            value={tab}
            onChange={setTab}
            variant="underline"
            tabs={{ id: 'tasks', label: 'Board, backlog and history' }}
            format={(t) => (t === 'board' ? `Board · ${boardCount}`
              : t === 'backlog' ? `Backlog · ${backlogCount}` : 'History')}
          />
        </div>
        <span className="flex shrink-0 items-center empty:hidden md:hidden">
          <InfoIcon surface={tab === 'backlog' ? 'backlog' : tab === 'history' ? 'tasks-history' : 'tasks'} />
        </span>
        {isDesktop && <span className="flex shrink-0 items-center"><TasksFilter groups={filterGroups} /></span>}
      </div>
      {/* a phone has no room beside the tabs: the filter and New task share a row */}
      {!isDesktop && (
        <div className="flex items-center gap-md">
          <TasksFilter groups={filterGroups} />
          <span className="ml-auto flex shrink-0 items-center">{newTaskButton}</span>
        </div>
      )}
      <FilterChips groups={filterGroups} />

      <div
        id="tasks-panel-board" role="tabpanel" aria-labelledby="tasks-tab-board"
        tabIndex={0} hidden={tab !== 'board'}
        className={tab !== 'board' ? 'hidden' : 'flex min-h-0 flex-1 flex-col gap-lg'}
      >
        <IdeBoardGroup records={Object.values(paged ? liveAgents : agents).filter(isIdeTab)} />

        {isDesktop ? (
          <div className="grid min-h-0 flex-1 content-start gap-xl"
               style={{ gridTemplateColumns: 'repeat(5, minmax(0, 1fr))' }}>
            {LANES.map((spec) => (
              <div key={spec.lane} className="flex min-h-0 min-w-0 flex-col gap-md">
                {laneHead(spec)}
                {laneBody(spec.lane, true)}
              </div>
            ))}
          </div>
        ) : (
          <div className="flex min-h-0 flex-1 flex-col gap-xl overflow-y-auto">
            {phoneOrder.map((l) => {
              const spec = LANES.find((s) => s.lane === l)!;
              if (l === 'done' && !doneOpen) {
                return (
                  <div key={l} className="flex flex-col">
                    <Button variant="ghost" size="compact" onClick={() => setDoneOpen(true)} className="self-start">
                      Done · {laneCount('done')}
                      &nbsp;— show
                    </Button>
                    <Divider placement="row" />
                  </div>
                );
              }
              return (
                <div key={l} className="flex flex-col gap-md">
                  {laneHead(spec)}
                  {laneBody(l)}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div
        id="tasks-panel-backlog" role="tabpanel" aria-labelledby="tasks-tab-backlog"
        tabIndex={0} hidden={tab !== 'backlog'}
        className={tab !== 'backlog' ? 'hidden' : 'flex min-h-0 flex-1 flex-col'}
      >
        {backlogEverActive.current && (paged && !sliceReceived
          ? <Spinner label="Loading backlog" />
          : <BacklogScreen openTask={openTask} onOpenLog={openLog}
                         creating={creating && tab === 'backlog'} onCreatingChange={setCreating} />)}
      </div>

      <div
        id="tasks-panel-history" role="tabpanel" aria-labelledby="tasks-tab-history"
        tabIndex={0} hidden={tab !== 'history'}
        className={tab !== 'history' ? 'hidden' : 'flex min-h-0 flex-1 flex-col'}
      >
        {historyEverActive.current && <HistoryView />}
      </div>

      {/* ONE detail popup for both tabs — a `?task=` link from a project's
          Work page (`taskBinding.ts`) opens the same popup whichever tab
          it lands on, instead of the board and the backlog each owning a
          copy that only one of them actually wires up (D5) */}
      {/* on Backlog the item opens in the reader beside the list (a phone: over it) instead */}
      <DetailPopup r={tab === 'backlog' ? null : openTask} onClose={() => setTask(null)} onOpenLog={openLog} />
      <TaskFetchStatus fetch={openFetch} show={!!openLabel && !openTask} />
      {runConfirm}
      <CreateTaskDialog open={creating && tab !== 'backlog'} onClose={() => setCreating(false)} />
    </Page>
  );
}
