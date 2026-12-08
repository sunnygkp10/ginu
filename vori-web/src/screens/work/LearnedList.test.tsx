import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { WorkLearnedNote } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { LearnedList } from './LearnedList';

const q = vi.hoisted(() => ({ rows: undefined as unknown, error: null as unknown, calls: [] as Array<[string, unknown]> }));
vi.mock('../../connection/query', () => ({
  useServerQuery: (name: string, params: unknown) => {
    q.calls.push([name, params]);
    if (name === 'work.learned') return { data: q.rows, error: q.error, isLoading: false };
    return { data: { body: `Body of ${(params as { id: string }).id}` }, error: null, isLoading: false };
  },
}));
vi.mock('../../scratchpad/MarkdownView', () => ({ default: ({ text }: { text: string }) => <span>{text}</span> }));

const note = (i: number, kind: 'decision' | 'convention' = 'decision'): WorkLearnedNote => ({ id: `n${i}`, kind, title: `Title ${i}`, summary: '', confirmed_at: `2026-11-${String(i).padStart(2, '0')}` });
beforeEach(() => { q.rows = []; q.error = null; q.calls = []; });
const mount = () => render(<MemoryRouter><LearnedList scope="projects/retry" /></MemoryRouter>);

test('asks work.learned for the scope and lists kind, title and date', () => {
  q.rows = [note(3), note(2, 'convention')];
  mount();
  expect(q.calls[0]).toEqual(['work.learned', { scope: 'projects/retry', limit: 100 }]);
  expect(screen.getByText('Decision')).toBeVisible();
  expect(screen.getByText('Convention')).toBeVisible();
  expect(screen.getByText('2026-11-03')).toBeVisible();
});

test('a row expands to the note body, read by id', () => {
  q.rows = [note(1)];
  mount();
  expect(screen.queryByText('Body of n1')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /Title 1/ }));
  expect(screen.getByText('Body of n1')).toBeVisible();
  expect(q.calls).toContainEqual(['memory.note', { id: 'n1' }]);
});

test('ten rows, then Show all N', () => {
  q.rows = Array.from({ length: 13 }, (_, i) => note(i + 1));
  mount();
  expect(screen.getAllByRole('button', { name: /Title/ })).toHaveLength(10);
  fireEvent.click(screen.getByRole('button', { name: 'Show all 13' }));
  expect(screen.getAllByRole('button', { name: /Title/ })).toHaveLength(13);
});

test('empty says how to record one; the only link out is Open in Memory', () => {
  mount();
  expect(screen.getByText(/Nothing recorded yet/)).toBeVisible();
  expect(screen.getAllByRole('link').map((a) => [a.textContent, a.getAttribute('href')])).toEqual([['Open in Memory', '/memory']]);
});

test('a backend that does not serve the query renders nothing instead of "nothing recorded"', () => {
  q.rows = undefined;
  const { container } = mount();
  expect(container).toBeEmptyDOMElement();
});
