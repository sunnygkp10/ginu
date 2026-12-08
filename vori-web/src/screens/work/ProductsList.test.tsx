import { expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { WorkArtifact, WorkProduct, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { ProductsList } from './ProductsList';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const learned = { total: 0, decisions: 0, conventions: 0 };
const art = (kind: string, id: string) => ({ kind, identity: id, name: id, url: '', description: '', custom_type: '' }) as WorkArtifact;
const prod = (slug: string, over: Partial<WorkProduct> = {}): WorkProduct => ({
  slug, name: slug[0].toUpperCase() + slug.slice(1), description: '', status: 'active', artifacts: [], build_test: '', guidelines: '',
  projects_open: 0, projects: [], learned, updated_at: 1, ...over,
});
const proj = (slug: string, product: string, status = 'active') => ({ slug, name: slug, product, status }) as WorkProject;

function mount(products: WorkProduct[], projects: WorkProject[] = []) {
  const onCreate = vi.fn();
  render(<MemoryRouter><ProductsList products={products} projects={projects} onCreate={onCreate} /></MemoryRouter>);
  return onCreate;
}

test('a card shows name, one-line description, active projects and repositories, and links to the product', () => {
  mount([prod('relay', { description: '# Relay\n\nDelivers webhooks.', artifacts: [art('repo', 'a'), art('repo', 'b'), art('doc', 'c')] })],
    [proj('p1', 'relay'), proj('p2', 'relay'), proj('p3', 'relay', 'complete'), proj('other', 'x')]);
  expect(screen.getByText('Delivers webhooks.')).toBeVisible();
  expect(screen.getByText('2 active projects · 2 repositories')).toBeVisible();
  expect(screen.getByRole('link')).toHaveAttribute('href', '/work/products/relay');
  expect(screen.queryByText('p1')).not.toBeInTheDocument();   // the list never names projects
});

test('singular counts and an empty description', () => {
  mount([prod('solo', { artifacts: [art('repo', 'a')] })], [proj('p', 'solo')]);
  expect(screen.queryByText('No description yet')).not.toBeInTheDocument();
  expect(screen.getByText('1 active project · 1 repository')).toBeVisible();
});

test('archived products hide behind Show archived', () => {
  mount([prod('live'), prod('shelved', { status: 'archived' })]);
  expect(screen.queryByText('Shelved')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Show archived (1)' }));
  expect(screen.getByText('Shelved')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Hide archived' }));
  expect(screen.queryByText('Shelved')).not.toBeInTheDocument();
});

test('cards: three per row on wide screens, two on medium, one on a phone; one leading icon each; plus on New product', () => {
  mount([prod('solo')], []);
  const grid = document.querySelector('ul')!;
  expect(grid.className).toMatch(/\bgrid-cols-1\b/);
  expect(grid.className).toMatch(/\bmd:grid-cols-2\b/);
  expect(grid.className).toMatch(/\bxl:grid-cols-3\b/);
  expect(screen.getByRole('link').querySelectorAll('svg')).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'New product' }).querySelector('svg')).not.toBeNull();
});

test('New product asks the screen to open the create form', () => {
  const onCreate = mount([prod('live')]);
  fireEvent.click(screen.getByRole('button', { name: 'New product' }));
  expect(onCreate).toHaveBeenCalled();
});
