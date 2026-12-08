import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useWiredStore } from '../../store/wired';
import { useExtActivity, useExtensions, useMemoryMeta } from '../../store/slices';
import { VaultMemory } from './VaultMemory';

// The paged Notes tab, the dreamer's phase surfacing, its trigger config
// panel, and the button-spinner behaviour that goes with all three
// (memorypage: memory screen scale fix, ~257+ notes must never mean the
// browser fetches every one of them).

const data = vi.hoisted(() => ({
  entries: [] as Array<Record<string, unknown>>,
  topics: [] as Array<{ topic: string; count: number }>,
  recent: [] as Array<Record<string, unknown>>,
  sessions: [] as Array<Record<string, unknown>>,
  passes: [] as Array<Record<string, unknown>>,
  command: vi.fn(),
  act: vi.fn(),
  pendingPage: false,
  pendingTopic: '',
}));

vi.mock('../../connection/connection', () => ({
  connection: {
    command: (...args: unknown[]) => data.command(...args),
    act: (...args: unknown[]) => data.act(...args),
  },
}));

function paginate(entries: Array<Record<string, unknown>>, topic: string, limit: number, cursor?: string) {
  const filtered = entries.filter((e) => {
    const scope = String(e.scope);
    return e.status !== 'superseded' && e.status !== 'dead'
      && (scope === topic || scope.startsWith(`${topic}/`));
  });
  let start = 0;
  if (cursor) {
    const idx = filtered.findIndex((e) => e.id === cursor);
    if (idx < 0) return null;
    start = idx + 1;
  }
  const page = filtered.slice(start, start + limit);
  const hasMore = start + limit < filtered.length;
  return { entries: page, has_more: hasMore, cursor: hasMore ? (page[page.length - 1]?.id as string) : null };
}

// every paged request the screen makes, so a test can see only a page is ever asked for
const calls: Array<{ name: string; params: Record<string, unknown> }> = [];

vi.mock('../../connection/query', () => ({
  queryClient: { invalidateQueries: vi.fn() },
  useServerQuery: (name: string, params: Record<string, unknown> = {}) => {
    const entry = data.entries.find((e) => e.id === params.id);
    if (name === 'memory.tree' && params.topic
      && (data.pendingTopic === params.topic || (data.pendingPage && params.cursor))) {
      return { data: undefined, isLoading: true, isFetching: true, error: null, refetch: vi.fn() };
    }
    let value: unknown;
    if (name === 'memory.tree' && params.topic) {
      value = paginate(data.entries, String(params.topic), Number(params.limit ?? 20), params.cursor as string | undefined);
      if (value === null) {
        return { data: undefined, isLoading: false, isFetching: false, error: new Error('unknown cursor'), refetch: vi.fn() };
      }
    } else if (name === 'memory.tree') {
      value = { entries: data.entries };
    } else if (name === 'memory.topics') {
      value = { topics: data.topics, added_this_week: 0, last_confirmed: '' };
    } else if (name === 'memory.recent') {
      calls.push({ name, params });
      const off = Number(params.offset ?? 0);
      value = { entries: data.recent.slice(off, off + Number(params.limit ?? 20)), total: data.recent.length };
    } else if (name === 'memory.note' && entry) {
      value = { frontmatter: { ...entry, kind: entry.note_kind }, body: `Readable prose for ${entry.title}.`, history: [], import_peers: 1 };
    } else if (name === 'memory.note.history') {
      value = { chain: entry ? [entry] : [] };
    } else if (name === 'memory.sessions') {
      calls.push({ name, params });
      const n = Number(params.n ?? 20);
      const off = Number(params.offset ?? 0);
      value = { sessions: data.sessions.slice(off, off + n), has_more: off + n < data.sessions.length, total: data.sessions.length };
    } else if (name === 'dreamer.passes') {
      value = { passes: data.passes, has_more: false, cursor: null };
    } else {
      value = { hits: [] };
    }
    return { data: value, isLoading: false, isFetching: false, error: null, refetch: vi.fn() };
  },
}));

const note = (id: string, stamp: string, scope = 'decisions', status = 'active') => ({
  id, title: `Note ${id}`, path: `${scope}/${id}.md`, scope, status, note_kind: 'fact',
  tags: [], created: stamp, last_confirmed: stamp, confirmations: 1,
});

const mount = () => render(<MemoryRouter><VaultMemory /></MemoryRouter>);

function goToDreamerTab() {
  fireEvent.click(screen.getByRole('tab', { name: 'Dreamer' }));
}

