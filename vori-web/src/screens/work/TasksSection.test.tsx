import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { AgentRecord, WorkProject, WorkTaskRow } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { TasksSection } from './TasksSection';
import { nextRunnable, runNextReason } from './taskBinding';
import { taskRecordFor } from './taskBinding';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const row = (n: number, board = '', done = false): WorkTaskRow => ({
  n, task_line_id: `line-${n}`, title: `${n}. Task ${n}`, board, done, heading: '', line_from: n, line_to: n,
});
// production's creation door leaves `project` empty on almost every record
// (unified-state audit D6/D1) — a fixture that hardcodes a real project
// name here is what let the fatal AND in taskBinding.ts stay green.
const rec = (r: WorkTaskRow, changes: Partial<AgentRecord> = {}) => ({
  label: `record-${r.n}`, task_line_id: r.task_line_id, project: '', title: r.title, status: r.board, executor: 'assistant', ...changes,
}) as AgentRecord;
function mount(rows: WorkTaskRow[], status = 'active', onUndo = vi.fn()) {
  const p = { slug: 'retry', status, tasks: { rows, open: rows.filter((r) => !r.done).length, done: rows.filter((r) => r.done).length, board_open: 0 } } as WorkProject;
  return render(<MemoryRouter><TasksSection project={p} onUndo={onUndo} /></MemoryRouter>);
}
beforeEach(() => {
  vi.clearAllMocks();
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_run_request', 'task_line_delete', 'section_write']);
});

test('needs-you and running filter the actual board states; clearing retains file order including checked tasks', () => {
  mount([row(1, 'done', true), row(2, 'blocked'), row(3, 'running')]);
  fireEvent.click(screen.getByRole('button', { name: 'Needs you' }));
  expect(screen.getByText('Task 2')).toBeVisible();
  expect(screen.queryByText('Task 3')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Running' }));
  expect(screen.getByText('Task 3')).toBeVisible();
  expect(screen.queryByText('Task 2')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'All' }));
  expect(screen.getAllByRole('button', { expanded: false }).map((b) => b.textContent)).toEqual(['✓1. Task 1', '○2. Task 2', '○3. Task 3']);
});

test('no-match filters give an explicit way back to all tasks', () => {
  mount([row(1)]);
  fireEvent.click(screen.getByRole('button', { name: 'Needs you' }));
  expect(screen.getByRole('status')).toHaveTextContent('No tasks match “Needs you”.');
  fireEvent.click(screen.getByRole('button', { name: 'Show all tasks' }));
  expect(screen.getByText('Task 1')).toBeVisible();
});

test('renaming prose retains the run binding; a missing or duplicate id never guesses', () => {
  const r = row(1, 'queued');
  const bound = rec(r, { title: 'An older title' });
  expect(taskRecordFor(r, 'retry', { bound })).toBe(bound);
  expect(taskRecordFor({ ...r, task_line_id: undefined }, 'retry', { bound })).toBeUndefined();
  expect(taskRecordFor(r, 'retry', { bound, duplicate: rec(r, { label: 'duplicate' }) })).toBeUndefined();
});

test('a brief loads only on expansion, using this project and the file line range', async () => {
  vi.mocked(connection.query).mockResolvedValue({ content: 'First brief\nSecond brief', updated_at: 1 });
  mount([row(1), row(2)]);
  expect(connection.query).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /2\. Task 2/ }));
  await waitFor(() => expect(screen.getByText('Second brief')).toBeVisible());
  expect(screen.queryByText('First brief')).not.toBeInTheDocument();
  expect(connection.query).toHaveBeenCalledWith('work.read', { scope: 'projects/retry', file: 'tasks.md' });
});

test('a legacy row with no stable binding offers the board but cannot run a same-named task', () => {
  const r = row(1, 'queued'); delete r.task_line_id;
  useAgents.getState().apply({ agents: { bound: rec(r) }, scratchpad: {} }, 2);
  mount([r]);
  expect(screen.queryByRole('button', { name: 'Run Task 1' })).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Open Task 1 on the board' })).toHaveAttribute('href', '/tasks?project=retry');
});

