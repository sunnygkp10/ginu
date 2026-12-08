import { beforeEach, expect, test, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection, QueryError } from '../../connection/connection';
import { queryClient } from '../../connection/query';
import { useLive } from '../../store/live';
import { useMemoryMeta, useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { LibraryScreen, shortAgo } from './LibraryScreen';

vi.mock('../../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn() },
  QueryError: class QueryError extends Error {
    constructor(public code: string, message: string) { super(message); }
  },
}));

const bp = vi.hoisted(() => ({ desktop: false }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));

const project = (slug: string, changes: Partial<WorkProject> = {}): WorkProject => ({
  slug, name: slug, product: '', problem: '', status: 'active', stage: 'design',
  stage_label: '', updated_at: 1, learned: { total: 0, decisions: 0, conventions: 0 },
  stages: {
    research: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    requirements: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    design: { exists: true, state: 'draft', fact: '', updated_at: 1 },
    tasks: { exists: false, state: 'none', fact: '', updated_at: 1 },
  },
  tasks: { open: 4, done: 3, board_open: 0, rows: [] },
  ...changes,
}) as WorkProject;

const putProjects = (active = 'phone-nav') => act(() => {
  useProjects.getState().apply({
    products: [{ slug: 'p1' }, { slug: 'p2' }] as never,
    projects: [project('phone-nav', { name: 'Phone navigation' }), project('b'), project('c', { status: 'archived' })],
    active,
  }, 1);
});
const meta = (changes: Record<string, unknown> = {}) => ({
  files: [], incognito: false, assumptions_unconfirmed: 0, unreconciled: 0, embedding: {},
  counts: { 'about-me': 2, products: 3, conventions: 4, decisions: 100, projects: { a: 60, b: 45 } },
  last_write: { at: new Date(Date.now() - 2 * 3600_000).toISOString() },
  dreamer: { status: 'idle' },
  ...changes,
});
const putMeta = (changes?: Record<string, unknown>) => act(() => {
  useMemoryMeta.getState().apply(meta(changes) as never, 1);
});
const card = (name: string) => document.querySelector(`[data-hub-card="${name}"]`) as HTMLElement;
const view = () => render(<MemoryRouter><LibraryScreen /></MemoryRouter>);

type Answer = (name: string) => unknown;
const answerWith = (fn: Answer) => vi.mocked(connection.query).mockImplementation(((name: string) =>
  Promise.resolve(fn(name))) as never);

const TOPICS = { topics: [], added_this_week: 6, last_confirmed: '' };
const RECENT = { entries: [
  { title: 'Kokoro stays as the voice', last_confirmed: new Date(Date.now() - 2 * 3600_000).toISOString() },
  { title: 'Develop often, deploy rarely', last_confirmed: new Date(Date.now() - 26 * 3600_000).toISOString() },
] };

beforeEach(() => {
  vi.clearAllMocks();
  queryClient.clear();
  bp.desktop = false;
  useLive.setState({ conn: 'live' });
  useProjects.setState({ version: -1, gap: false });
  useMemoryMeta.setState({ version: -1, gap: false });
  useWiredStore.setState({
    ready: true, slices: new Set(['projects', 'memory_meta']), acts: new Set(),
    queries: new Set(['memory.topics', 'memory.recent']),
  });
  answerWith((name) => (name === 'memory.topics' ? TOPICS : RECENT));
});

test('both cards load before their slices arrive; no number is drawn', () => {
  view();
  expect(screen.getByRole('status', { name: 'Loading Work' })).toBeTruthy();
  expect(screen.getByRole('status', { name: 'Loading Memory' })).toBeTruthy();
  expect(document.querySelectorAll('[data-hub-number]').length).toBe(0);
});

test('Work: the project active for voice, its stage and tasks, then the counts', () => {
  view();
  putProjects();
  const c = card('work');
  expect(c.getAttribute('href')).toBe('/work/projects');
  expect(c.textContent).toContain('Phone navigation');
  expect(c.textContent).toContain('active for voice · design · 3 of 7 tasks');
  expect(c.textContent).toContain('2 products · 2 active projects');
});