beforeEach(() => {
  sessionStorage.clear();
  data.command.mockReset();
  data.act.mockReset();
  data.entries = Array.from({ length: 25 }, (_, i) => note(`d${i}`, `2026-09-${String(i + 1).padStart(2, '0')}T00:00:00Z`));
  data.entries.push(note('a0', '2026-09-01T00:00:00Z', 'about-me'));
  data.topics = [
    { topic: 'about-me', count: 1 }, { topic: 'conventions', count: 0 },
    { topic: 'decisions', count: 25 }, { topic: 'products', count: 0 },
    { topic: 'projects', count: 0 },
  ];
  data.recent = [note('d24', '2026-09-25T00:00:00Z')];
  data.sessions = [];
  data.passes = [];
  data.pendingPage = false;
  data.pendingTopic = '';
  useWiredStore.setState({
    ready: true,
    acts: new Set(['memory.forget', 'dreamer.run', 'dreamer.cancel', 'trigger_verb']),
    slices: new Set(['memory_meta', 'extensions', 'ext_activity']),
    queries: new Set(['memory.tree', 'memory.note', 'memory.topics', 'memory.recent']),
  });
  useMemoryMeta.setState({ data: { ...useMemoryMeta.getState().data, dreamer: {} } });
  useExtensions.setState({ data: { ...useExtensions.getState().data, triggers: [] } });
  useExtActivity.setState({ data: { ...useExtActivity.getState().data, triggers: [] } });
});

const topicBtn = (name: string | RegExp) => within(document.querySelector('.memory-library nav') as HTMLElement).getByRole('button', { name });

test('the left nav lists only topics and counts — no note rows until one is chosen', () => {
  mount();
  expect(topicBtn(/Decisions/)).toHaveTextContent('25');
  expect(topicBtn(/About you/)).toHaveTextContent('1');
  expect(document.querySelectorAll('.memory-note-row')).toHaveLength(0);
  expect(screen.getByText('recently confirmed')).toBeVisible();
});

test('choosing a topic pages 20 notes at a time with the shared pager, never Load more', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  expect(screen.getByText('decisions')).toBeVisible();
  const firstPage = document.querySelectorAll('[data-note-card-id]');
  expect(firstPage).toHaveLength(20);
  const firstCard = document.querySelector('[data-note-card-id="d0"]');
  expect(firstCard).toHaveTextContent('Note d0');
  expect(screen.queryByRole('button', { name: /Load more/ })).toBeNull();
  expect(screen.getByText('Page 1 of 2')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  // page 2 replaces page 1 — 5 notes, not 25 — and the first page is not kept in the DOM
  expect(document.querySelectorAll('[data-note-card-id]')).toHaveLength(5);
  expect(document.querySelector('[data-note-card-id="d0"]')).toBeNull();
  expect(screen.getByText('Page 2 of 2')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Previous page' }));
  expect(document.querySelectorAll('[data-note-card-id]')).toHaveLength(20);
  expect(firstCard).not.toBeNull();
});

test('a cursor the server refuses reloads the first page with a notice, never duplicate rows', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  expect(document.querySelectorAll('[data-note-card-id]')).toHaveLength(20);
  // The last note of page 1 is forgotten before "Load more" is pressed.
  data.entries = data.entries.filter((e) => e.id !== 'd19');
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByRole('status')).toHaveTextContent(/reloaded from the top/);
  const ids = Array.from(document.querySelectorAll('[data-note-card-id]')).map((n) => n.getAttribute('data-note-card-id'));
  expect(ids).toHaveLength(20);
  expect(new Set(ids).size).toBe(20);
});

test('the pager holds both buttons while its page is in flight', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  data.pendingPage = true;
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  // while the page is in flight both pager buttons are held
  expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
});

test('topic changes keep the previous cards in place until the next topic is ready', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  const firstCard = document.querySelector('[data-note-card-id="d0"]');
  data.pendingTopic = 'about-me';
  fireEvent.click(topicBtn(/About you/));
  expect(screen.getByText('decisions')).toBeVisible();
  expect(document.querySelector('[data-note-card-id="d0"]')).toBe(firstCard);
  expect(screen.getByRole('region', { name: /decisions/i })).toHaveAttribute('aria-busy', 'true');
});

test('Recently confirmed is selected by default and returns from a topic', () => {
  mount();
  const recent = topicBtn('Recently confirmed');
  expect(recent).toHaveAttribute('aria-current', 'true');
  const btn = topicBtn(/Decisions/);
  fireEvent.click(btn);
  expect(screen.getByText('decisions')).toBeVisible();
  fireEvent.click(recent);
  expect(screen.getByText('recently confirmed')).toBeVisible();
  expect(recent).toHaveAttribute('aria-current', 'true');
});

test('a topic with nothing in it says so, not a blank pane', () => {
  mount();
  fireEvent.click(topicBtn(/Conventions/));
  expect(screen.getByText('Nothing here yet')).toBeVisible();
});

