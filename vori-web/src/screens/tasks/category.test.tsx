import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';

const acts: Array<[string, unknown]> = [];
vi.mock('../../connection/connection', () => ({
  connection: {
    act: (name: string, params: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
      acts.push([name, params]);
      if (name === 'task_categories') cb?.(true, '', { categories: ['Personal', 'Work', 'Ginu'] });
      else cb?.(true, '');
      return 'rid';
    },
    query: vi.fn(),
  },
}));
vi.mock('../../store/wired', () => ({
  useWired: () => ({ wired: true }),
  useWiredStore: (sel: (s: unknown) => unknown) => sel({ queries: new Set() }),
}));

import { CategoryChip, CategoryPicker, useCategoryFilter } from './category';

const rec = (over: Partial<AgentRecord> = {}) => ({ label: 't', status: 'queued', ...over }) as AgentRecord;

function Probe() {
  const f = useCategoryFilter();
  const loc = useLocation();
  return (
    <div>
      <span data-testid="url">{loc.search}</span>
      <span data-testid="m-work">{String(f.matches(rec({ category: 'Work' })))}</span>
      <span data-testid="m-none">{String(f.matches(rec()))}</span>
      <button onClick={() => f.toggle('Work')}>toggle</button>
      <button onClick={() => f.clear()}>clear</button>
    </div>
  );
}

describe('category tag', () => {
  it('shows a chip only when tagged', () => {
    const { container, rerender } = render(<CategoryChip r={rec()} />);
    expect(container.textContent).toBe('');
    rerender(<CategoryChip r={rec({ category: 'Ginu', category_by: 'user' })} />);
    expect(screen.getByText('Ginu').getAttribute('title')).toMatch(/set by you/);
  });

  it('the picker sends the chosen tag, and "No category" clears it', () => {
    acts.length = 0;
    render(<CategoryPicker r={rec({ category: 'Work' })} />);
    fireEvent.click(screen.getByRole('combobox', { name: 'Category' }));
    fireEvent.click(screen.getByRole('option', { name: 'Ginu' }));
    expect(acts).toContainEqual(['task_category', { label: 't', category: 'Ginu' }]);
    fireEvent.click(screen.getByRole('combobox', { name: 'Category' }));
    fireEvent.click(screen.getByRole('option', { name: 'No category' }));
    expect(acts).toContainEqual(['task_category', { label: 't', category: '' }]);
  });

  it('the filter lives in ?category=, drops the page, and untagged is `none`', () => {
    render(<MemoryRouter initialEntries={['/tasks?page=3']}><Probe /></MemoryRouter>);
    expect(screen.getByTestId('m-none').textContent).toBe('true');
    fireEvent.click(screen.getByText('toggle'));
    expect(screen.getByTestId('url').textContent).toBe('?category=Work');
    expect(screen.getByTestId('m-work').textContent).toBe('true');
    expect(screen.getByTestId('m-none').textContent).toBe('false');
    fireEvent.click(screen.getByText('clear'));
    expect(screen.getByTestId('url').textContent).toBe('');
  });
});
