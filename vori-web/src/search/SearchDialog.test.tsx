import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { connection } from '../connection/connection';
import { queryClient } from '../connection/query';
import { dispatcher } from '../keys/dispatch';
import { useAgents, useConversation, useMachineChannel, useProjects } from '../store/slices';
import { useLive } from '../store/live';
import { GONE } from './jump';
import { useWiredStore } from '../store/wired';
import { renderWithProviders as render } from '../testUtils';
import { SearchButton } from './SearchButton';
import { SearchDialog } from './SearchDialog';
import { useSearchUi } from './searchUi';

const desktop = vi.hoisted(() => ({ value: true }));
const gone = vi.hoisted(() => ({ value: false }));
vi.mock('./jump', async (orig) => {
  const actual = await orig<typeof import('./jump')>();
  return { ...actual, jumpExists: (j: Parameters<typeof actual.jumpExists>[0]) => (gone.value ? false : actual.jumpExists(j)) };
});
vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => desktop.value }));
vi.mock('../scratchpad/MarkdownView', () => ({ default: ({ text }: { text: string }) => <div>{text}</div> }));
vi.mock('../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../connection/connection')>()),
  connection: { query: vi.fn(), act: vi.fn(), command: vi.fn() },
}));
const query = connection.query as unknown as ReturnType<typeof vi.fn>;

const MOD = dispatcher.platform === 'mac' ? { metaKey: true } : { ctrlKey: true };

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname}{l.search}</div>;
}
function mount() {
  return render(
    <MemoryRouter initialEntries={['/']}>
      <button type="button">opener</button>
      <SearchButton />
      <SearchDialog />
      <Where />
    </MemoryRouter>,
  );
}

const SERVER = {
  groups: [
    { scope: 'conversation_history', total: 1, truncated: false, hits: [{ ref: 'conv_old:0', title: 'you', snippet: 'an older billing question', spans: [[9, 16]], at: '2026-09-20T09:00:00Z', detail: 'user', jump: { route: '/memory', params: { tab: 'sessions', session: 's1', seq: '0' } } }] },
    { scope: 'stage_files', total: 1, truncated: false, hits: [{ ref: 'plan/design', title: 'Billing plan', snippet: 'billing store design', spans: [[0, 7]], detail: 'design.md', jump: { route: '/work/projects/plan', params: { open: 'design' } } }] },
    { scope: 'task_history', total: 0, truncated: false, hits: [] },
    { scope: 'memory', total: 1, truncated: false, hits: [{ ref: 'mem_1', title: 'Use Postgres', snippet: 'We chose Postgres for billing', spans: [[9, 17], [22, 29]], detail: 'decisions', jump: { route: '/memory', params: { note: 'mem_1' } } }] },
  ],
};

function seed() {
  act(() => {
    useConversation.getState().apply({ lines: [{ kind: 'you', text: 'where is the billing migration' }], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0, conversation: { id: 'conv_a' } } as never, 1);
    useMachineChannel.getState().apply({ lines: [{ kind: 'tool', text: '✔ [billing] finished' }], cursor: 0, pause_at: 0 }, 1);
    useAgents.getState().apply({ agents: { x: { label: 'billing guide', status: 'finished', task: 'write it' } as AgentRecord }, scratchpad: {} }, 1);
    useProjects.getState().apply({ products: [], active: '', projects: [{ slug: 'plan', name: 'Billing plan', product: '', status: 'active', problem: 'Fix billing', stage: 'design', stage_label: 'Design', stages: {}, tasks: { open: 0, done: 0, board_open: 0, rows: [] }, learned: {}, updated_at: 0 }] } as never, 1);
  });
}
const wire = (queries: string[] | undefined = ['search.global']) =>
  act(() => useWiredStore.getState().setFromHello({}, undefined, undefined, undefined, queries));

beforeEach(() => {
  desktop.value = true;
  gone.value = false;
  queryClient.clear();
  query.mockReset();
  query.mockResolvedValue(SERVER);
  useLive.setState({ conn: 'live' } as never);
  useWiredStore.setState({ ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null, server: null });
  useSearchUi.setState({ open: false, seed: '', opener: null });
  seed();
  wire();
});
afterEach(() => {
  act(() => useSearchUi.setState({ open: false, seed: '', opener: null }));
});

const type = (v: string) => fireEvent.change(screen.getByRole('combobox'), { target: { value: v } });
const headings = () => Array.from(document.querySelectorAll('[role="group"]')).map((g) => g.getAttribute('aria-label'));

