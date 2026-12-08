import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { connection } from '../../connection/connection';
import { useWiredStore } from '../../store/wired';
import { ConfirmDeleteTaskModal } from './shared';
import { TaskUndoHost } from './taskUndo';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const rec = (c: Partial<AgentRecord>): AgentRecord => ({
  label: 'w1', title: 'Fix nav', status: 'queued', executor: 'assistant', project_slug: '', task_line_id: '', ...c,
}) as AgentRecord;

const mount = (r: AgentRecord, onClose = vi.fn()) => render(<><ConfirmDeleteTaskModal r={r} onClose={onClose} /><TaskUndoHost /></>);

beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({}, ['task_delete', 'section_write']);
});

test('a bound queued task says its line goes too; Delete is task_delete {label}; Undo writes the file back', () => {
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_delete') cb?.(true, 'deleted', { previous_content: '- [ ] Fix nav\n', content_hash: 'h1' });
    return '';
  });
  mount(rec({ project_slug: 'website', task_line_id: 'l1' }));
  expect(screen.getByText(/removes its line from website’s task list/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
  expect(connection.act).toHaveBeenCalledWith('task_delete', { label: 'w1' }, expect.any(Function));
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
  expect(connection.act).toHaveBeenCalledWith('section_write', {
    scope: 'projects/website', file: 'tasks.md', content: '- [ ] Fix nav\n', expected_hash: 'h1',
  }, expect.any(Function));
});

test('a loose task is a plain delete: no line, no undo toast', () => {
  vi.mocked(connection.act).mockImplementation((_n, _p, cb) => { cb?.(true, 'deleted', undefined); return ''; });
  mount(rec({}));
  expect(screen.queryByText(/task list/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
  expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
});

test('a refusal stays in the dialog with its reason', () => {
  vi.mocked(connection.act).mockImplementation((_n, _p, cb) => { cb?.(false, 'it is running', undefined); return ''; });
  mount(rec({ project_slug: 'website', task_line_id: 'l1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
  expect(screen.getByText('it is running')).toBeInTheDocument();
});
