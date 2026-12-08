/**
 * Session notes read through the one note renderer: a handover written in
 * markdown shows headings and lists, not `#` / `**` / `-`, and the transcript
 * labels the engine's turns with the product name.
 */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { useWiredStore } from '../../store/wired';
import { renderWithProviders as render } from '../../testUtils';
import { VaultMemory } from './VaultMemory';

vi.mock('../../connection/connection', () => ({ connection: { command: vi.fn(), act: vi.fn() } }));
vi.mock('../../connection/query', () => ({
  queryClient: { invalidateQueries: vi.fn() },
  useServerQuery: (name: string) => {
    const ok = (value: unknown) => ({ data: value, isLoading: false, isFetching: false, error: null, refetch: vi.fn() });
    if (name === 'memory.sessions') return ok({ sessions: [{ session: 's1', text: 'Summary', started: '2026-09-20T09:00:00Z', at: '2026-09-20T09:30:00Z', duration_s: 60, turns: 2, has_handover: true }], has_more: false });
    if (name === 'memory.session.handover') return ok({ session: 's1', at: '', text: '# Where we stopped\n\n- **Fix** the sidebar\n- ship it' });
    if (name === 'memory.session.transcript') return ok({ session: 's1', has_more: false, turns: [
      { who: 'user', at: '1', text: 'hello' }, { who: 'vori', at: '2', text: 'a **bold** reply' }] });
    return ok({ entries: [], topics: [], hits: [] });
  },
}));

beforeEach(() => {
  sessionStorage.clear();
  useWiredStore.setState({ ready: true, acts: new Set(), slices: new Set(['memory_meta']), queries: new Set() });
});

test('handover renders as markdown and speakers use the product name', () => {
  render(<MemoryRouter initialEntries={['/memory?tab=sessions']}><VaultMemory /></MemoryRouter>);
  fireEvent.click(screen.getByText('Summary'));
  expect(document.querySelector('[data-note-body] [data-h="1"]')?.textContent).toBe('Where we stopped');
  expect(screen.getAllByRole('listitem')).toHaveLength(2);
  expect(document.body.textContent).not.toContain('# Where');
  expect(document.body.textContent).not.toContain('**');
  expect(screen.getByText('Ginu')).toBeVisible();
  expect(screen.queryByText('vori')).toBeNull();
});

test('choosing a session opens a reader beside the list, not an inline expansion', () => {
  render(<MemoryRouter initialEntries={['/memory?tab=sessions']}><VaultMemory /></MemoryRouter>);
  const split = document.querySelector('.vori-split') as HTMLElement;
  expect(split.dataset.open).toBe('false');
  const row = screen.getByText('Summary').closest('button') as HTMLElement;
  fireEvent.click(row);
  expect(split.dataset.open).toBe('true');
  // the session is read in the reader pane, outside the list column
  const reader = document.querySelector('.vori-split-reader') as HTMLElement;
  expect(reader.querySelector('[data-note-body]')).not.toBeNull();
  expect(document.querySelector('.vori-split-list [data-note-body]')).toBeNull();
  expect(row.getAttribute('aria-current')).toBe('true');
  expect(row.className).toContain('vori-selection');
  // closing returns to the full-width list
  fireEvent.click(screen.getByRole('button', { name: /Close session|Back to sessions/ }));
  expect(split.dataset.open).toBe('false');
  expect(reader.hasAttribute('inert')).toBe(true);
});

test('sessions are one compact row each, in the same dated card pattern as the dreamer passes', () => {
  render(<MemoryRouter initialEntries={['/memory?tab=sessions']}><VaultMemory /></MemoryRouter>);
  const panel = document.querySelector('#memory-panel-sessions') as HTMLElement;
  expect(panel.querySelector('section.memory-chronology h3.memory-day-heading')).not.toBeNull();
  const rowEl = panel.querySelector('[data-session-id="s1"]') as HTMLElement;
  expect(rowEl.querySelector('button')).not.toBeNull();
  expect(rowEl.querySelectorAll('button')).toHaveLength(1);
  expect(panel.textContent).not.toContain('View session');
});

test('the Memory page itself never scrolls: each pane owns its own scroll', () => {
  render(<MemoryRouter initialEntries={['/memory?tab=sessions']}><VaultMemory /></MemoryRouter>);
  const page = document.querySelector('.memory-screen') as HTMLElement;
  expect(page.className).toContain('overflow-hidden');
  expect(page.className).not.toContain('overflow-y-auto');
  // the tab panels clip on desktop; the phone scrolls the one stacked column
  for (const id of ['notes', 'sessions', 'dreamer']) {
    expect(document.querySelector(`#memory-panel-${id}`)!.className).toContain('overflow-hidden');
  }
});
