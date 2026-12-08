import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { AgentRecord, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { HistoryView, whenCol } from './HistoryView';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const bp = vi.hoisted(() => ({ desktop: true }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}{loc.search}</div>;
}

const rec = (changes: Partial<AgentRecord> = {}): AgentRecord => ({
  label: 'r', title: 'Row', task: 'do the thing', summary: '',
  status: 'finished', executor: 'assistant', priority: 'normal',
  project_slug: '', task_line_id: '', due: '', done_at: 0, terminal_at: 0,
  ...changes,
}) as AgentRecord;

const project = (slug: string, lineIds: string[]): WorkProject => ({
  slug, name: slug, product: '', problem: '', status: 'active',
  stage: 'tasks', stage_label: 'tasks stage', updated_at: 1,
  learned: { total: 0, decisions: 0, conventions: 0 },
  stages: {
    research: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    requirements: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    design: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
    tasks: { exists: true, state: 'accepted', fact: '', updated_at: 1 },
  },
  tasks: {
    done: 0, open: lineIds.length, board_open: lineIds.length,
    rows: lineIds.map((id, i) => ({
      n: i, task_line_id: id, title: `line ${id}`, done: false,
      heading: '', line_from: i, line_to: i, board: '',
    })),
  },
});

// Stands in for the server's own paginate-and-filter (session.py's
// history_list act): ignores page/size (every test fixture here fits on
// one page) so existing assertions about what's ON SCREEN keep meaning
// what they said, but honours `project` — the one param a test below
// exercises through the UI, not by constructing the request itself.
function mockHistory(rows: AgentRecord[]) {
  vi.mocked(connection.act).mockImplementation((name, params, cb) => {
    if (name !== 'history_list') return '';
    const project = (params as { project?: string } | undefined)?.project;
    const wanted = new Set((project ?? '').split(',').map((s) => s.trim()).filter(Boolean));
    const filtered = wanted.size === 0
      ? rows
      : rows.filter((r) => wanted.has(r.project_slug ?? ''));
    const projects = Array.from(new Set(rows.map((r) => r.project_slug ?? '').filter(Boolean))).sort();
    cb?.(true, '', { rows: filtered, total: filtered.length, projects });
    return '';
  });
}

function renderHistory(url = '/tasks?tab=history') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <LocationProbe />
      <HistoryView />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  bp.desktop = true;
  useWiredStore.getState().setFromHello({}, ['history_list']);
  useProjects.getState().apply({ products: [], active: '', projects: [] }, 1);
});

// R9 / T2.1: the six ticked `done` reminders are the whole reason History
// exists as a second query instead of pointing at `/agents?tab=archive`.
test('a ticked `done` reminder, unreachable from the archive tab, is visible in History', () => {
  mockHistory([
    rec({ label: 'd1', status: 'done', executor: 'me', title: 'Ticked reminder' }),
    rec({ label: 'f1', status: 'finished', title: 'A real run' }),
  ]);
  renderHistory();
  expect(screen.getByText('Ticked reminder')).toBeInTheDocument();
  expect(screen.getByText('A real run')).toBeInTheDocument();
});

test('sorted by terminal_at, falling back to done_at when terminal_at is unset — descending', () => {
  mockHistory([
    rec({ label: 'old', title: 'Oldest', terminal_at: 100 }),
    rec({ label: 'new', title: 'Newest', terminal_at: 300 }),
    // no terminal_at at all — falls back to done_at (the ticked-reminder path, T1.1)
    rec({ label: 'mid', title: 'Middle', status: 'done', terminal_at: 0, done_at: 200 }),
  ]);
  renderHistory();
  const titles = screen.getAllByText(/^(Newest|Middle|Oldest)$/).map((el) => el.textContent);
  expect(titles).toEqual(['Newest', 'Middle', 'Oldest']);
});

test('Status is the server\'s outcome word as a dot and a word: the dot carries the colour, the word does not', () => {
  mockHistory([
    rec({ label: 'f1', title: 'Finished one', outcome: 'no_changes' }),
    rec({ label: 'x1', status: 'failed', title: 'Failed one', outcome: 'failed' }),
  ]);
  renderHistory();
  const dot = (word: string) => screen.getByText(word).parentElement?.querySelector('span[style]')?.getAttribute('style') ?? '';
  expect(dot('No changes')).toContain('--fg-muted');
  expect(dot('Failed')).toContain('--error');
  expect(screen.getByText('Failed').getAttribute('style')).toBeNull();   // the word stays in the row's own ink
});

test('merge is folded into Status: a release-merged record reads "Merged to release", and there is no merge column', () => {
  mockHistory([
    rec({ label: 'm1', title: 'Landed in the release', outcome: 'merged_release', delivery_branch: 'task/release04' }),
    rec({ label: 'u1', title: 'Waiting on you', outcome: 'awaiting_review' }),
    rec({ label: 'm2', title: 'Landed in main', outcome: 'merged_main' }),
  ]);
  renderHistory();
  expect(screen.getByText('Merged to release')).toBeInTheDocument();
  expect(screen.getByText('Awaiting review')).toBeInTheDocument();
  expect(screen.getByText('Merged to main')).toBeInTheDocument();
  expect(screen.queryByText('merge')).toBeNull();
  expect(screen.queryByText('unmerged')).toBeNull();
  expect(screen.getByText('Merged to release').parentElement).toHaveAttribute('title', expect.stringContaining('task/release04'));
});

