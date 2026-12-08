import { beforeEach, expect, test, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useWiredStore } from '../../store/wired';
import { ProductDetail } from './ProductDetail';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const learned = { total: 2, decisions: 1, conventions: 1 };
const product: WorkProduct = { slug: 'relay', name: 'Relay', status: 'active', description: 'Webhook delivery.', projects_open: 2, projects: ['a', 'b'], learned, artifacts: [], build_test: '', guidelines: '', updated_at: 1 };
const proj = (slug: string, status = 'active', prod = 'relay') => ({ slug, name: `Effort ${slug}`, product: prod, status, problem: 'Brief text', updated_at: 1 }) as WorkProject;

beforeEach(() => useWiredStore.getState().setFromHello({ projects: 1 }, ['note_edit', 'archive']));
const mount = (projects: WorkProject[], p = product) => render(<MemoryRouter><ProductDetail p={p} projects={projects} onUndo={vi.fn()} /></MemoryRouter>);

test('the footer link goes to the Projects list filtered to this product, with the active count', () => {
  mount([proj('a'), proj('b'), proj('c', 'complete'), proj('d', 'active', 'other')]);
  const link = screen.getByRole('link', { name: /See related projects/ });
  expect(link).toHaveAttribute('href', '/work/projects?product=relay');
  expect(link).toHaveTextContent('2 active');
});

test('no project, history or facts text renders on the product page', () => {
  const { container } = mount([proj('a'), proj('c', 'complete')]);
  expect(screen.queryByText('Effort a')).not.toBeInTheDocument();
  expect(screen.queryByText('Effort c')).not.toBeInTheDocument();
  expect(container.textContent).not.toMatch(/Project history|New project|owned artifact/i);
  expect(screen.queryByRole('link', { name: /decisions/ })).not.toBeInTheDocument();   // the Memory footer link is gone
});

test('sections are About, Repositories & resources, How to work on it; breadcrumb is Products / name', () => {
  mount([]);
  expect(screen.getByRole('heading', { name: 'About' })).toBeVisible();
  expect(screen.getByRole('heading', { name: /Repositories & resources/ })).toBeVisible();
  expect(screen.getByRole('heading', { name: 'How to work on it' })).toBeVisible();
  expect(screen.getByRole('link', { name: 'Products' })).toHaveAttribute('href', '/work/products');
  expect(screen.getByText(/Updated/)).toBeVisible();
});

test('an archived product is tagged', () => {
  mount([], { ...product, status: 'archived' });
  expect(screen.getByText('Archived')).toBeVisible();
});
