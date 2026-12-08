/**
 * The paged tasks board on a scoped phone (design T19, §1.6): the first
 * screen loads through `tasks.page`, lanes page on scroll behind a loader
 * (or a button), a failed page offers Retry, and a server without the query
 * leaves the board reading the `agents` slice exactly as before.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useAgents, useAgentsLive } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const query = vi.fn();
vi.mock('../../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../../connection/connection')>()),
  connection: { act: vi.fn(), query: (...a: unknown[]) => query(...a) },
}));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => false }));

const { TasksScreen } = await import('./TasksScreen');

const row = (label: string, status: string, o: Partial<AgentRecord> = {}): AgentRecord => ({
  label, title: `title ${label}`, status, executor: 'assistant', priority: 'normal',
  project_slug: '', spawned_at: 100, updated_at: 100, ...o,
}) as AgentRecord;

const COUNTS = { queued: 0, running: 30, blocked: 0, done: 0, next_up: 0 };
const many = (n: number, from = 0) =>
  Array.from({ length: n }, (_, i) => row(`run-${from + i}`, 'running'));

/** a tasks.page that serves `running` from `all`, in pages of the size asked */
function serve(all: AgentRecord[], extra: Partial<Record<string, AgentRecord[]>> = {}) {
  query.mockImplementation(async (name: string, p: { page: number; size: number; filter: { lane: string } }) => {
    if (name === 'agent.record') return row(p as never, 'queued');
    const lane = p.filter.lane;
    const rows = lane === 'running' ? all : extra[lane] ?? [];
    const counts = { ...COUNTS, running: all.length, ...(extra.queued ? { queued: extra.queued.length, next_up: extra.queued.length } : {}),
      ...(extra.done ? { done: extra.done.length } : {}) };
    return { rows: rows.slice(p.page * p.size, p.page * p.size + p.size), page: p.page, size: p.size,
             total: rows.length, counts, new: 2, projects: ['alpha', 'beta'] };
  });
}

function hello(scoped: boolean, queries = ['tasks.page', 'agent.record']) {
  useWiredStore.setState({
    ready: true, features: new Set(scoped ? ['scoped'] : []),
    slices: new Set(['agents', 'agents_live']), queries: new Set(queries), acts: null,
  });
}
const show = (path = '/tasks') => render(<MemoryRouter initialEntries={[path]}><TasksScreen /></MemoryRouter>);
const callsFor = (lane: string) => query.mock.calls.filter(([n, p]) => n === 'tasks.page' && p.filter.lane === lane);

beforeEach(() => {
  query.mockReset();
  queryClient.clear();
  useLive.setState({ conn: 'live' } as never);
  act(() => {
    useAgents.getState().apply({ agents: {}, scratchpad: {} }, -1);
    useAgentsLive.getState().apply({ agents: {} }, 1);
  });
  hello(true);
});