describe('search dialog', () => {
  test('the top-bar icon opens it, named, with the bound key in its tooltip target', () => {
    mount();
    expect(screen.queryByRole('dialog')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'search everything' }));
    expect(screen.getByRole('dialog', { name: 'search everything' })).toBeInTheDocument();
    expect(screen.getByRole('combobox')).toHaveFocus();
  });

  test('groups are in the fixed order, page results first and server groups filling in', async () => {
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('billing');
    // page-owned groups appear in the same frame as the typing; the server's still load, per group, never a whole-dialog spinner
    expect(headings()).toEqual(['conversation', 'machine feed', 'projects', 'tasks', 'memory']);
    expect(within(screen.getByRole('group', { name: 'machine feed' })).getAllByRole('option')).toHaveLength(1);
    expect(screen.getByRole('status', { name: 'Loading memory' })).toBeInTheDocument();
    expect(within(screen.getByRole('group', { name: 'memory' })).queryAllByRole('option')).toHaveLength(0);
    await waitFor(() => expect(screen.queryByRole('status', { name: 'Loading memory' })).toBeNull(), { timeout: 2000 });
    const projects = within(screen.getByRole('group', { name: 'projects' }));
    expect(projects.getByText('design.md')).toBeInTheDocument();
    expect(projects.getAllByRole('option')).toHaveLength(2);
    expect(within(screen.getByRole('group', { name: 'conversation' })).getAllByRole('option')).toHaveLength(2);
    // the matched run is bold
    expect(screen.getByText('Postgres', { selector: 'strong' })).toBeInTheDocument();
  });

  test('↑/↓ walk the rows (headings are skipped) and Enter jumps and closes', async () => {
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('billing');
    await screen.findByText('Use Postgres', {}, { timeout: 2000 });
    const input = screen.getByRole('combobox');
    const options = screen.getAllByRole('option');
    expect(input).toHaveAttribute('aria-activedescendant', options[0].id);
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(input).toHaveAttribute('aria-activedescendant', options[1].id);
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    expect(input).toHaveAttribute('aria-activedescendant', options[options.length - 1].id);
    // the last row is the memory note
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(screen.getByTestId('where')).toHaveTextContent('/memory?note=mem_1');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  test('a row that rolled off the page: a toast, and the dialog stays open on the same query', async () => {
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('billing migration');
    const input = screen.getByRole('combobox');
    expect(screen.getAllByRole('option')[0]).toHaveTextContent('billing migration');
    gone.value = true; // the page can no longer find that row
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(useLive.getState().toasts.map((t) => t.text)).toContain(GONE);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(input).toHaveValue('billing migration');
    expect(screen.getByTestId('where')).toHaveTextContent(/^\/$/);
  });

  test('the auto-focused input is an embedded SearchField on desktop: no ring of its own, the caret and header are the indication', () => {
    desktop.value = true;
    mount();
    act(() => useSearchUi.getState().openSearch());
    expect(screen.getByRole('combobox')).toHaveClass('vori-embedded-field');
  });

  test('Escape closes it and gives focus back to the opener', async () => {
    mount();
    const opener = screen.getByRole('button', { name: 'opener' });
    opener.focus();
    act(() => useSearchUi.getState().openSearch());
    const input = screen.getByRole('combobox');
    expect(input).toHaveFocus();
    fireEvent.keyDown(input, { code: 'Escape', key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(opener).toHaveFocus();
  });

  test('the search key opens it from anywhere, and pressed again while open closes it', async () => {
    mount();
    const opener = screen.getByRole('button', { name: 'opener' });
    opener.focus();
    expect(fireEvent.keyDown(opener, { code: 'KeyK', key: 'k', ...MOD })).toBe(false);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('combobox'), { code: 'KeyK', key: 'k', ...MOD });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  test('a failing server group shows its own error and keeps the others', async () => {
    query.mockResolvedValue({ groups: [
      { scope: 'memory', total: 0, truncated: false, hits: [], error: 'index is rebuilding' },
      { scope: 'stage_files', total: 1, truncated: false, hits: SERVER.groups[1].hits },
    ] });
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('billing');
    await waitFor(() => expect(screen.getByText('memory: index is rebuilding')).toBeInTheDocument(), { timeout: 2000 });
    expect(screen.getByText('design.md')).toBeInTheDocument();
    expect(document.body.textContent).toContain('✔ [billing] finished');
  });

  test('no matches is a sentence; an old server is said once, and page results still work', async () => {
    act(() => useWiredStore.setState({ queries: new Set(['memory.tree']) }));
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('zzzzzz');
    await waitFor(() => expect(screen.getByText('No matches in anything Ginu holds')).toBeInTheDocument());
    expect(screen.getByText('older server — memory and files not searchable')).toBeInTheDocument();
    expect(query).not.toHaveBeenCalled();
    type('billing');
    expect(headings()).toContain('machine feed');
    expect(headings()).not.toContain('memory');
  });

  test('a chip narrows to one source, and the count rides the chip', async () => {
    mount();
    act(() => useSearchUi.getState().openSearch());
    type('billing');
    await screen.findByText('Use Postgres', {}, { timeout: 2000 });
    fireEvent.click(screen.getByRole('button', { name: /^memory 1$/ }));
    expect(headings()).toEqual(['memory']);
  });

  test('on a phone it is a full-height sheet: no key hints, a close button, finger-sized rows', async () => {
    desktop.value = false;
    mount();
    act(() => useSearchUi.getState().openSearch());
    const sheet = screen.getByRole('dialog');
    expect(sheet.className).toContain('vori-sheet-motion');
    expect(sheet.className).toContain('inset-0');
    expect(within(sheet).queryByText('Esc')).toBeNull();
    expect(within(sheet).getByRole('button', { name: /close/i })).toBeInTheDocument();
    type('billing');
    for (const opt of screen.getAllByRole('option')) expect(opt.className).toContain('py-sm');
    expect(sheet.querySelector('[class*="hover:"]:not(button)')).toBeNull();
  });

  test('the dialog has no info icon: the info panel does not open inside the modal', () => {
    mount();
    act(() => useSearchUi.getState().openSearch());
    expect(within(screen.getByRole('dialog')).queryByRole('button', { name: 'about Search' })).toBeNull();
  });
});
