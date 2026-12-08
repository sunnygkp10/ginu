/**
 * The phone's Live deck on a scoped link (on-demand remote design §2.4,
 * §3.3): the pane on screen is fed at `focus`, the panes either side at
 * `prefetch`, the rest not at all; records come from `agents_live`; and a
 * finished agent's detail is one `agent.record`, not the registry.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useAgents, useAgentsLive } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { useLive } from '../../store/live';

const query = vi.fn();
const termCalls: Array<[string, string | null]> = [];

vi.mock('../../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../../connection/connection')>()),
  connection: { act: vi.fn(), query: (...a: unknown[]) => query(...a), setView: vi.fn(), setWant: vi.fn() },
}));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => false }));
vi.mock('../../terminal/Term', () => ({ Term: () => <div data-testid="term" /> }));
vi.mock('../../store/useAgentTerm', () => ({
  useAgentTerm: (label: string, prio: string | null) => {
    termCalls.push([label, prio]);
    return { lines: [], offset: 0, epoch: 0, loading: false, updating: false, truncated: false,
             error: null, fallback: false, refresh: () => {}, loadEarlier: () => {} };
  },
}));
// a deck that hands its caller the swipe: one button per pane
vi.mock('../../components/PaneSwipe', () => ({
  PaneSwipe: ({ panes, onActiveChange }: {
    panes: { key: string; content: React.ReactNode }[]; onActiveChange?: (i: number) => void;
  }) => (
    <div>
      {panes.map((p, i) => (
        <div key={p.key}>
          <button onClick={() => onActiveChange?.(i)}>swipe-to-{p.key}</button>
          {p.content}
        </div>
      ))}
    </div>
  ),
}));

const { AgentsScreen } = await import('./AgentsScreen');

const rec = (label: string, o: Partial<AgentRecord> = {}): AgentRecord => ({
  label, status: 'running', task: '', result: '', tail: [], title: label,
  session_id: '', schema_version: 1, pid: 0, base_branch: '', base_commit: '',
  branch: '', head_commit: '', dirty_files: 0, commits: 0, harvest_note: '',
  transcript_path: '', worktree_path: '', spawned_at: 0, updated_at: 0,
  blocked_since: 0, question: '', dependents: 0, irreversible_pending: false,
  summary: '', tool_uses: 0, model: '', role: 'worker', narrate: false, ...o,
}) as AgentRecord;

const five = ['a', 'b', 'c', 'd', 'e'];
const prioOf = (label: string) => [...termCalls].reverse().find(([l]) => l === label)?.[1];

function scopedHello(on: boolean) {
  useWiredStore.setState({
    ready: true, features: new Set(on ? ['scoped'] : []),
    slices: new Set(['agents', 'agents_live']), queries: new Set(['agent.tail', 'agent.record']),
  });
}

function show(path = '/agents') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes><Route path="/agents/:label?" element={<AgentsScreen />} /></Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  termCalls.length = 0;
  query.mockReset();
  queryClient.clear();
  useLive.setState({ conn: 'live', tails: {} });
  useAgents.setState({ data: { agents: {}, scratchpad: {} }, version: -1, gap: false });
  useAgentsLive.setState({ data: { agents: {} }, version: -1, gap: false });
  scopedHello(true);
});

describe('Live deck on a scoped link', () => {
  beforeEach(() => {
    useAgentsLive.setState({
      data: { agents: Object.fromEntries(five.map((l) => [l, rec(l)])) }, version: 4, gap: false,
    });
  });

  test('focus is the first pane; its neighbour prefetches; the rest stay off', () => {
    show();
    expect(prioOf('a')).toBe('focus');
    expect(prioOf('b')).toBe('prefetch');
    expect(prioOf('c')).toBeNull();
    expect(prioOf('e')).toBeNull();
  });

  test('swiping moves focus, and both neighbours prefetch; nothing wraps around', () => {
    show();
    fireEvent.click(screen.getByText('swipe-to-c'));
    expect(['a', 'b', 'c', 'd', 'e'].map(prioOf)).toEqual([null, 'prefetch', 'focus', 'prefetch', null]);
    fireEvent.click(screen.getByText('swipe-to-e'));
    expect(['a', 'b', 'c', 'd', 'e'].map(prioOf)).toEqual([null, null, null, 'prefetch', 'focus']);
  });

  test('the deck lists agents_live records, not the full slice', () => {
    useAgents.setState({ data: { agents: { zzz: rec('zzz') }, scratchpad: {} }, version: 2 });
    show();
    expect(screen.getByText(/Live · 5/)).toBeTruthy();
  });
});

describe('without scoping nothing moves', () => {
  test('an unscoped link reads the full agents slice', () => {
    scopedHello(false);
    useAgents.setState({ data: { agents: { x: rec('x'), y: rec('y') }, scratchpad: {} }, version: 3 });
    useAgentsLive.setState({ data: { agents: { z: rec('z') } }, version: 3 });
    show();
    expect(screen.getByText(/Live · 2/)).toBeTruthy();
  });
});

describe('finished agent detail on a scoped link', () => {
  test('is one agent.record, with a loader first', async () => {
    useAgentsLive.setState({ data: { agents: {} }, version: 4, gap: false });
    let resolve!: (v: unknown) => void;
    query.mockReturnValue(new Promise((r) => { resolve = r; }));
    show('/agents/old-one');
    expect(await screen.findByRole('status', { name: 'Loading agent' })).toBeTruthy();
    expect(query).toHaveBeenCalledWith('agent.record', { label: 'old-one' });
    await act(async () => resolve(rec('old-one', { status: 'finished', summary: 'did the thing' })));
    await waitFor(() => expect(screen.getByText(/did the thing/)).toBeTruthy());
  });

  test('a failed fetch offers a retry, never a dead end', async () => {
    useAgentsLive.setState({ data: { agents: {} }, version: 4, gap: false });
    query.mockRejectedValueOnce(Object.assign(new Error('x'), { code: 'invalid' }));
    show('/agents/old-one');
    const retry = await screen.findByText('retry', {}, { timeout: 3000 });
    query.mockResolvedValueOnce(rec('old-one', { status: 'finished', summary: 'second try' }));
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getByText(/second try/)).toBeTruthy());
  });
});