test('Work: no active project says so; an unresolvable slug is not guessed at', () => {
  view();
  putProjects('');
  expect(card('work').textContent).toContain('No project active for voice');
  putProjects('ghost');
  expect(card('work').textContent).toContain('The active project is not in the list');
  expect(card('work').textContent).not.toContain('Phone navigation ');
});

test('Memory: the slice alone is a whole card — total, last update, dreamer phase', () => {
  answerWith(() => new Promise(() => {}));
  view();
  putMeta();
  const c = card('memory');
  expect(c.getAttribute('href')).toBe('/memory');
  expect(c.querySelector('[data-hub-number]')!.textContent).toBe('214');
  expect(c.textContent).toContain('last updated 2h ago · dreamer idle');
  // the query clauses are loading, not blank and not guessed
  expect(screen.getByRole('status', { name: 'Loading added this week' })).toBeTruthy();
  expect(screen.getByRole('status', { name: 'Loading recent notes' })).toBeTruthy();
  expect(c.textContent).not.toContain('added this week');
});

test('Memory: the two queries add the weekly count and the two newest notes', async () => {
  view();
  putMeta();
  await waitFor(() => expect(card('memory').textContent).toContain('214notes · 6 added this week'));
  const c = card('memory');
  expect(c.textContent).toContain('Kokoro stays as the voice');
  expect(c.textContent).toContain('Develop often, deploy rarely');
  expect(c.textContent).toContain('2h');
  expect(c.textContent).toContain('1d');
  expect(vi.mocked(connection.query)).toHaveBeenCalledWith('memory.recent', { limit: 2 });
  expect(screen.queryByRole('status', { name: 'Loading added this week' })).toBeNull();
});

test('Memory: a server that does not serve the queries still shows the floor', async () => {
  useWiredStore.setState({ queries: new Set() });
  view();
  putMeta();
  await Promise.resolve();
  const c = card('memory');
  expect(c.querySelector('[data-hub-number]')!.textContent).toBe('214');
  expect(c.textContent).not.toContain('added this week');
  expect(screen.queryByRole('status', { name: 'Loading added this week' })).toBeNull();
  expect(vi.mocked(connection.query)).not.toHaveBeenCalled();
});

test('Memory: a failed query leaves the floor, not an old number', async () => {
  vi.mocked(connection.query).mockRejectedValue(new QueryError('not_found', 'boom'));
  view();
  putMeta();
  await waitFor(() => expect(screen.queryByRole('status', { name: 'Loading added this week' })).toBeNull(), { timeout: 3000 });
  expect(card('memory').textContent).not.toContain('added this week');
  expect(card('memory').querySelector('[data-hub-number]')!.textContent).toBe('214');
});

test('Memory: counts the backend never sent are not drawn as zero', () => {
  view();
  putMeta({ counts: {}, last_write: {}, dreamer: {} });
  expect(card('memory').querySelector('[data-hub-number]')).toBeNull();
});

test('a dropped link hides the query numbers', async () => {
  view();
  putMeta();
  await waitFor(() => expect(card('memory').textContent).toContain('6 added this week'));
  act(() => useLive.setState({ conn: 'reconnecting' } as never));
  expect(card('memory').textContent).not.toContain('added this week');
});

test('shortAgo reads minutes, hours, days', () => {
  const now = Date.parse('2026-10-06T12:00:00Z');
  expect(shortAgo('2026-10-06T11:59:50Z', now)).toBe('just now');
  expect(shortAgo('2026-10-06T11:15:00Z', now)).toBe('45m');
  expect(shortAgo('2026-10-06T09:00:00Z', now)).toBe('3h');
  expect(shortAgo('2026-10-04T12:00:00Z', now)).toBe('2d');
  expect(shortAgo('', now)).toBe('');
});

test('desktop is redirected, not drawn', () => {
  bp.desktop = true;
  view();
  expect(document.querySelector('[data-hub-card]')).toBeNull();
});