test('sessions are paged server-side: 20 per page, only the asked-for page is requested, the open session stays open', () => {
  data.sessions = Array.from({ length: 25 }, (_, index) => ({
    session: `s${index}`,
    text: `Session summary ${index}`,
    started: `2026-09-25T${String(index % 20).padStart(2, '0')}:00:00Z`,
    at: `2026-09-25T${String(index % 20).padStart(2, '0')}:30:00Z`,
    duration_s: 1800,
    turns: 4,
    user_turns: 2,
    project: '',
    has_handover: false,
  }));
  calls.length = 0;
  mount();
  fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }));
  expect(document.querySelectorAll('.memory-session-card')).toHaveLength(20);
  expect(screen.queryByRole('button', { name: /Load more/ })).toBeNull();
  expect(screen.getByText('Page 1 of 2')).toBeVisible();
  fireEvent.click(document.querySelector('[data-session-id="s3"] button') as HTMLElement);
  fireEvent.click(within(within(document.querySelector('#memory-panel-sessions') as HTMLElement).getByRole('navigation', { name: 'Pagination' })).getByRole('button', { name: 'Next page' }));
  expect(document.querySelectorAll('.memory-session-card')).toHaveLength(5);
  expect(screen.getByText('Page 2 of 2')).toBeVisible();
  // the reader opened on page 1 is still open on page 2
  expect((document.querySelector('#memory-panel-sessions .vori-split') as HTMLElement).dataset.open).toBe('true');
  const asked = calls.filter((c) => c.name === 'memory.sessions').map((c) => c.params);
  expect(asked.every((q) => Number(q.n) === 20)).toBe(true);
  expect(asked.some((q) => q.offset === 20)).toBe(true);
});

test('Recently confirmed pages through every note, newest first, 20 at a time', () => {
  data.recent = Array.from({ length: 45 }, (_, i) => note(`r${i}`, `2026-09-${String(25 - (i % 25)).padStart(2, '0')}T00:00:00Z`));
  calls.length = 0;
  mount();
  expect(document.querySelectorAll('#memory-panel-notes [data-note-card-id]')).toHaveLength(20);
  expect(screen.getByText('Page 1 of 3')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(document.querySelectorAll('#memory-panel-notes [data-note-card-id]')).toHaveLength(5);
  expect(screen.getByText('Page 3 of 3')).toBeVisible();
  const asked = calls.filter((c) => c.name === 'memory.recent').map((c) => c.params);
  expect(asked.every((q) => Number(q.limit) === 20)).toBe(true);
  expect(asked.map((q) => q.offset)).toContain(40);
});

test('switching tabs resets a list to page 1', () => {
  data.recent = Array.from({ length: 45 }, (_, i) => note(`r${i}`, '2026-09-25T00:00:00Z'));
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByText('Page 2 of 3')).toBeVisible();
  fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }));
  fireEvent.click(screen.getByRole('tab', { name: 'Notes' }));
  expect(screen.getByText('Page 1 of 3')).toBeVisible();
});

test('opening a note from a topic list opens it beside the list; closing returns to that topic', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  fireEvent.click(document.querySelector('[data-note-card-id] button') as HTMLElement);
  const split = document.querySelector('.vori-split') as HTMLElement;
  expect(split.dataset.open).toBe('true');
  expect(split.querySelector('.vori-split-list [data-note-card-id]')).not.toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /Close note|Back to notes/ }));
  expect(split.dataset.open).toBe('false');
  expect(document.querySelectorAll('[data-note-card-id]').length).toBeGreaterThan(0);
});

test('a session whose length is unknown says nothing about it', () => {
  data.sessions = [{ session: 's1', text: 'A summary', started: '2026-09-25T10:00:00Z', at: '2026-09-25T10:30:00Z',
    turns: 4, user_turns: 2, project: '', has_handover: false }];
  mount();
  fireEvent.click(screen.getByRole('tab', { name: 'Sessions' }));
  expect(document.querySelectorAll('.memory-session-card')).toHaveLength(1);
  expect(document.body).not.toHaveTextContent('duration unavailable');
});

test('a pass that wants a look reads Needs review; a routine one carries no word', () => {
  data.passes = [
    { id: 'p2', finished: '2026-09-25T11:00:00Z', verdict: 'wants-a-look', counts: { learned: 1 }, attention_items: 1 },
    { id: 'p1', finished: '2026-09-24T11:00:00Z', verdict: 'routine', counts: { confirmed: 3 }, attention_items: 0 },
  ] as never;
  mount();
  goToDreamerTab();
  expect(screen.getByText('Needs review')).toBeVisible();
  expect(document.body).not.toHaveTextContent('wants-a-look');
});

