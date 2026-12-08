import { beforeEach, expect, test, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { CreateTaskDialog } from './CreateTaskDialog';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const project = (slug: string, name: string, lines: string[]): WorkProject => ({
  slug, name, product: '', problem: '', status: 'active', stage: 'tasks', stage_label: 'tasks stage', updated_at: 1,
  learned: { total: 0, decisions: 0, conventions: 0 },
  stages: {
    research: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    requirements: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    design: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    tasks: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
  },
  tasks: {
    done: 0, open: lines.length, board_open: 0,
    rows: lines.map((id, i) => ({ n: i, task_line_id: id, title: `line ${id}`, done: false, heading: '', line_from: i, line_to: i, board: '' })),
  },
}) as WorkProject;

beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_queue']);
  useProjects.getState().apply({ products: [], active: '', projects: [project('website', 'Website', ['l1', 'l2'])] }, 1);
  vi.mocked(connection.act).mockImplementation(((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => { cb?.(true, ''); return ''; }) as never);
});

const open = (project?: Parameters<typeof CreateTaskDialog>[0]['project']) =>
  render(<CreateTaskDialog open onClose={() => {}} project={project} />);

test('every field has a visible label, and Project says it is optional', () => {
  open();
  for (const name of ['Title', 'Brief', 'Due']) expect(screen.getByLabelText(name)).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: 'Who does it' })).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: 'Project (optional)' })).toHaveTextContent('No project');
  expect(screen.getByRole('group', { name: 'Priority' })).toBeInTheDocument();
});

test('with no project it queues a loose task: no project, no line', async () => {
  const user = userEvent.setup();
  open();
  await user.type(screen.getByLabelText('Title'), 'Tidy notes');
  await user.type(screen.getByLabelText('Brief'), 'do it');
  await user.click(screen.getByRole('button', { name: 'Queue' }));
  const call = vi.mocked(connection.act).mock.calls.find(([n]) => n === 'task_queue');
  expect(call?.[1]).toMatchObject({ title: 'Tidy notes', prompt: 'do it' });
  expect(call?.[1]).not.toHaveProperty('project');
});

test('choosing a project asks which of its open lines the task is for, and queues it bound to that line', async () => {
  const user = userEvent.setup();
  open();
  await user.type(screen.getByLabelText('Title'), 'Second thing');
  await user.type(screen.getByLabelText('Brief'), 'do it');
  await user.click(screen.getByRole('combobox', { name: 'Project (optional)' }));
  await user.click(screen.getByRole('option', { name: 'Website' }));
  expect(screen.getByRole('dialog', { name: /new task in Website/i })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Queue' })).toBeDisabled();   // a line is still to choose
  await user.click(screen.getByRole('combobox', { name: 'Line of its task list' }));
  await user.click(screen.getByRole('option', { name: 'line l2' }));
  await user.click(screen.getByRole('button', { name: 'Queue' }));
  expect(vi.mocked(connection.act).mock.calls.find(([n]) => n === 'task_queue')?.[1])
    .toMatchObject({ project: 'website', task_line_id: 'l2' });
});

test('a project carried in from a Backlog folder is preselected, and can be cleared back to no project', async () => {
  const user = userEvent.setup();
  open({ slug: 'website', name: 'Website', lines: [] });
  expect(screen.getByRole('combobox', { name: 'Project (optional)' })).toHaveTextContent('Website');
  expect(screen.getByText(/Every line of Website already has a task/)).toBeInTheDocument();
  await user.click(screen.getByRole('combobox', { name: 'Project (optional)' }));
  await user.click(screen.getByRole('option', { name: 'No project' }));
  expect(screen.queryByText(/Every line of Website/)).toBeNull();
});
