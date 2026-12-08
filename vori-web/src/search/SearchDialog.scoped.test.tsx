/**
 * Global search on a scoped phone (design T16): the full `agents` slice and
 * `projects` are not pushed, and the dialog must still answer. Live tasks
 * come from `agents_live`, closed ones from the server's `task_history`,
 * and `projects` is wanted while the dialog is open — shown with a loader
 * until it lands, never as a silently missing group.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { connection } from '../connection/connection';
import { queryClient } from '../connection/query';
import { catchupNoteSent, catchupReset } from '../store/catchup';
import { useAgents, useAgentsLive, useProjects, resetVersions } from '../store/slices';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { renderWithProviders as render } from '../testUtils';
import { SearchDialog } from './SearchDialog';
import { useSearchUi } from './searchUi';

vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => true }));
vi.mock('../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../connection/connection')>()),
  connection: { query: vi.fn(), act: vi.fn(), command: vi.fn() },
}));
const query = connection.query as unknown as ReturnType<typeof vi.fn>;

const PROJECT = { slug: 'plan', name: 'Billing plan', product: '', status: 'active', problem: 'Fix billing',
  stage: 'design', stage_label: 'Design', stages: {}, tasks: { open: 0, done: 0, board_open: 0, rows: [] },
  learned: {}, updated_at: 0 };
const live = { label: 'billing-lane', status: 'running', task: 'fix billing', title: 'billing-lane' } as AgentRecord;
const stray = { label: 'billing-stray', status: 'finished', task: 'x', title: 'billing-stray' } as AgentRecord;

const type = (v: string) => fireEvent.change(screen.getByRole('combobox'), { target: { value: v } });
const mount = () => render(<MemoryRouter><SearchDialog /></MemoryRouter>);

beforeEach(() => {
  resetVersions();
  catchupReset();
  queryClient.clear();
  query.mockReset();
  query.mockResolvedValue({ groups: [] });
  useLive.setState({ conn: 'live' } as never);
  useWiredStore.setState({
    ready: true, slices: new Set(['agents', 'agents_live', 'projects']),
    queries: new Set(['search.global']), features: new Set(['scoped']),
  });
  act(() => {
    useAgents.getState().apply({ agents: { stray }, scratchpad: {} }, -1);
    useAgentsLive.getState().apply({ agents: { live } }, 1);
    useSearchUi.setState({ open: true, seed: '', opener: null });
  });
});
afterEach(() => act(() => useSearchUi.setState({ open: false, seed: '', opener: null })));

describe('search on a scoped link', () => {
  test('finds live tasks from agents_live without the full agents slice', () => {
    mount();
    type('billing');
    expect(screen.getByRole('group', { name: 'tasks' })).toBeInTheDocument();
    expect(screen.getByText('billing-lane')).toBeInTheDocument();
    expect(screen.queryByText('billing-stray')).toBeNull();
  });

  test('projects not held yet: a loader says so, and the group appears when they land', () => {
    mount();
    type('billing');
    expect(screen.getByRole('status', { name: 'Loading project list' })).toBeInTheDocument();
    expect(screen.queryByText('Billing plan')).toBeNull();
    act(() => { useProjects.getState().apply({ products: [], active: '', projects: [PROJECT] } as never, 3); });
    expect(screen.queryByRole('status', { name: 'Loading project list' })).toBeNull();
    expect(screen.getByText('Billing plan')).toBeInTheDocument();
  });

  test('projects held but catching up: results show under the thin bar', () => {
    act(() => { useProjects.getState().apply({ products: [], active: '', projects: [PROJECT] } as never, 3); });
    mount();
    type('billing');
    act(() => catchupNoteSent(['projects']));
    expect(screen.getByRole('status', { name: 'Updating projects' })).toBeInTheDocument();
    expect(screen.getByText('Billing plan')).toBeInTheDocument();
  });

  test('a link that is not scoped reads the full agents slice and shows no projects loader', () => {
    useWiredStore.setState({ features: new Set() });
    act(() => { useAgents.getState().apply({ agents: { stray }, scratchpad: {} }, 2); });
    mount();
    type('billing');
    expect(screen.getByText('billing-stray')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Loading project list' })).toBeNull();
  });
});
