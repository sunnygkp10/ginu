import { beforeEach, expect, test, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useProjects } from '../../store/slices';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import { WorkScreen } from './WorkScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
beforeEach(() => {
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({ projects: 1 });
  useProjects.getState().apply({ projects: [], products: [], active: '' }, 1);
});
function mount(path: string) {
  return render(<MemoryRouter initialEntries={[path]}><Routes>
    <Route path="/work/:child/:slug?" element={<WorkScreen />} />
  </Routes></MemoryRouter>);
}
test('an unresolved project id reports the missing entity even when the collection is empty', () => {
  mount('/work/projects/missing-id');
  expect(screen.getByRole('heading', { name: 'Project unavailable' })).toBeVisible();
  expect(screen.queryByRole('status', { name: 'Loading work' })).not.toBeInTheDocument();
  expect(screen.queryByText('No projects yet')).not.toBeInTheDocument();
});
test('a missing project never falls back to an unrelated available project', () => {
  useProjects.getState().apply({ products: [], active: '', projects: [{ slug: 'other', name: 'Other effort', status: 'active', updated_at: 1 } as WorkProject] }, 2);
  mount('/work/projects/missing-id');
  expect(screen.getByRole('heading', { name: 'Project unavailable' })).toBeVisible();
  expect(screen.queryByText('Other effort')).not.toBeInTheDocument();
});
test('the bare projects route is a list page: it never jumps into the first project', () => {
  useProjects.getState().apply({ products: [], active: '', projects: [{ slug: 'first', name: 'First effort', status: 'active', updated_at: 5 } as WorkProject] }, 2);
  mount('/work/projects');
  expect(screen.getByRole('heading', { name: 'Projects' })).toBeVisible();
  expect(screen.getByRole('link', { name: /First effort/ })).toHaveAttribute('href', '/work/projects/first');
  expect(screen.queryByText('Project unavailable')).not.toBeInTheDocument();
});
test('the bare products route is a list page too', () => {
  useProjects.getState().apply({ projects: [], active: '', products: [{ slug: 'relay', name: 'Relay', status: 'active' } as WorkProduct] }, 2);
  mount('/work/products');
  expect(screen.getByRole('heading', { name: 'Products' })).toBeVisible();
  expect(screen.getByRole('link', { name: /Relay/ })).toHaveAttribute('href', '/work/products/relay');
});
test('an unresolved product id is not a new product form', () => {
  mount('/work/products/missing-id');
  expect(screen.getByRole('heading', { name: 'Product unavailable' })).toBeVisible();
});
