import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen, within, waitFor } from '@testing-library/react';
import type { WorkProduct, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useWiredStore } from '../../store/wired';
import { useProjects } from '../../store/slices';
import { ProjectBrief } from './ProjectBrief';
import { ProjectActions } from './ProjectActions';
import { projectFocus, projectStageLabel } from './projectFocus';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const learned = { total: 0, decisions: 0, conventions: 0 };
const p: WorkProject = {
  slug: 'stable-id', name: 'Original name', product: 'relay', status: 'active', problem: 'Our intent.',
  stage: 'tasks', stage_label: 'tasks stage', updated_at: 1, learned,
  stages: Object.fromEntries(['research', 'requirements', 'design', 'tasks'].map((s) => [s, { exists: true, state: 'accepted', fact: '', updated_at: 1 }])) as WorkProject['stages'],
  tasks: { open: 2, done: 3, board_open: 2, rows: [] },
};
const product: WorkProduct = { slug: 'relay', name: 'Relay', status: 'active', description: 'Product intent.', projects_open: 1, projects: [p.slug], learned, artifacts: [], build_test: '', guidelines: '', updated_at: 1 };
beforeEach(() => {
  vi.clearAllMocks();
  useWiredStore.getState().setFromHello({ projects: 1 }, ['project_status', 'archive', 'project_edit', 'note_edit']);
  useProjects.getState().apply({ products: [product], projects: [p], active: '' }, 1);
});

test('short brief is fully readable with no disclosure', () => {
  render(<ProjectBrief text="Two short sentences. Nothing to hide." />);
  expect(screen.getByText('Two short sentences. Nothing to hide.')).toBeVisible();
  expect(screen.queryByText('Read full brief')).not.toBeInTheDocument();
});

test('long markdown stays intact behind a native disclosure, with a non-mutating reference hint', async () => {
  const text = `The original **intent**. ${'An exact phrase; '.repeat(90)}design.md:919 and [reference](https://example.test/doc).`;
  const { container } = render(<ProjectBrief text={text} />);
  const details = container.querySelector('details')!;
  expect(details.open).toBe(false);
  expect(within(details).getByText('intent')).not.toBeVisible();
  fireEvent.click(screen.getByText('Read full brief'));
  await waitFor(() => expect(details.open).toBe(true));
  expect(within(details).getByText('intent')).toBeVisible();
  expect(within(details).getByRole('link', { name: 'reference' })).toHaveAttribute('href', 'https://example.test/doc');
  expect(details.textContent).toContain('design.md:919');
  expect(screen.getByText(/Nothing has been moved/)).toBeVisible();
  expect(connection.act).not.toHaveBeenCalled();
});

test('complete confirmation names remaining tasks, sends stable id once, and reports refusal', () => {
  render(<ProjectActions open onClose={vi.fn()} onDelete={vi.fn()} project={p} products={[product]} />);
  fireEvent.click(screen.getByRole('button', { name: /Mark complete/ }));
  expect(screen.getByText(/2 unchecked tasks will stay unchecked/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Mark complete' }));
  fireEvent.click(screen.getByRole('button', { name: 'Mark complete' }));
  expect(connection.act).toHaveBeenCalledTimes(1);
  expect(connection.act).toHaveBeenCalledWith('project_status', { slug: 'stable-id', status: 'complete' }, expect.any(Function));
});

test('cancel, reopen, restore and change product use the same doors and show errors', () => {
  vi.mocked(connection.act).mockImplementation((_name, _params, cb) => { cb?.(false, 'Note is leased', undefined); return ''; });
  const close = vi.fn();
  const { rerender } = render(<ProjectActions open onClose={close} onDelete={vi.fn()} project={p} products={[product]} />);
  fireEvent.click(screen.getByRole('button', { name: /Cancel project/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel project' }));
  expect(connection.act).toHaveBeenLastCalledWith('project_status', { slug: p.slug, status: 'cancelled' }, expect.any(Function));
  expect(screen.getByRole('alert')).toHaveTextContent('Note is leased');
  expect(close).not.toHaveBeenCalled();
  rerender(<ProjectActions key="outcome" open onClose={close} onDelete={vi.fn()} project={{ ...p, status: 'complete' }} products={[product]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Reopen project' }));
  fireEvent.click(screen.getByRole('button', { name: 'Reopen project' }));
  expect(connection.act).toHaveBeenLastCalledWith('project_status', { slug: p.slug, status: 'active' }, expect.any(Function));
  rerender(<ProjectActions key="shelf" open onClose={close} onDelete={vi.fn()} project={{ ...p, status: 'archived', archived_from: 'complete' }} products={[product]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Restore project (complete)' }));
  expect(connection.act).toHaveBeenLastCalledWith('archive', { scope: `projects/${p.slug}`, archived: false }, expect.any(Function));
  fireEvent.click(screen.getByRole('button', { name: 'Change product' }));
  fireEvent.click(screen.getByRole('button', { name: 'Relay' }));
  expect(connection.act).toHaveBeenLastCalledWith('project_edit', { slug: p.slug, product: 'relay' }, expect.any(Function));
});

test('file completion is not a declared outcome; explicit outcomes never offer review/run', () => {
  expect(projectStageLabel({ ...p, tasks: { ...p.tasks, open: 0 } })).toBe('All tasks checked');
  for (const status of ['complete', 'cancelled', 'archived']) {
    expect(projectFocus({ ...p, status }, {}, null).action).toBeNull();
  }
});
