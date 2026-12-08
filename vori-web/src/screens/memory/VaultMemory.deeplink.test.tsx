/**
 * Search jumps into Memory (search design §4.4): `?note=<id>` opens that note,
 * `?tab=sessions&session=<id>` opens that session. An id that does not resolve
 * REFUSES — it never opens the first note or the first session in its place
 * (entity identity, ADR 0035) — and the params clear on close.
 */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { useWiredStore } from '../../store/wired';
import { renderWithProviders as render } from '../../testUtils';
import { VaultMemory } from './VaultMemory';

const data = vi.hoisted(() => ({ notes: [] as Array<Record<string, unknown>>, sessions: [] as Array<Record<string, unknown>> }));
vi.mock('../../connection/connection', () => ({ connection: { command: vi.fn(), act: vi.fn() } }));
vi.mock('../../connection/query', () => ({
  queryClient: { invalidateQueries: vi.fn() },
  useServerQuery: (name: string, params: Record<string, unknown> = {}) => {
    const ok = (value: unknown) => ({ data: value, isLoading: false, isFetching: false, error: null, refetch: vi.fn() });
    if (name === 'memory.note') {
      const entry = data.notes.find((n) => n.id === params.id);
      if (!entry) return { data: undefined, isLoading: false, isFetching: false, error: Object.assign(new Error(`no note ${String(params.id)}`), { code: 'not_found' }), refetch: vi.fn() };
      return ok({ frontmatter: { ...entry, kind: 'fact' }, body: `Readable prose for ${entry.title}.`, history: [], import_peers: 1 });
    }
    if (name === 'memory.note.history') return ok({ chain: [] });
    if (name === 'memory.tree') return ok({ entries: data.notes });
    if (name === 'memory.topics') return ok({ topics: [], added_this_week: 0, last_confirmed: '' });
    if (name === 'memory.recent') return ok({ entries: data.notes });
    if (name === 'memory.sessions') return ok({ sessions: data.sessions, has_more: false });
    return ok({ hits: [] });
  },
}));

const note = (id: string) => ({ id, title: `Note ${id}`, path: `decisions/${id}.md`, scope: 'decisions', status: 'active', note_kind: 'fact', tags: [], created: '2026-09-01', last_confirmed: '2026-09-01', confirmations: 1 });
const session = (id: string) => ({ session: id, text: `Summary of ${id}`, started: '2026-09-20T09:00:00Z', at: '2026-09-20T09:30:00Z', duration_s: 1800, turns: 3 });

function Where() { const l = useLocation(); return <output data-testid="where">{l.pathname}{l.search}</output>; }
const mount = (url: string) => render(<MemoryRouter initialEntries={[url]}><VaultMemory /><Where /></MemoryRouter>);

beforeEach(() => {
  sessionStorage.clear();
  data.notes = [note('first'), note('target')];
  data.sessions = [session('s1'), session('s2')];
  useWiredStore.setState({ ready: true, acts: new Set(['memory.forget']), slices: new Set(['memory_meta']), queries: new Set() });
});

describe('?note=', () => {
  test('opens exactly that note, not the first one', () => {
    mount('/memory?note=target');
    expect(screen.getByText('Readable prose for Note target.')).toBeVisible();
    expect(screen.queryByText('Readable prose for Note first.')).toBeNull();
  });

  test('closing clears the param and returns to the notes', () => {
    mount('/memory?note=target');
    fireEvent.click(screen.getByRole('button', { name: 'back to notes' }));
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/memory$/);
    expect(document.querySelector('.memory-note-pane')).toBeNull();
  });

  test('an id the server does not know refuses: a not-found pane, no note opened in its place', () => {
    mount('/memory?note=nope');
    expect(screen.getByRole('alert')).toHaveTextContent("That note isn't here any more.");
    expect(screen.queryByText(/Readable prose/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Back to notes' }));
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/memory$/);
  });
});

describe('?tab=sessions&session=', () => {
  test('opens the Sessions tab with that session in the reader', () => {
    mount('/memory?tab=sessions&session=s2&seq=4');
    expect(screen.getByRole('tab', { name: 'Sessions' })).toHaveAttribute('aria-selected', 'true');
    const cards = Array.from(document.querySelectorAll('[data-session-id]'));
    const open = (id: string) => cards.find((c) => c.getAttribute('data-session-id') === id)!.querySelector('button')!.getAttribute('aria-current');
    expect(open('s2')).toBe('true');
    expect(open('s1')).toBeNull();
  });

  test('closing the session clears the params', () => {
    mount('/memory?tab=sessions&session=s2&seq=4');
    const card = document.querySelector('[data-session-id="s2"] button') as HTMLElement;
    fireEvent.click(card);
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/memory\?tab=sessions$/);
  });

  test('a session id that is not in the list refuses and opens nothing', () => {
    mount('/memory?tab=sessions&session=ghost');
    expect(screen.getByRole('alert')).toHaveTextContent("isn't among the last 30 days");
    expect(document.querySelectorAll('[data-session-id] button[aria-expanded="true"]')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/memory\?tab=sessions$/);
  });

  test('without the params the page opens as before', () => {
    mount('/memory');
    expect(screen.getByRole('tab', { name: 'Notes' })).toHaveAttribute('aria-selected', 'true');
  });
});