test('the dreamer never falls back to the idle look while a run is pending', () => {
  useMemoryMeta.setState({
    data: { ...useMemoryMeta.getState().data, dreamer: { status: 'running', current: { stage: 'extraction', pass_id: 'p1', started: '2026-09-25T00:00:00Z' }, recent: [] } },
  });
  mount();
  goToDreamerTab();
  expect(screen.getByText(/reading what changed/)).toBeVisible();
  expect(screen.queryByText(/Idle the rest of the time/)).toBeNull();
  const runButton = screen.getByRole('button', { name: /running…/ });
  expect(runButton).toBeDisabled();
});

test('clicking Run now shows a busy button immediately, before any push confirms it', () => {
  mount();
  goToDreamerTab();
  fireEvent.click(screen.getByRole('button', { name: 'Run now' }));
  fireEvent.click(screen.getByRole('button', { name: 'Sure? Run it' }));
  expect(data.command).toHaveBeenCalledWith('dreamer.run', { confirm: true }, expect.any(Function));
  const runButton = screen.getByRole('button', { name: /running…/ });
  expect(runButton).toBeDisabled();
  expect(within(runButton).getByLabelText('running')).toBeTruthy();
});

test('a failed pass does not show once a new run is already pending', () => {
  useMemoryMeta.setState({
    data: {
      ...useMemoryMeta.getState().data,
      dreamer: {
        status: 'failed',
        // `status`/`error` on a pass row are real wire fields (memory
        // spec's requirement 11) that vori-types' `DreamerPassSummary`
        // doesn't declare yet — same gap `PassRow` in VaultMemory.tsx
        // papers over with its own wider local type.
        recent: [{ id: 'p0', finished: '2026-09-20T00:00:00Z', verdict: 'routine', counts: {}, attention_items: 0, status: 'failed', error: 'boom' }],
      } as unknown as ReturnType<typeof useMemoryMeta.getState>['data']['dreamer'],
    },
  });
  mount();
  goToDreamerTab();
  expect(screen.getByText(/The last dreamer pass failed/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Run now' }));
  fireEvent.click(screen.getByRole('button', { name: 'Sure? Run it' }));
  expect(screen.queryByText(/The last dreamer pass failed/)).toBeNull();
});

test('the Dreamer control lives in its tab: Notes only points at it, and the pointer opens it', () => {
  useMemoryMeta.setState({
    data: { ...useMemoryMeta.getState().data, dreamer: { status: 'idle', recent: [{ id: 'p0', finished: new Date().toISOString(), verdict: 'routine', counts: {}, attention_items: 0 }] } } as never,
  });
  mount();
  expect(screen.queryByRole('button', { name: 'Run now' })).toBeNull();
  expect(document.getElementById('memory-panel-dreamer')).toHaveAttribute('hidden');
  fireEvent.click(screen.getByRole('button', { name: /^Last tidied/ }));
  expect(screen.getByRole('button', { name: 'Run now' })).toBeVisible();
});

test('the dreamer config panel lists its own trigger, on by default, toggle disables it', () => {
  useExtensions.setState({
    data: {
      ...useExtensions.getState().data,
      triggers: [{
        kind: 'trigger', slug: 'memory-pass', name: 'memory pass', use_when: 'the conversation has been quiet',
        enabled: true, products: [], system: true, source: null, modified: null,
        update_available: false, auto_update: 'inherit', updated_at: 0,
        trigger_source: { kind: 'schedule', interval_s: 600 }, condition: null,
        action: { kind: 'call', verb: 'ext memory dream' }, mode: 'watch', on_hang: 'allow', may_change: false,
      }],
    },
  });
  useExtActivity.setState({
    data: { ...useExtActivity.getState().data, triggers: [{ slug: 'memory-pass', status: 'ok', next_due_at: 0, last_fired_at: 0, last_outcome: '', last_error: '', consecutive_errors: 0, current_interval_s: 600 }] },
  });
  mount();
  goToDreamerTab();
  expect(screen.getByText('memory pass')).toBeVisible();
  const toggle = screen.getByRole('switch', { name: /memory pass runs automatically/ });
  fireEvent.click(toggle);
  expect(data.act).toHaveBeenCalledWith('trigger_verb', { action: 'disable', slug: 'memory-pass' }, expect.any(Function));
});

test('forget shows a spinner on the button while the command is in flight', () => {
  mount();
  fireEvent.click(topicBtn(/Decisions/));
  fireEvent.click(document.querySelector('[data-note-card-id] button') as HTMLElement);
  fireEvent.click(screen.getByRole('button', { name: 'Forget note' }));
  fireEvent.click(screen.getByRole('button', { name: 'Sure? Forget it' }));
  const forgetting = screen.getByRole('button', { name: /forgetting…/ });
  expect(forgetting).toBeDisabled();
  expect(within(forgetting).getByLabelText('forgetting')).toBeTruthy();
});
