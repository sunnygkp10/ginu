import { expect, test, vi } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { ProjectCard } from './ProjectCard';
import { ProjectsList } from './ProjectsList';
import { filterProjects, pageOf } from './projectList';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const learned = { total: 0, decisions: 0, conventions: 0 };
const noTasks = { exists: false, state: 'not-started', fact: '', updated_at: 0 };
function proj(slug: string, over: Partial<WorkProject> = {}): WorkProject {
  return {
    slug, name: `Project ${slug}`, product: '', status: 'active', problem: '', summary: `About ${slug}`, stage: 'research',
    stage_label: 'research stage', updated_at: 100, learned,
    stages: { research: noTasks, requirements: noTasks, design: noTasks, tasks: noTasks } as WorkProject['stages'],
    tasks: { open: 0, done: 0, board_open: 0, rows: [] }, ...over,
  };
}
const withTasks = (done: number, open: number): Partial<WorkProject> => ({
  stages: { research: noTasks, requirements: noTasks, design: noTasks, tasks: { exists: true, state: 'accepted', fact: '', updated_at: 1 } } as WorkProject['stages'],
  tasks: { done, open, board_open: open, rows: [] },
});
const prod = (slug: string, name: string): WorkProduct => ({ slug, name, description: '', status: 'active', artifacts: [], build_test: '', guidelines: '', projects_open: 0, projects: [], learned, updated_at: 1 });
const relay = prod('relay', 'Relay');

function Where() { const l = useLocation(); return <span data-testid="at">{l.pathname + l.search}</span>; }
function mount(projects: WorkProject[], at = '/work/projects', active = '') {
  const onCreate = vi.fn();
  render(<MemoryRouter initialEntries={[at]}><ProjectsList projects={projects} products={[relay]} active={active} onCreate={onCreate} /><Where /></MemoryRouter>);
  return { onCreate };
}
const titles = () => screen.queryAllByRole('link').map((a) => within(a).getByText(/^Project /).textContent);

test('cards run most recently touched first, active-for-voice does not float', () => {
  mount([proj('a', { updated_at: 1 }), proj('b', { updated_at: 3 }), proj('c', { updated_at: 2 })], '/work/projects', 'a');
  expect(titles()).toEqual(['Project b', 'Project c', 'Project a']);
  expect(screen.getByRole('img', { name: 'Active for voice' })).toBeVisible();
});

