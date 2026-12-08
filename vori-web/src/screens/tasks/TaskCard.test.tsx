import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { connection } from '../../connection/connection';
import { useWiredStore } from '../../store/wired';
import { TaskCard } from './TaskCard';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const rec = (c: Partial<AgentRecord> = {}): AgentRecord => ({
  label: 'c1', title: 'Fix relay reconnect', task: '', summary: '', status: 'queued',
  executor: 'specialist', priority: 'normal', project_slug: '', task_line_id: '', due: '',
  ...c,
}) as AgentRecord;

const noop = () => {};
const card = (r: AgentRecord, extra: Partial<Parameters<typeof TaskCard>[0]> = {}) => render(
  <MemoryRouter><TaskCard r={r} onOpen={noop} onRun={noop} {...extra} /></MemoryRouter>);

beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({}, ['task_run', 'task_done', 'task_delete']);
});

test('no button contains a button: the title opens the card, the run action is its sibling', () => {
  const { container } = card(rec());
  for (const b of container.querySelectorAll('button, [role="button"]')) {
    expect(b.querySelector('button, [role="button"]')).toBeNull();
  }
  expect(screen.getByRole('button', { name: 'Fix relay reconnect' })).not.toContainElement(
    screen.getByRole('button', { name: 'run Fix relay reconnect now' }));
});

test('click anywhere on the card opens it; the title button is the keyboard control; an inner action does not', () => {
  const onOpen = vi.fn();
  const onRun = vi.fn();
  card(rec(), { onOpen, onRun });
  const el = screen.getByRole('button', { name: 'Fix relay reconnect' });
  fireEvent.click(el);
  fireEvent.click(screen.getByRole('group', { name: 'Fix relay reconnect' }));
  expect(onOpen).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole('button', { name: 'run Fix relay reconnect now' }));
  expect(onRun).toHaveBeenCalledTimes(1);
  expect(onOpen).toHaveBeenCalledTimes(2);
});

test('queued: executor, the Queued word with its fact, the project and ▶, and no delete', () => {
  card(rec({ due: '2026-11-14', project_slug: 'website' }), { projectName: 'Website' });
  expect(screen.getByText('specialist')).toBeInTheDocument();
  expect(screen.getByText('Queued · due 2026-11-14')).toBeInTheDocument();
  expect(screen.getByText('Website')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^delete / })).toBeNull();
});

test('a queued reminder offers ☐, not ▶, and files done through task_done', () => {
  card(rec({ executor: 'me' }));
  expect(screen.queryByRole('button', { name: /^run / })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'done: Fix relay reconnect' }));
  expect(connection.act).toHaveBeenCalledWith('task_done', { label: 'c1' }, expect.anything());
});

test('running: the Running word, no delete, no fourth line', () => {
  card(rec({ status: 'running', spawned_at: Date.now() / 1000 - 720 }));
  expect(screen.getByText('Running · 12m')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^delete / })).toBeNull();
});

test('blocked: the accent edge and the question as a fourth line', () => {
  card(rec({ status: 'blocked', question: 'Which token should I use?' }));
  const el = screen.getByRole('group', { name: 'Fix relay reconnect' });
  expect(el.style.borderLeft).toContain('var(--accent)');
  expect(screen.getByText('“Which token should I use?”')).toHaveClass('line-clamp-2');
});

test('paused: the pause reason is the fourth line and the word is Paused', () => {
  card(rec({ status: 'parked', paused_reason: 'usage limit' }));
  expect(screen.getByText(/^Paused/)).toBeInTheDocument();
  expect(screen.getByText(/paused: usage limit/)).toBeInTheDocument();
});

test('a finished card says the server outcome word, with the proof as its tooltip', () => {
  card(rec({ status: 'finished', outcome: 'merged_release', delivery_branch: 'task/release04',
             delivery_note: 'all 3 commits are in task/release04', terminal_at: Date.now() / 1000 - 7200, seen_at: 1 }));
  const word = screen.getByText(/^Merged to release/);
  expect(word.parentElement).toHaveAttribute('title', expect.stringContaining('task/release04'));
});

test('awaiting review, and failed with the error edge; unseen gets the dot', () => {
  const { unmount } = card(rec({ status: 'finished', outcome: 'awaiting_review' }));
  expect(screen.getByText(/^Awaiting review/)).toBeInTheDocument();
  expect(screen.getByLabelText('not yet viewed')).toBeInTheDocument();
  unmount();
  card(rec({ status: 'failed', outcome: 'failed', seen_at: 1 }));
  expect(screen.getByRole('group', { name: 'Fix relay reconnect' }).style.borderLeft).toContain('var(--error)');
});

test('the meta line carries at most one extra fact: dirty beats high', () => {
  card(rec({ status: 'finished', dirty_files: 3, priority: 'high' }));
  expect(screen.getByText('3 dirty')).toBeInTheDocument();
  expect(screen.queryByText('↑ high')).toBeNull();
});

test('a record from a server with no outcome falls back to its plain status word', () => {
  card(rec({ status: 'cancelled' }));
  expect(screen.getByText(/^Cancelled/)).toBeInTheDocument();
});

test('a markdown title renders clean, wraps to two lines, and names the card plainly', () => {
  card(rec({ title: '**T0.3 — Write `scripts/corpus_pass.py`.** Runs every' }));
  const el = screen.getByRole('group', { name: 'T0.3 — Write scripts/corpus_pass.py. Runs every' });
  expect(el.textContent).not.toMatch(/\*\*|`/);
  expect(screen.getByText('T0.3 — Write scripts/corpus_pass.py. Runs every').className).toContain('line-clamp-2');
});

test('no project and no category: no third line at all', () => {
  const { container } = card(rec());
  // title row + meta row only
  expect(container.querySelector('[role="group"]')!.children.length).toBe(2);
  card(rec({ label: 'c2' }), { projectName: 'Website' });
  expect(screen.getByText('Website')).toBeInTheDocument();
});
