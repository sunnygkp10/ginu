import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import type { WorkProduct } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { ProjectCreateDialog } from './ProjectCreateDialog';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const learned = { total: 0, decisions: 0, conventions: 0 };
const prod = (slug: string, name: string, status = 'active'): WorkProduct => ({ slug, name, description: '', status, artifacts: [], build_test: '', guidelines: '', projects_open: 0, projects: [], learned, updated_at: 1 });
const products = [prod('relay', 'Relay'), prod('old', 'Old one', 'archived')];

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }
function mount(product = '', onClose = vi.fn()) {
  render(<MemoryRouter initialEntries={['/work/projects']}><Routes><Route path="*" element={<><ProjectCreateDialog open onClose={onClose} products={products} product={product} /><Where /></>} /></Routes></MemoryRouter>);
  return onClose;
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(connection.act).mockImplementation((_n, _p, cb) => { cb?.(true, '', { result: 'new-slug' } as never); return ''; });
});

test('standalone is the first option and the default; an archived product is not offered', () => {
  mount();
  expect(document.querySelector('select')).toBeNull();
  const trigger = screen.getByRole('combobox', { name: 'Product' });
  expect(trigger).toHaveTextContent('No product — standalone');
  fireEvent.click(trigger);
  expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['No product — standalone', 'Relay']);
});

test('creating standalone sends product "" and opens the new project', () => {
  const onClose = mount();
  fireEvent.change(screen.getByLabelText('Project name'), { target: { value: ' Retry migration ' } });
  fireEvent.change(screen.getByLabelText('Problem statement'), { target: { value: 'Move it' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create' }));
  expect(connection.act).toHaveBeenCalledWith('project_create', { name: 'Retry migration', product: '', problem: 'Move it' }, expect.any(Function));
  expect(onClose).toHaveBeenCalled();
  expect(screen.getByTestId('at')).toHaveTextContent('/work/projects/new-slug');
});

test('the filtered product is preselected and can be changed at creation', () => {
  mount('relay');
  expect(screen.getByRole('combobox', { name: 'Product' })).toHaveTextContent('Relay');
  fireEvent.change(screen.getByLabelText('Project name'), { target: { value: 'In relay' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create' }));
  expect(connection.act).toHaveBeenCalledWith('project_create', { name: 'In relay', product: 'relay', problem: '' }, expect.any(Function));
});

test('a refusal stays in the dialog', () => {
  vi.mocked(connection.act).mockImplementation((_n, _p, cb) => { cb?.(false, 'Name taken', undefined); return ''; });
  const onClose = mount();
  fireEvent.change(screen.getByLabelText('Project name'), { target: { value: 'x' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Name taken');
  expect(onClose).not.toHaveBeenCalled();
});

test('Create is off until there is a name', () => {
  mount();
  expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
});