test('the status in the URL is applied by the server before paging (the page\'s Filter control sets it)', () => {
  mockHistory([rec({ label: 'a', title: 'One', outcome: 'awaiting_review' })]);
  renderHistory('/tasks?tab=history&status=awaiting_review');
  expect(vi.mocked(connection.act)).toHaveBeenLastCalledWith(
    'history_list', expect.objectContaining({ status: 'awaiting_review', page: 0 }), expect.anything());
});

test('the table is Title · Project · Executor · Status · Summary · Finished, in the UI face, with a project name', () => {
  useProjects.getState().apply({ products: [], active: '', projects: [{ ...project('website', ['l']), name: 'The Website' }] }, 1);
  mockHistory([rec({ label: 'a', title: 'One', project_slug: 'website', summary: 'Moved the nav.' })]);
  renderHistory();
  for (const h of ['title', 'project', 'executor', 'status', 'summary', 'finished']) expect(screen.getAllByText(h).length).toBeGreaterThan(0);
  expect(screen.getByText('The Website')).toBeInTheDocument();
  expect(document.querySelector('button.font-mono')).toBeNull();
});

test('a column that is empty for the whole page is dropped, not shown as dashes', () => {
  mockHistory([rec({ label: 'a', title: 'One', terminal_at: 1000 }), rec({ label: 'b', title: 'Two', terminal_at: 2000 })]);
  renderHistory();
  expect(screen.queryByText('project')).toBeNull();
  expect(screen.queryByText('summary')).toBeNull();
  expect(screen.queryByText('—', { selector: 'span' })).toBeNull();
  for (const h of ['title', 'executor', 'status', 'finished']) expect(screen.getAllByText(h).length).toBeGreaterThan(0);
});

test('times read as Today / Yesterday, not ISO', () => {
  const now = new Date(2026, 10, 15, 13, 0, 0);
  const at = (d: Date) => d.getTime() / 1000;
  expect(whenCol(at(new Date(2026, 10, 15, 12, 32)), now)).toBe('Today 12:32');
  expect(whenCol(at(new Date(2026, 10, 14, 18, 5)), now)).toBe('Yesterday 18:05');
  expect(whenCol(at(new Date(2026, 9, 3, 9, 5)), now)).toBe('3 Oct 09:05');
  expect(whenCol(at(new Date(2025, 11, 25, 9, 5)), now)).toBe('25 Dec 2025 09:05');
  expect(whenCol(0, now)).toBe('—');
});

// T5.2: the same project filter popover, same `?project=` param, as the
// board and backlog — not a second resolver.
test('the project in the URL narrows History to that project, the same ?project= param the board uses', () => {
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-w']), project('relay', ['line-r'])],
  }, 1);
  mockHistory([
    rec({ label: 'w1', title: 'Website work', task_line_id: 'line-w', project_slug: 'website' }),
    rec({ label: 'r1', title: 'Relay work', task_line_id: 'line-r', project_slug: 'relay' }),
  ]);
  renderHistory('/tasks?tab=history&project=website');
  expect(screen.getByText('Website work')).toBeInTheDocument();
  expect(screen.queryByText('Relay work')).not.toBeInTheDocument();
});

// A row click only sets the shared `?task=`; TasksScreen's single resolver
// opens the popup (TasksScreen.taskparam.test.tsx).
test('clicking a row sets ?task= and does not open a popup of its own', () => {
  mockHistory([rec({ label: 'w1', title: 'Website work', project_slug: 'website' })]);
  renderHistory();
  fireEvent.click(screen.getByText('Website work'));
  expect(screen.getByTestId('location')).toHaveTextContent('task=w1');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('Nothing in history yet renders an honest empty state, not a table', () => {
  mockHistory([]);
  renderHistory();
  expect(screen.getByText('Nothing in history yet')).toBeInTheDocument();
});

// C1: the Material footer — range, rows per page, icon buttons; page and
// size live in the URL and a new size returns to page 1.
test('the footer pager moves between pages through the URL, and a new size returns to page 1', async () => {
  const user = userEvent.setup();
  vi.mocked(connection.act).mockImplementation((name, params, cb) => {
    if (name !== 'history_list') return '';
    const { page, size } = params as { page: number; size: number };
    cb?.(true, '', { rows: [rec({ label: `p${page}`, title: `Page ${page + 1} row` })], total: 143, page, size, projects: [] });
    return '';
  });
  renderHistory('/tasks?tab=history');
  expect(screen.getByText('1–25 of 143')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Next page' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=history&page=2');
  expect(screen.getByText('26–50 of 143')).toBeInTheDocument();
  await user.click(screen.getByRole('combobox', { name: 'Rows per page' }));
  await user.click(screen.getByRole('option', { name: '50' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=history&size=50');
  expect(vi.mocked(connection.act)).toHaveBeenLastCalledWith(
    'history_list', expect.objectContaining({ page: 0, size: 50 }), expect.anything());
});
