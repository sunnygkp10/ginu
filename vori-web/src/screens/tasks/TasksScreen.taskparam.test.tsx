/**
 * `?task=` has ONE resolver (TasksScreen: slice → agent.record → archive).
 * History is mounted once and then only hidden, so it used to judge every
 * label against its own page: visit History, go to Backlog, click a queued
 * row, and the hidden History toasted "isn't on this page of history" and
 * cleared the param under the popup.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import { TasksScreen } from './TasksScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => true }));
const wide = vi.hoisted(() => ({ on: false }));
vi.mock('../../app/useWide', () => ({ useIsWide: () => wide.on }));

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}{loc.search}</div>;
}

const rec = (changes: Partial<AgentRecord>): AgentRecord => ({
  label: 'r', title: 'Row', task: 'do the thing', summary: '',
  status: 'queued', executor: 'assistant', priority: 'normal',
  project_slug: '', task_line_id: '', due: '', done_at: 0, terminal_at: 0,
  ...changes,
}) as AgentRecord;

const HISTORY = [rec({ label: 'h1', title: 'Old finished run', status: 'finished', terminal_at: 50 })];
const toasts = () => useLive.getState().toasts.map((t) => t.text);

beforeEach(() => {
  vi.clearAllMocks();
  wide.on = false;
  useLive.setState({ toasts: [] } as never);
  useWiredStore.getState().setFromHello({ agents: 1 }, ['history_list', 'archived_get', 'task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { q1: rec({ label: 'q1', title: 'Queued thing' }) }, scratchpad: {},
  }, 1);
  vi.mocked(connection.act).mockImplementation((name, params, cb) => {
    if (name === 'history_list') cb?.(true, '', { rows: HISTORY, total: 1, projects: [] });
    if (name === 'archived_get') {
      const hit = HISTORY.find((r) => r.label === (params as { run_id: string }).run_id);
      if (hit) cb?.(true, '', hit); else cb?.(false, 'not found', undefined);
    }
    return '';
  });
});

function mount(url = '/tasks') {
  return render(
    <MemoryRouter initialEntries={[url]}><LocationProbe /><TasksScreen /></MemoryRouter>,
  );
}

test('History visited, then a Backlog row clicked: the detail stays open, no history toast', async () => {
  mount();
  fireEvent.click(screen.getByRole('tab', { name: /^History/ }));
  await screen.findByText('Old finished run');
  fireEvent.click(screen.getByRole('tab', { name: /^Backlog/ }));
  const backlog = document.getElementById('tasks-panel-backlog') as HTMLElement;
  fireEvent.click(within(backlog).getByText('Queued thing'));
  await waitFor(() => expect(within(backlog).getByTestId('task-detail')).toBeInTheDocument());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByTestId('location')).toHaveTextContent('task=q1');
  expect(toasts()).toEqual([]);
});

test('a History row still opens its detail', async () => {
  mount('/tasks?tab=history');
  fireEvent.click(await screen.findByText('Old finished run'));
  await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument());
  expect(within(screen.getByRole('dialog')).getByTestId('task-details')).toBeInTheDocument();   // the same body as Backlog's reader
  expect(screen.getByTestId('location')).toHaveTextContent('task=h1');
  expect(toasts()).toEqual([]);
});

test('an unknown label toasts once and the param is cleared', async () => {
  mount('/tasks?tab=history&task=ghost');
  await waitFor(() => expect(toasts()).toHaveLength(1));
  expect(toasts()[0]).not.toMatch(/page of history/);
  await waitFor(() => expect(screen.getByTestId('location')).not.toHaveTextContent('task='));
  expect(toasts()).toHaveLength(1);
});

test('on Backlog the item opens in the reader beside the list at any width, not in a dialog', async () => {
  wide.on = true;
  mount('/tasks?tab=backlog');
  const backlog = document.getElementById('tasks-panel-backlog') as HTMLElement;
  fireEvent.click(within(backlog).getByText('Queued thing'));
  await waitFor(() => expect(within(backlog).getByTestId('task-detail')).toBeInTheDocument());
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByTestId('location')).toHaveTextContent('task=q1');
  expect(toasts()).toEqual([]);
});