describe('paged board', () => {
  test('the first screen comes from tasks.page, one query per lane, with the agents slice never held', async () => {
    serve(many(30));
    show();
    expect(await screen.findByText('title run-0')).toBeInTheDocument();
    for (const lane of ['queued', 'running', 'blocked', 'done']) expect(callsFor(lane).length).toBeGreaterThan(0);
    expect(callsFor('running')[0][1]).toMatchObject({ page: 0, size: 25, filter: { lane: 'running', window_s: 86400 } });
    // Next up is the server's derived set, not the old no-project queue
    expect(callsFor('queued')[0][1].filter.next_up).toBe(true);
    expect(callsFor('queued')[0][1].filter.unbound).toBeUndefined();
    // lane heads speak the server's count, not the 25 rows in hand
    expect(screen.getByText('Running · 30')).toBeInTheDocument();
    expect(screen.queryByText('title run-25')).toBeNull();
  });

  test('load more fetches the next page behind a loader, and every row ends up reachable', async () => {
    serve(many(30));
    show();
    await screen.findByText('title run-0');
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    const served = query.getMockImplementation()!;
    query.mockImplementation(async (name: string, p: { page: number }) => {
      if (name === 'tasks.page' && p.page === 1) await gate;
      return served(name, p);
    });
    fireEvent.click(await screen.findByRole('button', { name: 'load more' }));
    expect(await screen.findByRole('status', { name: 'Loading more running' })).toBeInTheDocument();
    await act(async () => release());
    expect(await screen.findByText('title run-29')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'load more' })).toBeNull();
    expect(callsFor('running').some(([, p]) => p.page === 1)).toBe(true);
  });

  test('reaching the foot of a lane loads the next page on its own', async () => {
    const observers: Array<(e: IntersectionObserverEntry[]) => void> = [];
    vi.stubGlobal('IntersectionObserver', class {
      constructor(cb: (e: IntersectionObserverEntry[]) => void) { observers.push(cb); }
      observe() {} disconnect() {} unobserve() {}
    });
    serve(many(30));
    show();
    await screen.findByText('title run-0');
    await waitFor(() => expect(observers.length).toBeGreaterThan(0));
    act(() => observers.forEach((cb) => cb([{ isIntersecting: true } as IntersectionObserverEntry])));
    expect(await screen.findByText('title run-29')).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  test('a failed page says so and Retry carries on from where it stopped', async () => {
    serve(many(30));
    show();
    await screen.findByText('title run-0');
    const served = query.getMockImplementation()!;
    query.mockImplementationOnce(async () => { throw Object.assign(new Error('x'), { code: 'timeout' }); });
    fireEvent.click(await screen.findByRole('button', { name: 'load more' }));
    const retry = await screen.findByRole('button', { name: 'Retry' }, { timeout: 3000 });
    expect(screen.getByText('title run-0')).toBeInTheDocument();         // what was loaded stays
    query.mockImplementation(served);
    fireEvent.click(retry);
    expect(await screen.findByText('title run-29')).toBeInTheDocument();
  });

  test('the project filter is applied by the server, before paging', async () => {
    serve(many(3).map((r) => ({ ...r, project_slug: 'alpha' })));
    show('/tasks?project=alpha');
    await screen.findByText('title run-0');
    expect(callsFor('running')[0][1].filter).toMatchObject({ project: 'alpha' });
  });

  test('a lane that is empty says so instead of loading forever', async () => {
    serve(many(1));
    show();
    await screen.findByText('title run-0');
    const blocked = screen.getByText(/Blocked · /).closest('div')!.parentElement!.parentElement!;
    await waitFor(() => expect(within(blocked).getByText('—')).toBeInTheDocument());
  });

  test('a tapped card opens from agent.record, with the full record', async () => {
    serve(many(1));
    query.mockImplementation(async (name: string, p: { label?: string; page: number; size: number; filter: { lane: string } }) => {
      if (name === 'agent.record') return row(p.label!, 'running', { task: 'the whole prompt text' });
      return { rows: p.filter.lane === 'running' ? many(1) : [], page: 0, size: 25,
               total: p.filter.lane === 'running' ? 1 : 0, counts: { ...COUNTS, running: 1 }, new: 0, projects: [] };
    });
    show('/tasks?task=run-0');
    expect(await screen.findByText('the whole prompt text')).toBeInTheDocument();
    expect(query).toHaveBeenCalledWith('agent.record', { label: 'run-0' });
  });
});

describe('without scoping or without tasks.page the board is unchanged', () => {
  test('a link that is not scoped reads the agents slice and never asks tasks.page', () => {
    hello(false);
    act(() => { useAgents.getState().apply({ agents: { a: row('a', 'running') }, scratchpad: {} }, 2); });
    show();
    expect(screen.getByText('title a')).toBeInTheDocument();
    expect(query).not.toHaveBeenCalled();
  });

  test('a scoped link to a server without tasks.page falls back to the slice', () => {
    hello(true, []);
    act(() => { useAgents.getState().apply({ agents: { a: row('a', 'running') }, scratchpad: {} }, 2); });
    show();
    expect(screen.getByText('title a')).toBeInTheDocument();
    expect(query).not.toHaveBeenCalled();
  });
});
