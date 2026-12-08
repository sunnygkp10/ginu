/**
 * The tasks board, paged (on-demand remote design T19, §1.6).
 *
 * A scoped phone does not hold the whole `agents` slice (1.5 MB), so its
 * board asks the server one page of one lane at a time — `tasks.page`,
 * slim rows of a few hundred bytes — and pulls the next page as the person
 * scrolls. Counts, the "N new" figure and the project filter's options come
 * back with every page, so the lane heads stay true while only a screenful
 * is loaded.
 *
 * It is on only when the link is scoped AND the server serves `tasks.page`;
 * otherwise `paged` is false and the board reads the `agents` slice exactly
 * as it always did. A page refetches (all loaded pages, in order) when the
 * always-on `agents_live`/`agents_news` projections move, after any `task_*`
 * act, and on a slow backstop interval — a queued task is in none of the
 * projections, and a stale board that says nothing is the failure to avoid.
 */

import { useInfiniteQuery } from '@tanstack/react-query';
import type { AgentRecord } from 'vori-types';
import { connection } from '../../connection/connection';
import { queryClient } from '../../connection/query';
import { useScoped } from '../../store/projections';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

export type BoardLane = 'queued' | 'running' | 'blocked' | 'done';
export const BOARD_LANES: BoardLane[] = ['queued', 'running', 'blocked', 'done'];

export const BOARD_PAGE_SIZE = 25;
/** the Done lane's rolling window — shared.tsx's DONE_WINDOW_S */
export const BOARD_DONE_WINDOW_S = 24 * 3600;
const BACKSTOP_MS = 30_000;

export interface TasksPage {
  rows: AgentRecord[];
  page: number;
  size: number;
  total: number;
  counts: Record<BoardLane | 'next_up', number>;
  new: number;
  projects: string[];
}

export interface LaneState {
  rows: AgentRecord[];
  /** more pages exist beyond what is loaded */
  hasMore: boolean;
  /** the next page is on its way */
  loadingMore: boolean;
  /** the first page is on its way */
  loading: boolean;
  /** the last fetch failed */
  error: boolean;
  loadMore: () => void;
  retry: () => void;
}

export interface BoardPages {
  /** this board is page-driven (scoped link, `tasks.page` served) */
  paged: boolean;
  lanes: Record<BoardLane, LaneState>;
  /** header numbers from the server, under the project/workflow filter */
  counts: Record<BoardLane | 'next_up', number> | null;
  newCount: number;
  projects: string[];
  /** every lane's first page has arrived */
  ready: boolean;
  refreshing: boolean;
  refresh: () => void;
}

function useLane(lane: BoardLane, enabled: boolean, project: string, workflow: boolean, category: string) {
  const live = useLive((s) => s.conn === 'live');
  const filter: Record<string, unknown> = { lane, window_s: BOARD_DONE_WINDOW_S };
  if (project) filter.project = project;
  if (workflow) filter.workflow = true;
  if (category) filter.category = category;
  // Next up is derived on the server: each active project's Run-next task plus
  // loose tasks due this week (`WorkerPool.tasks_page` `next_up`)
  if (lane === 'queued') filter.next_up = true;
  return useInfiniteQuery<TasksPage>({
    queryKey: ['tasks.page', { size: BOARD_PAGE_SIZE, filter }],
    queryFn: ({ pageParam }) => connection.query<TasksPage>(
      'tasks.page', { page: pageParam as number, size: BOARD_PAGE_SIZE, filter }),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.rows.length > 0 && (last.page + 1) * last.size < last.total
      ? last.page + 1 : undefined),
    enabled: enabled && live,
    staleTime: 10_000,
    refetchInterval: enabled ? BACKSTOP_MS : false,
  }, queryClient);
}

/** Is this board page-driven? A scoped link to a server that serves `tasks.page`. */
export function useBoardIsPaged(): boolean {
  const scoped = useScoped();
  const served = useWiredStore((s) => s.queries?.has('tasks.page') ?? false);
  return scoped && served;
}

export function useBoardPages(project: string, workflow: boolean, category = ''): BoardPages {
  const paged = useBoardIsPaged();
  const q = {
    queued: useLane('queued', paged, project, workflow, category),
    running: useLane('running', paged, project, workflow, category),
    blocked: useLane('blocked', paged, project, workflow, category),
    done: useLane('done', paged, project, workflow, category),
  };
  const lane = (l: BoardLane): LaneState => {
    const r = q[l];
    return {
      rows: r.data?.pages.flatMap((p) => p.rows) ?? [],
      hasMore: !!r.hasNextPage,
      loadingMore: r.isFetchingNextPage,
      loading: r.isPending && !r.isError,
      error: r.isError,
      loadMore: () => { if (r.hasNextPage && !r.isFetchingNextPage) void r.fetchNextPage(); },
      retry: () => { void (r.isError && r.data ? r.fetchNextPage() : r.refetch()); },
    };
  };
  const lanes = { queued: lane('queued'), running: lane('running'), blocked: lane('blocked'), done: lane('done') };
  // every response carries the same header numbers; the freshest one speaks
  const heads = BOARD_LANES
    .map((l) => q[l].data?.pages[0])
    .filter((p): p is TasksPage => !!p);
  const head = heads[0] ?? null;
  return {
    paged,
    lanes,
    counts: head?.counts ?? null,
    newCount: head?.new ?? 0,
    projects: head?.projects ?? [],
    ready: BOARD_LANES.every((l) => !q[l].isPending || q[l].isError),
    refreshing: BOARD_LANES.some((l) => q[l].isFetching && !q[l].isFetchingNextPage),
    refresh: () => { for (const l of BOARD_LANES) void q[l].refetch(); },
  };
}