test.each(['complete', 'cancelled', 'archived'])('a %s project keeps its tasks readable but offers no run', (status) => {
  const r = row(1, 'queued');
  useAgents.getState().apply({ agents: { bound: rec(r) }, scratchpad: {} }, 2);
  mount([r], status);
  expect(screen.getByText('Task 1')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Run Task 1' })).not.toBeInTheDocument();
});

// task-board-and-backlog T5.4: a queued record lives on the Backlog, not
// the board, so a link to it must say so — every other status stays put.
test('THE RULE: a queued row links to the backlog, a running row links to the board', () => {
  const q = row(1, 'queued');
  const r = row(2, 'running');
  useAgents.getState().apply({ agents: { bound1: rec(q), bound2: rec(r) }, scratchpad: {} }, 2);
  mount([q, r]);
  expect(screen.getByRole('link', { name: 'Open Task 1 on the board' })).toHaveAttribute('href', '/tasks?tab=backlog&project=retry&task=record-1');
  expect(screen.getByRole('link', { name: 'Open Task 2 on the board' })).toHaveAttribute('href', '/tasks?project=retry&task=record-2');
});

test('THE RULE: the brief-body board link follows the same rule as the row link', async () => {
  vi.mocked(connection.query).mockResolvedValue({ content: 'Body', updated_at: 1 });
  const q = row(1, 'queued');
  useAgents.getState().apply({ agents: { bound: rec(q) }, scratchpad: {} }, 2);
  mount([q]);
  fireEvent.click(screen.getByRole('button', { name: /1\. Task 1/ }));
  await waitFor(() => expect(screen.getByRole('link', { name: 'on the board ›' })).toHaveAttribute('href', '/tasks?tab=backlog&project=retry'));
});

test('the header offers only the backlog link when the project has queued work and nothing else', () => {
  mount([row(1, 'queued')]);
  expect(screen.getByRole('link', { name: 'Open backlog →' })).toHaveAttribute('href', '/tasks?tab=backlog&project=retry');
  expect(screen.queryByRole('link', { name: 'Open board →' })).not.toBeInTheDocument();
});

test('the header offers only the board link when the project has running work and nothing queued', () => {
  mount([row(1, 'running')]);
  expect(screen.getByRole('link', { name: 'Open board →' })).toHaveAttribute('href', '/tasks?project=retry');
  expect(screen.queryByRole('link', { name: 'Open backlog →' })).not.toBeInTheDocument();
});

test('the header offers both links when the project has both queued and running work', () => {
  mount([row(1, 'queued'), row(2, 'running')]);
  expect(screen.getByRole('link', { name: 'Open board →' })).toBeVisible();
  expect(screen.getByRole('link', { name: 'Open backlog →' })).toBeVisible();
});

test('the header offers neither link when there is no board or queued work', () => {
  mount([row(1)]);
  expect(screen.queryByRole('link', { name: 'Open board →' })).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Open backlog →' })).not.toBeInTheDocument();
});

test.each(['blocked', 'finished'])('the header offers the board link for %s work, still with no backlog link', (board) => {
  mount([row(1, board)]);
  expect(screen.getByRole('link', { name: 'Open board →' })).toBeVisible();
  expect(screen.queryByRole('link', { name: 'Open backlog →' })).not.toBeInTheDocument();
});

test.each(['failed', 'orphaned'])('the header does not offer the board link for %s work alone', (board) => {
  mount([row(1, board)]);
  expect(screen.queryByRole('link', { name: 'Open board →' })).not.toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Open backlog →' })).not.toBeInTheDocument();
});

// ── E4: Run goes through Ginu; Run next; Delete ─────────────────────────

type Reply = [boolean, string, unknown?];
const reply = (fn: (name: string, params: Record<string, unknown>) => Reply) =>
  vi.mocked(connection.act).mockImplementation(((name: string, params: Record<string, unknown>, cb?: (ok: boolean, why: string, d: unknown) => void) => {
    const [ok, why, data] = fn(name, params); cb?.(ok, why, data); return '';
  }) as never);
const queue = (...rows: WorkTaskRow[]) => useAgents.getState().apply({ agents: Object.fromEntries(rows.map((r) => [r.task_line_id!, rec(r)])), scratchpad: {} }, 2);

test('Run asks Ginu by line id and says it was sent — never that the task started, and never task_run', () => {
  const r = row(1, 'queued'); queue(r);
  reply(() => [true, '', { status: 'sent_to_ginu', title: r.title, dependencies: ['T0 merges'] }]);
  mount([r]);
  fireEvent.click(screen.getByRole('button', { name: 'Run Task 1' }));
  expect(connection.act).not.toHaveBeenCalledWith('task_run_request', expect.anything(), expect.anything());
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(connection.act).toHaveBeenCalledWith('task_run_request', { project: 'retry', task_line_id: 'line-1' }, expect.any(Function));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
  expect(screen.getByRole('status')).toHaveTextContent('Sent to Ginu — it will check the order. Dependencies: T0 merges.');
  expect(screen.getByRole('status').textContent).not.toMatch(/started|running now/i);
});

test('a repeat inside the dedup window reads "Already sent", and a refusal shows its reason', async () => {
  const r = row(1, 'queued'); queue(r);
  reply(() => [true, '', { status: 'already_sent', title: r.title, dependencies: [] }]);
  mount([r]);
  fireEvent.click(screen.getByRole('button', { name: 'Run Task 1' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(screen.getByRole('status')).toHaveTextContent('Already sent to Ginu a moment ago. Dependencies: none stated.');
  reply(() => [false, 'Ginu\'s conversation is not wired']);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Run Task 1' })).toBeEnabled());   // the button spins until the ack settles
  fireEvent.click(screen.getByRole('button', { name: 'Run Task 1' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(screen.getByRole('alert')).toHaveTextContent('not wired');
});

test('Run next is labelled with the first queued, assistant-run row in file order and sends that row', () => {
  const mine = row(1, 'queued'), a = row(2, 'queued'), b = row(3, 'queued');
  useAgents.getState().apply({ agents: { x: rec(mine, { executor: 'me' }), y: rec(a), z: rec(b) }, scratchpad: {} }, 2);
  reply(() => [true, '', { status: 'sent_to_ginu', title: a.title, dependencies: [] }]);
  mount([mine, a, b]);
  fireEvent.click(screen.getByRole('button', { name: 'Run next: Task 2' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(connection.act).toHaveBeenCalledWith('task_run_request', { project: 'retry', task_line_id: 'line-2' }, expect.any(Function));
});

test('Run next stays allowed while another task is running (the server caps workers)', () => {
  const run = row(1, 'running'), q = row(2, 'queued');
  useAgents.getState().apply({ agents: { x: rec(run), y: rec(q) }, scratchpad: {} }, 2);
  mount([run, q]);
  expect(screen.getByRole('button', { name: 'Run next: Task 2' })).toBeEnabled();
});

test.each([
  ['a project that is not active', [row(1, 'queued')], 'complete', 'Reopen the project to run tasks.'],
  ['no open task on the board', [row(1)], 'active', 'Accept the task list to put tasks on the board.'],
  ['everything open yours or running', [row(1, 'running')], 'active', 'Nothing queued to run.'],
])('Run next is off with a reason for %s', (_name, rows, status, reason) => {
  mount(rows as WorkTaskRow[], status as string);
  expect(screen.getByRole('button', { name: /^Run next/ })).toBeDisabled();
  expect(screen.getByText(reason as string)).toBeVisible();
});

test('Run next is hidden when tasks.md has no checkboxes', () => {
  mount([]);
  expect(screen.queryByRole('button', { name: /^Run next/ })).not.toBeInTheDocument();
});

test('next-task selection and reasons are pure over rows, status and board', () => {
  const r1 = row(1, 'queued'), r2 = row(2, 'queued', true);
  useAgents.getState().apply({ agents: { x: rec(r1, { executor: 'me' }) }, scratchpad: {} }, 2);
  const agents = useAgents.getState().data.agents;
  expect(nextRunnable([r1, r2], 'retry', agents)).toBeUndefined();   // yours, and a done row
  expect(runNextReason([r1], 'active', undefined)).toBe('Nothing queued to run.');
  expect(runNextReason([r1], 'active', r1)).toBe('');
});

test('a project task row has no delete: it lives in the task detail\'s menu, for any row', () => {
  const r = row(1, 'queued'); queue(r);
  const done = row(2, '', true);
  mount([r, done]);
  expect(screen.queryByRole('button', { name: /^Delete/ })).not.toBeInTheDocument();
  expect(connection.act).not.toHaveBeenCalledWith('task_line_delete', expect.anything(), expect.anything());
});
