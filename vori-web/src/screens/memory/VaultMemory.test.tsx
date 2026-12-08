import {fireEvent, screen, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach, expect, test, vi} from 'vitest';
import {renderWithProviders as render} from '../../testUtils';
import {useWiredStore} from '../../store/wired';
import {VaultMemory, foldRoutine, recentNotes} from './VaultMemory';
type PassRowT = Parameters<typeof foldRoutine>[0][number];

const data = vi.hoisted(() => ({entries: [] as Array<Record<string, unknown>>, error: false, loading: false, command: vi.fn()}));
vi.mock('../../connection/connection', () => ({connection: {command: (...args: unknown[]) => data.command(...args)}}));
vi.mock('../../connection/query', () => ({
 queryClient: {invalidateQueries: vi.fn()},
 useServerQuery: (name: string, params: {id?: string} = {}) => {
  const entry = data.entries.find(e => e.id === params.id);
  const value = name === 'memory.tree' ? {entries: data.entries}
   : name === 'memory.note' && entry ? {frontmatter: {...entry, kind: entry.note_kind}, body: `Readable prose for ${entry.title}.`, history: []}
   : name === 'memory.note.history' ? {chain: entry ? [entry] : []}
   : name === 'memory.sessions' ? {sessions: []} : {hits: []};
  return {data: data.error || data.loading ? undefined : value, isLoading: data.loading, error: data.error ? Error('Offline') : null, refetch: vi.fn()};
 },
}));
type Entry = Parameters<typeof recentNotes>[0][number];
const note = (id: string, stamp: string, status = 'active'): Entry => ({id, title: `Note ${id}`, path: `decisions/${id}.md`, scope: 'decisions', status, note_kind: 'fact', tags: [], created: stamp, last_confirmed: stamp, confirmations: 1});
const mount = () => render(<MemoryRouter><VaultMemory /></MemoryRouter>);
beforeEach(() => {
 sessionStorage.clear(); data.error = false; data.loading = false; data.command.mockReset();
 data.entries = [note('older', '2026-08-01'), note('newer', '2026-09-01'), note('retired', '2026-09-20', 'superseded')].map(n => ({...n}));
 useWiredStore.setState({ready: true, acts: new Set(['memory.forget']), slices: new Set(['memory_meta'])});
});
test('recent notes are confirmed, active, newest first, bounded, and do not mutate the tree', () => {
 const entries = [note('a', '2026-08-01'), note('b', '2026-09-01'), note('dead', '2026-09-21', 'dead'), {...note('guess', '2026-09-22'), confirmations: 0}];
 expect(recentNotes(entries).map(n => n.id)).toEqual(['b', 'a']);
 expect(recentNotes(entries, 1).map(n => n.id)).toEqual(['b']);
 expect(entries[0].id).toBe('a');
});
test('a vault with only unconfirmed notes still has something truthful to read', () => {
 data.entries = [{...note('guess', '2026-09-22'), confirmations: 0, note_kind: 'assumption'}];
 mount();
 expect(screen.getByText('recent notes')).toBeVisible();
 expect(screen.getByText(/\(assumed\) — unconfirmed/)).toBeVisible();
 expect(screen.getByText('Note guess')).toBeVisible();
});
test('arrival shows actual note prose before any click, with no write', () => {
 mount(); expect(screen.getByText('recently confirmed')).toBeVisible();
 expect(screen.getAllByText('Note newer').length).toBeGreaterThan(0);
 expect(screen.queryByText('Pick a note, or search.')).toBeNull();
 expect(screen.queryByText('Note retired')).toBeNull();
 expect(data.command).not.toHaveBeenCalled();
});
test('opening a preview selects the same note in the tree; back returns to recent prose', () => {
 mount(); fireEvent.click(document.querySelector('[data-note-card-id] button') as HTMLElement);
 const selected = document.querySelector('.memory-note-row[aria-current=true]')!;
 expect(selected).toHaveTextContent('Note newer');
 expect(document.querySelector('.memory-note-pane')).toHaveTextContent('Readable prose for Note newer.');
 fireEvent.click(screen.getByRole('button', {name: 'back to recent notes'}));
 expect(screen.getByText('recently confirmed')).toBeVisible();
 expect(document.querySelector('.memory-note-row[aria-current]')).toBeNull();
});
test('scope controls are sentence-case headings and still collapse', () => {
 mount(); const group = screen.getByRole('button', {name: /Decisions 2/});
 expect(group).toHaveAttribute('aria-expanded', 'true');
 fireEvent.click(group); expect(group).toHaveAttribute('aria-expanded', 'false');
 expect(document.querySelectorAll('.memory-note-row')).toHaveLength(0);
});
test('forget still requires confirmation and sends exactly the selected immutable id', () => {
 mount(); fireEvent.click(document.querySelector('[data-note-card-id] button') as HTMLElement);
 fireEvent.click(screen.getByRole('button', {name: 'Forget note'})); expect(data.command).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button', {name: 'Sure? Forget it'}));
 expect(data.command).toHaveBeenCalledWith('memory.forget', {id: 'newer'}, expect.any(Function));
});
test('loading and failed queries never pretend the vault is empty', () => {
 data.loading = true; const view = mount(); expect(screen.getByText('Reading your memory…')).toBeVisible();
 data.loading = false; data.error = true; view.rerender(<MemoryRouter><VaultMemory /></MemoryRouter>);
 expect(screen.getByText(/Memory could not be loaded/)).toBeVisible();
 expect(screen.queryByRole('heading', {name: 'Nothing here yet'})).toBeNull();
});
test('a vault with no active notes shows the real getting-started state', () => {
 data.entries = [{...note('retired', '2026-09-20', 'dead')}]; mount();
 expect(screen.getByRole('heading', {name: 'Nothing here yet'})).toBeVisible();
 expect(within(screen.getByRole('tabpanel', {name: 'Notes'})).queryByText('Recently confirmed')).toBeNull();
});
test('a degraded pass keeps its own line instead of folding into "routine"', () => {
 // The dreamer holds its read offsets back when part of the window never
 // reached the model. Such a pass writes nothing and queues nothing, so
 // the fold would swallow it — and the whole point of the status is that
 // a pass which quietly did not do its job must not read as routine.
 const pass = (id: string, status: PassRowT['status']): PassRowT =>
  ({id, finished: '2026-09-22T10:00:00Z', verdict: 'routine', counts: {}, attention_items: 0, status});
 const items = foldRoutine([pass('degraded', 'degraded'), pass('quiet', 'ok')]);
 expect(items.filter(i => i.kind === 'pass').map(i => (i as {row: PassRowT}).row.id)).toEqual(['degraded']);
 expect(items.filter(i => i.kind === 'routine').flatMap(i => (i as {rows: PassRowT[]}).rows.map(r => r.id))).toEqual(['quiet']);
});
