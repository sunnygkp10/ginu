/**
 * The Home task popup on a scoped phone (on-demand remote design §3.3): a
 * task that neither `agents` nor `agents_live` holds is one `agent.record`,
 * with a loader while it is on the way, a Retry when it fails, and a toast
 * (not an empty popup) for a label that does not exist.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useAgents, useAgentsLive, useConversation, useSession } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const query = vi.fn();
vi.mock('../../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../../connection/connection')>()),
  connection: { act: vi.fn(), query: (...a: unknown[]) => query(...a) },
}));

const { HomeScreen } = await import('./HomeScreen');

const BASE_SESSION = useSession.getState().data;
const BASE_CONVERSATION = useConversation.getState().data;

const rec = (label: string, status = 'queued'): AgentRecord => ({
  label, status, task: `task text of ${label}`, result: '', tail: [], title: label,
  session_id: '', schema_version: 1, pid: 0, base_branch: '', base_commit: '',
  branch: '', head_commit: '', dirty_files: 0, commits: 0, harvest_note: '',
  transcript_path: '', worktree_path: '', spawned_at: 0, updated_at: 0,
  blocked_since: 0, question: '', dependents: 0, irreversible_pending: false,
  summary: '', tool_uses: 0, model: '', role: 'worker', narrate: false,
}) as AgentRecord;

function wire(queries: string[], live: Record<string, AgentRecord> = {}) {
  act(() => {
    useSession.getState().apply({ ...BASE_SESSION, landing: false }, 1);
    useConversation.getState().apply(BASE_CONVERSATION, 1);
    useAgentsLive.getState().apply({ agents: live }, 1);
    useWiredStore.getState().setFromHello(
      { conversation: 1, session: 1, agents_live: 1 }, [], [], undefined, queries, ['scoped']);
  });
}

beforeEach(() => {
  useWiredStore.setState({
    ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null,
    server: null, features: new Set(),
  });
  query.mockReset();
  queryClient.clear();
  useLive.setState({ conn: 'live', toasts: [] });
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, -1);
});

describe('Home ?task= on a scoped phone', () => {
  test('a task no slice holds is fetched with agent.record, behind a loader', async () => {
    let resolve!: (v: unknown) => void;
    query.mockReturnValue(new Promise((r) => { resolve = r; }));
    render(<MemoryRouter initialEntries={['/?task=old']}><HomeScreen /></MemoryRouter>);
    wire(['agent.record']);
    expect(await screen.findByRole('status', { name: 'Loading task' })).toBeInTheDocument();
    expect(query).toHaveBeenCalledWith('agent.record', { label: 'old' });
    await act(async () => resolve(rec('old')));
    expect(await screen.findByText('task text of old')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Loading task' })).not.toBeInTheDocument();
  });

  test('a task the live projection holds is never fetched', () => {
    render(<MemoryRouter initialEntries={['/?task=lane']}><HomeScreen /></MemoryRouter>);
    wire(['agent.record'], { lane: rec('lane', 'running') });
    expect(screen.getByText('task text of lane')).toBeInTheDocument();
    expect(query).not.toHaveBeenCalled();
  });

  test('a failed fetch offers Retry', async () => {
    query.mockRejectedValueOnce(Object.assign(new Error('x'), { code: 'invalid' }));
    render(<MemoryRouter initialEntries={['/?task=old']}><HomeScreen /></MemoryRouter>);
    wire(['agent.record']);
    const retry = await screen.findByText('Retry', {}, { timeout: 3000 });
    query.mockResolvedValueOnce(rec('old'));
    fireEvent.click(retry);
    expect(await screen.findByText('task text of old')).toBeInTheDocument();
  });

  test('an unknown label says so and closes, rather than leaving an empty popup', async () => {
    query.mockRejectedValueOnce(Object.assign(new Error('no such agent'), { code: 'not_found' }));
    render(<MemoryRouter initialEntries={['/?task=ghost']}><HomeScreen /></MemoryRouter>);
    wire(['agent.record']);
    await waitFor(() => expect(useLive.getState().toasts.some((t) => /ghost/.test(t.text))).toBe(true));
  });

  test('a backend without agent.record asks nothing', () => {
    render(<MemoryRouter initialEntries={['/?task=old']}><HomeScreen /></MemoryRouter>);
    wire([]);
    expect(query).not.toHaveBeenCalled();
  });
});