test('twelve to a page; the page lives in the URL; a filter change goes back to page 1', () => {
  const many = Array.from({ length: 14 }, (_, i) => proj(`p${String(i).padStart(2, '0')}`, { updated_at: 100 - i }));
  mount(many, '/work/projects?page=2');
  expect(titles()).toEqual(['Project p12', 'Project p13']);
  expect(screen.getByRole('button', { name: 'Page 2' })).toHaveAttribute('aria-current', 'page');
  fireEvent.click(screen.getByRole('button', { name: 'All' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/work/projects?status=all');
  expect(titles()).toHaveLength(12);
  fireEvent.click(screen.getByRole('button', { name: 'Next' }));
  expect(screen.getByTestId('at')).toHaveTextContent('page=2');
});

test('an out-of-range page clamps instead of rendering nothing', () => {
  expect(pageOf([1, 2, 3], 9)).toEqual({ rows: [1, 2, 3], page: 1, pages: 1 });
  mount([proj('a')], '/work/projects?page=7');
  expect(titles()).toEqual(['Project a']);
});

test('status filter: finished is complete+cancelled, archived is separate', () => {
  const all = [proj('act'), proj('done', { status: 'complete' }), proj('stop', { status: 'cancelled' }), proj('shelf', { status: 'archived' })];
  expect(filterProjects(all, { status: 'active', product: '' }).map((p) => p.slug)).toEqual(['act']);
  expect(filterProjects(all, { status: 'finished', product: '' }).map((p) => p.slug).sort()).toEqual(['done', 'stop']);
  expect(filterProjects(all, { status: 'archived', product: '' }).map((p) => p.slug)).toEqual(['shelf']);
  expect(filterProjects(all, { status: 'all', product: '' })).toHaveLength(4);
});

test('product filter, standalone, and the chip that clears it', () => {
  mount([proj('in', { product: 'relay' }), proj('solo')], '/work/projects?product=relay');
  expect(titles()).toEqual(['Project in']);
  expect(screen.getByText(/Product: Relay/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Clear product filter' }));
  expect(titles().sort()).toEqual(['Project in', 'Project solo']);
  fireEvent.click(screen.getByRole('combobox', { name: 'Product' }));
  fireEvent.click(screen.getByRole('option', { name: 'Standalone' }));
  expect(titles()).toEqual(['Project solo']);
  expect(screen.getByTestId('at')).toHaveTextContent('product=none');
});

test('the product filter is the shared dropdown, not a native select', () => {
  mount([proj('a')]);
  expect(document.querySelector('select')).toBeNull();
  expect(screen.getByRole('combobox', { name: 'Product' })).toHaveAttribute('aria-haspopup', 'listbox');
});

test('cards: three per row on wide screens, two on medium, one on a phone; one leading icon each; plus on New project', () => {
  mount([proj('a')]);
  const grid = document.querySelector('ul')!;
  expect(grid.className).toMatch(/\bgrid-cols-1\b/);
  expect(grid.className).toMatch(/\bmd:grid-cols-2\b/);
  expect(grid.className).toMatch(/\bxl:grid-cols-3\b/);
  expect(screen.getByRole('link', { name: /Project a/ }).querySelectorAll('svg')).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'New project' }).querySelector('svg')).not.toBeNull();
});

test('New project carries the filtered product', () => {
  const { onCreate } = mount([proj('in', { product: 'relay' })], '/work/projects?product=relay');
  fireEvent.click(screen.getByRole('button', { name: 'New project' }));
  expect(onCreate).toHaveBeenCalledWith('relay');
});

test('a filter that matches nothing offers to show all; no projects at all does not', () => {
  mount([proj('a')], '/work/projects?status=archived');
  expect(screen.getByText('No projects match these filters.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Show all projects' }));
  expect(screen.getByTestId('at')).toHaveTextContent(/^\/work\/projects$/);
  expect(titles()).toEqual(['Project a']);
});

test('no tasks, no brief, active: every row is reserved', () => {
  render(<MemoryRouter><ProjectCard project={proj('a', { summary: '' })} /></MemoryRouter>);
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  expect(screen.getByText('No tasks yet')).toBeInTheDocument();
  expect(screen.queryByText('No brief yet')).not.toBeInTheDocument();
  expect(screen.queryByText('Active')).not.toBeInTheDocument();
  const link = screen.getByRole('link');
  expect(link.children).toHaveLength(4); // header, brief, meta, progress: all reserved
  expect(screen.getByText('Project a')).toBeVisible();
  expect(screen.getByText(/updated/)).toBeVisible();
});

test('the status badge shows only when the project is not active', () => {
  for (const [status, label] of [['complete', 'Complete'], ['cancelled', 'Cancelled'], ['archived', 'Archived']] as const) {
    const { unmount } = render(<MemoryRouter><ProjectCard project={proj('a', { status })} /></MemoryRouter>);
    expect(screen.getByText(label)).toBeVisible();
    unmount();
  }
});

test('progress is done over done+open, with the progressbar semantics', () => {
  render(<MemoryRouter><ProjectCard project={proj('a', withTasks(4, 5))} productName="Relay" /></MemoryRouter>);
  const bar = screen.getByRole('progressbar');
  expect(bar).toHaveAttribute('aria-valuenow', '4');
  expect(bar).toHaveAttribute('aria-valuemax', '9');
  expect(screen.getByText('4 of 9 tasks')).toBeVisible();
  expect(screen.getByText(/Relay · updated/)).toBeVisible();
  expect(screen.getByRole('link')).toHaveAttribute('href', '/work/projects/a');
});

test('a complete project shows a full bar; an empty brief renders nothing', () => {
  render(<MemoryRouter><ProjectCard project={proj('a', { summary: '', status: 'complete', ...withTasks(3, 0) })} /></MemoryRouter>);
  expect(screen.queryByText('No brief yet')).not.toBeInTheDocument();
  expect(screen.getByText('Complete')).toBeVisible();
  expect(screen.getByRole('progressbar').firstElementChild).toHaveStyle({ width: '100%' });
});

test('a project with no tasks still renders the reserved progress slot', () => {
  mount([proj('a')]);
  expect(screen.getByText('No tasks yet')).toBeVisible();
  expect(screen.queryByRole('progressbar')).toBeNull();
});
