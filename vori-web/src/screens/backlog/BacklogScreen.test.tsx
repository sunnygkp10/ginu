import { beforeEach, expect, test, vi } from 'vitest';
import { useState } from 'react';
import { act, createEvent, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { AgentRecord, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents, useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { BacklogScreen } from './BacklogScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const bp = vi.hoisted(() => ({ desktop: true, wide: true }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));
vi.mock('../../app/useWide', () => ({ useIsWide: () => bp.wide }));

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}{loc.search}</div>;
}

const rec = (changes: Partial<AgentRecord> = {}): AgentRecord => ({
  label: 'r', title: 'Row', task: 'do the thing',
  status: 'queued', executor: 'assistant', priority: 'normal',
  project: '', project_slug: '', task_line_id: '', due: '', queued_at: 100, ...changes,
}) as AgentRecord;

const project = (slug: string, lineIds: string[], overrides: Partial<WorkProject> = {}): WorkProject => ({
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
  ...overrides,
});

const setAgents = (agents: Record<string, AgentRecord>) => useAgents.getState().apply({ agents, scratchpad: {} }, 1);
const setProjects = (projects: WorkProject[], active = '') =>
  useProjects.getState().apply({ products: [], active, projects }, 1);

// New task is the Tasks page header's button; this stands in for it
function Harness(props: { openTask?: AgentRecord | null }) {
  const [creating, setCreating] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setCreating(true)}>New task</button>
      <BacklogScreen {...props} creating={creating} onCreatingChange={setCreating} />
    </>
  );
}

function renderBacklog(url = '/tasks?tab=backlog', props: { openTask?: AgentRecord | null } = {}) {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <LocationProbe />
      <Harness {...props} />
    </MemoryRouter>,
  );
}
const folderNav = () => within(screen.getByRole('navigation', { name: 'Folders' }));
const location = () => decodeURIComponent(screen.getByTestId('location').textContent ?? '');
const listTitles = () => within(screen.getByRole('list')).getAllByRole('listitem')
  .map((li) => li.querySelector('[data-brow-select]')!.getAttribute('aria-label'));

beforeEach(() => {
  vi.clearAllMocks();
  bp.desktop = true; bp.wide = true;
  useWiredStore.getState().setFromHello(
    { agents: 1 },
    ['task_edit', 'task_prompt', 'task_run', 'task_run_request', 'task_done', 'task_delete', 'task_reorder', 'task_queue'],
  );
  vi.mocked(connection.act).mockImplementation((name, _params, cb) => {
    if (name === 'task_prompt') cb?.(true, '', { prompt: 'the full brief' });
    return '';
  });
  setProjects([]);
  setAgents({});
});

// ---- folders ----------------------------------------------------------

test('folders: No project first, then projects by updated_at; a group with nothing queued is not listed, active or archived', () => {
  setProjects([
    project('older', ['l1'], { updated_at: 5 }),
    project('newer', ['l2'], { updated_at: 50 }),
    project('empty', [], { updated_at: 70 }),
    project('gone', [], { updated_at: 90, status: 'archived' }),
  ]);
  setAgents({
    a: rec({ label: 'a', task_line_id: 'l1', project_slug: 'older' }),
    b: rec({ label: 'b', task_line_id: 'l2', project_slug: 'newer' }),
    c: rec({ label: 'c', task_line_id: '', project_slug: '' }),
  });
  renderBacklog();
  const names = folderNav().getAllByRole('button').map((b) => b.textContent);
  expect(names).toEqual(['No project1', 'newer1', 'older1']);
});

test('a group with zero tasks under the current filter is hidden, and the selection moves to one that has some', async () => {
  setProjects([project('website', ['l1']), project('media', ['l2'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Loose reminder', executor: 'me' }),
    b: rec({ label: 'b', title: 'Website agent task', task_line_id: 'l1', project_slug: 'website' }),
    c: rec({ label: 'c', title: 'Media agent task', task_line_id: 'l2', project_slug: 'media' }),
  });
  const all = renderBacklog('/tasks?tab=backlog&folder=website');
  expect(folderNav().getAllByRole('button')).toHaveLength(3);
  all.unmount();
  // the type filter is `?type=`, set from the page's Filter control
  renderBacklog('/tasks?tab=backlog&folder=website&type=reminders');
  // only No project holds a reminder; the other two groups vanish and the list follows
  expect(folderNav().getAllByRole('button').map((b) => b.textContent)).toEqual(['No project1']);
  expect(listTitles()).toEqual(['Loose reminder']);
});

test('when every group is empty there is one plain empty state and no folder buttons', () => {
  setProjects([project('website', []), project('media', [])]);
  renderBacklog('/tasks?tab=backlog&folder=website');
  expect(folderNav().queryAllByRole('button')).toHaveLength(0);
  expect(screen.getAllByText('Nothing queued.')).toHaveLength(1);
  expect(screen.getByRole('button', { name: 'New task' })).toBeInTheDocument();
});

test('a folder carries the project name, and the project active for voice carries a dot', () => {
  setProjects([project('website', ['l1'], { name: 'Website' })], 'website');
  setAgents({ a: rec({ label: 'a', task_line_id: 'l1', project_slug: 'website' }) });
  renderBacklog();
  expect(folderNav().getByRole('button', { name: /Website/ })).toBeInTheDocument();
  expect(folderNav().getByRole('img', { name: 'active project' })).toBeInTheDocument();
});

test('arrives on No project with no item open; picking a folder writes ?folder= and clears ?task=', async () => {
  setProjects([project('website', ['l1'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Loose one' }),
    b: rec({ label: 'b', title: 'Website one', task_line_id: 'l1', project_slug: 'website' }),
  });
  renderBacklog('/tasks?tab=backlog&task=a');
  expect(listTitles()).toEqual(['Loose one']);
  await userEvent.click(folderNav().getByRole('button', { name: /website/ }));
  expect(location()).toBe('/tasks?tab=backlog&folder=website');
  expect(listTitles()).toEqual(['Website one']);
});

test('old links: ?project= is the folder, ?open=none is No project, a bare ?task= selects the folder that holds it', () => {
  setProjects([project('website', ['l1']), project('relay', ['l2'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Loose one' }),
    b: rec({ label: 'b', title: 'Website one', task_line_id: 'l1', project_slug: 'website' }),
    c: rec({ label: 'c', title: 'Relay one', task_line_id: 'l2', project_slug: 'relay' }),
  });
  const first = renderBacklog('/tasks?tab=backlog&project=website');
  expect(listTitles()).toEqual(['Website one']);
  first.unmount();
  const second = renderBacklog('/tasks?tab=backlog&open=none');
  expect(listTitles()).toEqual(['Loose one']);
  second.unmount();
  renderBacklog('/tasks?tab=backlog&task=c');
  expect(listTitles()).toEqual(['Relay one']);
});

test('no ProjectFilter on Backlog: the folder pane replaces it', () => {
  setProjects([project('website', ['l1'])]);
  setAgents({ b: rec({ label: 'b', task_line_id: 'l1', project_slug: 'website' }) });
  renderBacklog();
  expect(screen.queryByRole('button', { name: 'filter by project' })).toBeNull();
});

// ---- rows and order ---------------------------------------------------

test('only queued records are listed', () => {
  setAgents({
    q: rec({ label: 'q', title: 'Queued one' }),
    r: rec({ label: 'r', title: 'Running one', status: 'running' }),
    f: rec({ label: 'f', title: 'Finished one', status: 'finished' }),
  });
  renderBacklog();
  expect(listTitles()).toEqual(['Queued one']);
});

test('a project folder follows tasks.md file order; a record whose line is gone goes last', () => {
  setProjects([project('website', ['l1', 'l2', 'l3'])]);
  setAgents({
    c: rec({ label: 'c', title: 'Third', task_line_id: 'l3', project_slug: 'website', queued_at: 999 }),
    a: rec({ label: 'a', title: 'First', task_line_id: 'l1', project_slug: 'website', queued_at: 1 }),
    orphan: rec({ label: 'orphan', title: 'Line gone', task_line_id: 'l-removed', project_slug: 'website', queued_at: 500 }),
    b: rec({ label: 'b', title: 'Second', task_line_id: 'l2', project_slug: 'website', queued_at: 50 }),
  });
  renderBacklog('/tasks?tab=backlog&folder=website');
  expect(listTitles()).toEqual(['First', 'Second', 'Third', 'Line gone']);
});

test('No project is newest created first, high priority band first', () => {
  setAgents({
    old: rec({ label: 'old', title: 'Oldest', queued_at: 10 }),
    mid: rec({ label: 'mid', title: 'Middle', queued_at: 20 }),
    new: rec({ label: 'new', title: 'Newest', queued_at: 30 }),
    hi: rec({ label: 'hi', title: 'Urgent old', queued_at: 5, priority: 'high' }),
  });
  renderBacklog();
  expect(listTitles()).toEqual(['Urgent old', 'Newest', 'Middle', 'Oldest']);
});

test('a row is the title and one muted line: created (exact date on hover), who it is for, due, priority', () => {
  setAgents({
    a: rec({ label: 'a', title: 'Hurry', priority: 'high', due: '2999-11-14', executor: 'specialist', queued_at: Date.now() / 1000 - 2 * 86400 }),
    b: rec({ label: 'b', title: 'Plain one', executor: 'assistant', queued_at: Date.now() / 1000 - 3600 }),
    m: rec({ label: 'm', title: 'My reminder', executor: 'me', queued_at: Date.now() / 1000 - 10 }),
  });
  renderBacklog('/tasks?tab=backlog&sort=newest');
  const row = screen.getByRole('button', { name: 'Hurry' }).closest('[role=listitem]') as HTMLElement;
  const meta = row.querySelector('[data-brow-meta]') as HTMLElement;
  expect(meta.textContent).toBe('created 2 days ago· specialist · due 14 Nov · High');
  expect(within(row).getByText('created 2 days ago').getAttribute('title')).toMatch(/^\d{1,2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2}$/);
  expect(within(row).queryByRole('button', { name: /^done:/ })).toBeNull();
  expect(within(row).getByRole('button', { name: 'run Hurry now' })).toBeInTheDocument();
  const plain = screen.getByRole('button', { name: 'Plain one' }).closest('[role=listitem]') as HTMLElement;
  expect(plain.querySelector('[data-brow-meta]')!.textContent).toBe('created 1 hour ago· assistant');
  expect(plain.querySelector('[data-brow-select] svg')).toBeNull();   // no per-row icon
  const mine = screen.getByRole('button', { name: 'My reminder' }).closest('[role=listitem]') as HTMLElement;
  expect(mine.querySelector('[data-brow-meta]')!.textContent).toBe('created just now· reminder');
  expect(screen.queryByRole('button', { name: 'run My reminder now' })).toBeNull();
  expect(screen.queryByText(/queued/i)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'done: My reminder' }));
  expect(connection.act).toHaveBeenCalledWith('task_done', { label: 'm' }, expect.any(Function));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
});

test('a past due date reads "overdue" in words and in the error ink', () => {
  setAgents({ a: rec({ label: 'a', title: 'Late', due: '2020-01-02' }) });
  renderBacklog();
  const el = screen.getByText(/overdue 2 Jan/);
  expect(el).toBeInTheDocument();
  expect(el.getAttribute('style') ?? '').toContain('var(--error)');
});

test('a markdown title is shown clean; the row\'s actions are real buttons, reachable by keyboard', () => {
  setAgents({ a: rec({ label: 'a', title: '**T0.3 — Write `x.py`.** Runs it' }) });
  renderBacklog();
  const sel = screen.getByRole('button', { name: 'T0.3 — Write x.py. Runs it' });
  const row = sel.closest('[role=listitem]') as HTMLElement;
  const run = within(row).getByRole('button', { name: /^run /i });
  expect(run.tabIndex).toBeGreaterThanOrEqual(0);
  expect(row.querySelector('[class*="group-focus-within:opacity-100"]')).not.toBeNull();
});

test('a title may wrap to two lines, and the muted line stays under it', () => {
  setAgents({ a: rec({ label: 'a', title: 'A very long title '.repeat(8) }) });
  renderBacklog();
  const t = document.querySelector('[data-brow-select] .line-clamp-2');
  expect(t).not.toBeNull();
  expect(t!.nextElementSibling).toBe(document.querySelector('[data-brow-meta]'));
});

test('the filter splits agent tasks from reminders', async () => {
  setAgents({
    a: rec({ label: 'a', title: 'An agent task' }),
    m: rec({ label: 'm', title: 'A reminder', executor: 'me' }),
  });
  const reminders = renderBacklog('/tasks?tab=backlog&type=reminders');
  expect(listTitles()).toEqual(['A reminder']);
  reminders.unmount();
  renderBacklog('/tasks?tab=backlog&type=agent');
  expect(listTitles()).toEqual(['An agent task']);
});

test('a filter that empties the folder says so and offers New task', async () => {
  setAgents({ a: rec({ label: 'a', title: 'An agent task' }) });
  renderBacklog('/tasks?tab=backlog&type=reminders');
  expect(screen.getByText('Nothing queued.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'New task' })).toBeInTheDocument();
});

// ---- the pager --------------------------------------------------------

test('25 rows a page: the pager moves through the URL and a new size returns to page 1', async () => {
  const agents: Record<string, AgentRecord> = {};
  for (let i = 0; i < 60; i++) agents[`t${i}`] = rec({ label: `t${i}`, title: `Task ${String(i).padStart(2, '0')}`, queued_at: 1000 - i });
  setAgents(agents);
  renderBacklog();
  expect(listTitles()).toHaveLength(25);
  expect(screen.getByText('1–25 of 60')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
  expect(location()).toBe('/tasks?tab=backlog&page=2');
  expect(screen.getByText('26–50 of 60')).toBeInTheDocument();
  expect(listTitles()[0]).toBe('Task 25');
  await userEvent.click(screen.getByRole('combobox', { name: 'Rows per page' }));
  await userEvent.click(screen.getByRole('option', { name: '50' }));
  expect(location()).toBe('/tasks?tab=backlog&size=50');
  expect(listTitles()).toHaveLength(50);
});

test('there is no "show all N" and no 12-row peek rule any more', () => {
  const agents: Record<string, AgentRecord> = {};
  for (let i = 0; i < 20; i++) agents[`t${i}`] = rec({ label: `t${i}`, title: `Task ${i}` });
  setAgents(agents);
  renderBacklog();
  expect(screen.queryByText(/show all/i)).toBeNull();
  expect(listTitles()).toHaveLength(20);
});

// ---- the detail pane --------------------------------------------------

test('the detail is hidden until an item is chosen: no placeholder, no pane', async () => {
  setAgents({ a: rec({ label: 'a', title: 'Fix nav overlap' }) });
  renderBacklog();
  expect(screen.queryByText('No item selected')).toBeNull();
  expect(screen.queryByTestId('task-detail')).toBeNull();
  // the reader is mounted shut: inert and aria-hidden, so nothing of it is reachable
  expect(document.querySelector('.vori-split')).toHaveAttribute('data-open', 'false');
  expect(document.querySelector('.vori-split-reader')).toHaveAttribute('aria-hidden', 'true');
});

test('a row click sets ?task=; the item opens in the split reader beside the list, and its close returns to the list', async () => {
  setAgents({ a: rec({ label: 'a', title: 'Fix nav overlap' }) });
  const view = renderBacklog();
  await userEvent.click(screen.getByRole('button', { name: 'Fix nav overlap' }));
  expect(location()).toBe('/tasks?tab=backlog&task=a');
  view.unmount();
  renderBacklog('/tasks?tab=backlog&task=a', { openTask: rec({ label: 'a', title: 'Fix nav overlap' }) });
  expect(document.querySelector('.vori-split')).toHaveAttribute('data-open', 'true');
  expect(screen.getByTestId('task-detail')).toBeInTheDocument();
  expect(screen.getByTestId('task-details')).toBeInTheDocument();   // the one shared body
  expect(screen.getByRole('button', { name: 'edit title: Fix nav overlap' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Fix nav overlap' })).toHaveAttribute('aria-current', 'true');
  await userEvent.click(screen.getByRole('button', { name: 'Close task' }));
  expect(location()).toBe('/tasks?tab=backlog');
});

test('a task still on its way shows a loader in the reader, not a blank', () => {
  setAgents({ a: rec({ label: 'a', title: 'Fix nav overlap' }) });
  renderBacklog('/tasks?tab=backlog&task=a');
  expect(screen.getByText('Loading task…')).toBeInTheDocument();
});

test('on a phone the item is the whole screen, with Back to tasks', () => {
  bp.desktop = false; bp.wide = false;
  setAgents({ a: rec({ label: 'a', title: 'Fix nav overlap' }) });
  renderBacklog('/tasks?tab=backlog&task=a', { openTask: rec({ label: 'a', title: 'Fix nav overlap' }) });
  expect(screen.getByTestId('task-detail')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Back to tasks' })).toBeInTheDocument();
});

test('arrow keys move the selection, Escape clears it', async () => {
  setAgents({
    a: rec({ label: 'a', title: 'Alpha', queued_at: 30 }),
    b: rec({ label: 'b', title: 'Bravo', queued_at: 20 }),
    c: rec({ label: 'c', title: 'Charlie', queued_at: 10 }),
  });
  renderBacklog('/tasks?tab=backlog&task=a');
  screen.getByRole('button', { name: 'Alpha' }).focus();
  await userEvent.keyboard('{ArrowDown}');
  expect(location()).toBe('/tasks?tab=backlog&task=b');
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Bravo' }));
  await userEvent.keyboard('{ArrowDown}{ArrowDown}');
  expect(location()).toBe('/tasks?tab=backlog&task=c');      // clamped at the last row
  await userEvent.keyboard('{Escape}');
  expect(location()).toBe('/tasks?tab=backlog');
});

// ---- run and run next -------------------------------------------------

test('▶ on a project task asks Ginu with its line id; it never fires task_run', () => {
  setProjects([project('run-test', ['line-run'])]);
  setAgents({ run1: rec({ label: 'run1', title: 'Runnable row', task_line_id: 'line-run', project_slug: 'run-test' }) });
  renderBacklog('/tasks?tab=backlog&folder=run-test');
  fireEvent.click(screen.getByRole('button', { name: 'run Runnable row now' }));
  // the click only opens the confirm
  expect(connection.act).not.toHaveBeenCalledWith('task_run_request', expect.anything(), expect.anything());
  expect(screen.getByText('Ginu will check the order and start it. An agent that runs costs money.')).toBeInTheDocument();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(connection.act).toHaveBeenCalledWith(
    'task_run_request', { project: 'run-test', task_line_id: 'line-run' }, expect.any(Function));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
});

test('▶ on a loose task keeps the confirm step before task_run', () => {
  setAgents({ n1: rec({ label: 'n1', title: 'Guarded row' }) });
  renderBacklog();
  fireEvent.click(screen.getByRole('button', { name: 'run Guarded row now' }));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
  expect(screen.getByText('Run “Guarded row” now?')).toBeInTheDocument();
});

test('Run next names the first open, queued, not-yours task in file order and asks Ginu for it', () => {
  setProjects([project('website', ['l1', 'l2', 'l3'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Mine', executor: 'me', task_line_id: 'l1', project_slug: 'website' }),
    b: rec({ label: 'b', title: 'Second agent task', task_line_id: 'l2', project_slug: 'website' }),
    c: rec({ label: 'c', title: 'Third agent task', task_line_id: 'l3', project_slug: 'website' }),
  });
  renderBacklog('/tasks?tab=backlog&folder=website');
  const btn = screen.getByRole('button', { name: 'Run next' });
  expect(btn).not.toHaveTextContent('Second agent task');
  // the task is named on the button's tooltip
  expect(btn.parentElement).toHaveAttribute('title', 'Next: Second agent task');
  fireEvent.click(btn);
  expect(connection.act).not.toHaveBeenCalledWith('task_run_request', expect.anything(), expect.anything());
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Run' }));
  expect(connection.act).toHaveBeenCalledWith(
    'task_run_request', { project: 'website', task_line_id: 'l2' }, expect.any(Function));
});

test('Run next says why it is off: a closed project, then an empty queue', () => {
  setProjects([project('old', ['l1'], { status: 'archived' }), project('empty', ['l9'])]);
  setAgents({ a: rec({ label: 'a', task_line_id: 'l1', project_slug: 'old' }) });
  const view = renderBacklog('/tasks?tab=backlog&folder=old');
  expect(screen.getByRole('button', { name: /^Run next/ })).toBeDisabled();
  expect(screen.getByRole('button', { name: /^Run next/ }).parentElement).toHaveAttribute('title', 'Reopen the project to run tasks.');
  view.unmount();
  setAgents({});
  renderBacklog('/tasks?tab=backlog&folder=empty');
  // nothing queued anywhere: Run next is there, off, and one plain line says so
  expect(screen.getByRole('button', { name: /^Run next/ })).toBeDisabled();
  expect(screen.getByText('Nothing queued.')).toBeInTheDocument();
});

test('Run next in No project is the newest agent task, behind the confirm step', () => {
  setAgents({
    m: rec({ label: 'm', title: 'A reminder', executor: 'me', queued_at: 99 }),
    o: rec({ label: 'o', title: 'Older agent task', queued_at: 10 }),
    n: rec({ label: 'n', title: 'Newer agent task', queued_at: 20 }),
  });
  renderBacklog();
  const btn = screen.getByRole('button', { name: 'Run next' });
  expect(btn.parentElement).toHaveAttribute('title', 'Next: Newer agent task');
  fireEvent.click(btn);
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
  expect(screen.getByText('Run “Newer agent task” now?')).toBeInTheDocument();
});

// ---- create, delete, reorder -----------------------------------------

test('New task opens the create dialog; in a project folder it asks which open line the card is for', async () => {
  setProjects([project('website', ['l1', 'l2'])]);
  setAgents({ a: rec({ label: 'a', task_line_id: 'l1', project_slug: 'website' }) });
  renderBacklog('/tasks?tab=backlog&folder=website');
  await userEvent.click(screen.getByRole('button', { name: 'New task' }));
  expect(screen.getByRole('dialog', { name: /new task in website/i })).toBeInTheDocument();
  await userEvent.click(screen.getByRole('combobox', { name: 'Line of its task list' }));
  expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['Which line?', 'line l1', 'line l2']);
  await userEvent.click(screen.getByRole('option', { name: 'line l2' }));
  // picking a line prefills the title from it; replace it
  await userEvent.clear(screen.getByLabelText('Title'));
  await userEvent.type(screen.getByLabelText('Title'), 'Second thing');
  await userEvent.type(screen.getByLabelText('Brief'), 'do it');
  await userEvent.click(screen.getByRole('button', { name: 'Queue' }));
  expect(connection.act).toHaveBeenCalledWith('task_queue', expect.objectContaining({
    title: 'Second thing', project: 'website', task_line_id: 'l2',
  }), expect.any(Function));
});

test('a row has no delete: it lives in the detail\'s ⋯ menu', () => {
  setAgents({ a: rec({ label: 'a', title: 'Doomed' }) });
  renderBacklog();
  expect(screen.queryByRole('button', { name: 'delete Doomed' })).toBeNull();
});

test('dragging a loose row persists a midpoint sort_key between its new neighbours (newest-first order)', () => {
  setAgents({
    d1: rec({ label: 'd1', title: 'Drag one', sort_key: 30 }),
    d2: rec({ label: 'd2', title: 'Drag two', sort_key: 20 }),
    d3: rec({ label: 'd3', title: 'Drag three', sort_key: 10 }),
  });
  const rectSpy = vi.spyOn(Element.prototype, 'getBoundingClientRect')
    .mockImplementation(function (this: Element) {
      const idx = Array.from(this.parentElement?.parentElement?.children ?? []).indexOf(this.parentElement!);
      const i = idx < 0 ? 0 : idx;
      return { top: i * 40, bottom: i * 40 + 40, height: 40, left: 0, right: 0, width: 0, x: 0, y: i * 40, toJSON() {} } as DOMRect;
    });
  renderBacklog();
  const list = screen.getByRole('list');
  expect(listTitles()).toEqual(['Drag one', 'Drag two', 'Drag three']);
  const handle = screen.getByRole('button', { name: 'Drag three' }).closest('[draggable="true"]') as HTMLElement;
  const dataTransfer = { effectAllowed: '', setData: () => {}, getData: () => '' };
  fireEvent.dragStart(handle, { dataTransfer });
  const at = (e: Event, y: number) => { Object.defineProperty(e, 'clientY', { value: y }); return e; };
  // between d1 (mid 20) and d2 (mid 60): d3 lands second → between keys 30 and 20
  fireEvent(list, at(createEvent.dragOver(list, { dataTransfer }), 45));
  fireEvent(list, at(createEvent.drop(list, { dataTransfer }), 45));
  expect(connection.act).toHaveBeenCalledWith('task_reorder', { label: 'd3', sort_key: 25 });
  rectSpy.mockRestore();
});

test('only No project is reorderable: a project folder follows its file', () => {
  setProjects([project('website', ['l1'])]);
  setAgents({ b: rec({ label: 'b', title: 'Website one', task_line_id: 'l1', project_slug: 'website' }) });
  renderBacklog('/tasks?tab=backlog&folder=website');
  expect(document.querySelector('[draggable="true"]')).toBeNull();
});

// ---- phone ------------------------------------------------------------

test('phone: the folders are in the Filter popover, rows are 44px, ↑↓ reorder No project', async () => {
  bp.desktop = false; bp.wide = false;
  setProjects([project('website', ['l1'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Loose one', queued_at: 20 }),
    b: rec({ label: 'b', title: 'Loose two', queued_at: 10 }),
    w: rec({ label: 'w', title: 'Website one', task_line_id: 'l1', project_slug: 'website' }),
  });
  renderBacklog();
  expect(screen.queryByRole('navigation', { name: 'Folders' })).toBeNull();
  // the column is the scroller on a phone, the list is not
  expect(screen.getByRole('list').className).not.toMatch(/(^|\s)overflow-y-auto/);
  await userEvent.click(screen.getByRole('button', { name: 'Filter' }));
  const project_ = screen.getByRole('group', { name: 'Project' });
  expect(within(project_).getAllByRole('radio').map((o) => o.textContent)).toEqual(['No project · 2', 'website · 1']);
  await userEvent.click(within(project_).getByRole('radio', { name: /^website/ }));
  expect(listTitles()).toEqual(['Website one']);
});

test('a row carries its comment count', () => {
  setAgents({
    a: rec({ label: 'a', title: 'Talked about', comment_count: 3 }),
    b: rec({ label: 'b', title: 'Quiet one', queued_at: 5 }),
  });
  renderBacklog();
  expect(screen.getByText(/· 3 comments/)).toBeInTheDocument();
  const quiet = screen.getByRole('button', { name: 'Quiet one' }).closest('[role=listitem]') as HTMLElement;
  expect(within(quiet).queryByText(/comment/)).toBeNull();
});

// ---- Sort ---------------------------------------------------------------
const sortSeed = () => setAgents({
  a: rec({ label: 'a', title: 'Cherry', queued_at: 100, priority: 'normal', due: '2026-12-01' }),
  b: rec({ label: 'b', title: 'apple', queued_at: 300, priority: 'high', due: '' }),
  c: rec({ label: 'c', title: 'Banana', queued_at: 200, priority: 'high', due: '2026-11-20' }),
  d: rec({ label: 'd', title: 'Date', queued_at: 400, priority: 'normal', due: '' }),
});

test.each([
  ['newest', ['Date', 'apple', 'Banana', 'Cherry']],
  ['oldest', ['Cherry', 'Banana', 'apple', 'Date']],
  ['priority', ['apple', 'Banana', 'Date', 'Cherry']],
  ['due', ['Banana', 'Cherry', 'Date', 'apple']],
  ['title', ['apple', 'Banana', 'Cherry', 'Date']],
])('sort=%s orders the list', (sort, expected) => {
  localStorage.clear();
  sortSeed();
  renderBacklog(`/tasks?tab=backlog&sort=${sort}`);
  expect(listTitles()).toEqual(expected);
});

const chooseOrder = async (name: string) => {
  await userEvent.click(screen.getByRole('button', { name: /^Filter/ }));
  await userEvent.click(within(screen.getByRole('group', { name: 'Order' })).getByRole('radio', { name }));
  await userEvent.keyboard('{Escape}');
};

test('the sort choice is remembered for the next visit', async () => {
  localStorage.clear();
  sortSeed();
  const first = renderBacklog();
  await chooseOrder('Title A-Z');
  expect(listTitles()).toEqual(['apple', 'Banana', 'Cherry', 'Date']);
  first.unmount();
  renderBacklog();
  expect(listTitles()).toEqual(['apple', 'Banana', 'Cherry', 'Date']);
  localStorage.clear();
});

test('the toolbar is three things: one search box, one Filter button, Run next as the single primary', () => {
  setAgents({ a: rec({ label: 'a', title: 'Only one' }) });
  renderBacklog();
  const bar = screen.getByTestId('backlog-toolbar');
  expect(within(bar).getAllByRole('textbox')).toHaveLength(1);
  expect(within(bar).getByLabelText('Search backlog')).toBeInTheDocument();
  expect(within(bar).getAllByRole('button').map((b) => b.textContent)).toEqual(['Filter', 'Run next']);
  expect(within(bar).queryByRole('combobox')).toBeNull();
  expect(screen.queryByLabelText('Sort')).toBeNull();
  expect(screen.queryByText(/^Next:/)).toBeNull();
});

test('the Filter popover holds project, type, category and order', async () => {
  setAgents({ a: rec({ label: 'a', title: 'Only one' }) });
  renderBacklog();
  await userEvent.click(screen.getByRole('button', { name: 'Filter' }));
  expect(screen.getAllByRole('group').map((g) => g.getAttribute('aria-label')).filter(Boolean)).toEqual(
    expect.arrayContaining(['Project', 'Type', 'Category', 'Order']));
  await userEvent.click(within(screen.getByRole('group', { name: 'Type' })).getByRole('radio', { name: 'Reminders' }));
  expect(location()).toContain('type=reminders');
  expect(screen.getByRole('button', { name: 'Filter, 1 set' })).toBeInTheDocument();
});

test('Folder order is what shows with no sort; choosing a sort then Folder order clears ?sort= and storage and makes rows draggable again', async () => {
  localStorage.clear();
  sortSeed();
  renderBacklog();
  const orderIs = async (name: string) => {
    await userEvent.click(screen.getByRole('button', { name: /^Filter/ }));
    expect(within(screen.getByRole('group', { name: 'Order' })).getByRole('radio', { name })).toHaveAttribute('aria-checked', 'true');
    await userEvent.keyboard('{Escape}');
  };
  await orderIs('Folder order');
  const draggable = () => within(screen.getByRole('list')).getAllByRole('listitem').every((li) => li.getAttribute('draggable') === 'true');
  expect(draggable()).toBe(true);
  await chooseOrder('Title A-Z');
  expect(location()).toContain('sort=title');
  expect(localStorage.getItem('vori.backlog.sort')).toBe('title');
  expect(draggable()).toBe(false);
  await chooseOrder('Folder order');
  expect(location()).not.toContain('sort=');
  expect(localStorage.getItem('vori.backlog.sort')).toBeNull();
  await orderIs('Folder order');
  expect(draggable()).toBe(true);
  localStorage.clear();
});

test('title filter: counts follow ?q=, the clear button resets it, and reordering waits', async () => {
  setProjects([project('website', ['l1'])]);
  setAgents({
    a: rec({ label: 'a', title: 'Fix the relay', queued_at: 30 }),
    b: rec({ label: 'b', title: 'Write docs', queued_at: 20 }),
    w: rec({ label: 'w', title: 'Relay site copy', task_line_id: 'l1', project_slug: 'website' }),
  });
  renderBacklog();
  const box = screen.getByRole('textbox', { name: 'Search backlog' });
  expect(screen.queryByRole('button', { name: 'clear search' })).toBeNull();
  const draggable = () => within(screen.getByRole('list')).getAllByRole('listitem').every((li) => li.getAttribute('draggable') === 'true');
  expect(draggable()).toBe(true);
  await userEvent.type(box, 'RELAY');
  expect(location()).toContain('q=RELAY');
  expect(folderNav().getAllByRole('button').map((b) => b.textContent)).toEqual(['No project1', 'website1']);
  expect(listTitles()).toEqual(['Fix the relay']);
  expect(draggable()).toBe(false);
  await userEvent.clear(box);
  await userEvent.type(box, 'zzz');
  expect(screen.getByText('Nothing in the backlog matches “zzz”.')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'clear search' }));
  expect(location()).not.toContain('q=');
  expect(draggable()).toBe(true);
});

test('title filter: a folder with no match is hidden and the empty line names the query when the selected folder is left empty', () => {
  setAgents({ a: rec({ label: 'a', title: 'Fix the relay' }) });
  renderBacklog('/tasks?tab=backlog&q=nomatch');
  expect(screen.getByText('Nothing in the backlog matches “nomatch”.')).toBeInTheDocument();
});

// ---- priority headings -----------------------------------------------------
const bandSeed = () => setAgents({
  h1: rec({ label: 'h1', title: 'Urgent one', priority: 'high', queued_at: 40 }),
  h2: rec({ label: 'h2', title: 'Urgent two', priority: 'high', queued_at: 30 }),
  n1: rec({ label: 'n1', title: 'Plain one', priority: 'normal', queued_at: 20 }),
  l1: rec({ label: 'l1', title: 'Whenever', priority: 'low', queued_at: 10 }),
});
const headings = () => Array.from(document.querySelectorAll('[data-band-heading]')).map((e) => e.textContent);

test('priority headings under Folder order and the Priority sort, none under any other sort', () => {
  localStorage.clear();
  bandSeed();
  const first = renderBacklog();
  expect(headings()).toEqual(['High · 2', 'Normal · 1', 'Low · 1']);
  // the rows no longer repeat their own priority
  expect(screen.queryByText(/· High/)).toBeNull();
  first.unmount();
  const second = renderBacklog('/tasks?tab=backlog&sort=priority');
  expect(headings()).toEqual(['High · 2', 'Normal · 1', 'Low · 1']);
  second.unmount();
  renderBacklog('/tasks?tab=backlog&sort=newest');
  expect(headings()).toEqual([]);
  expect(screen.getAllByText(/· High/).length).toBe(2);
});

test('one band means no headings', () => {
  setAgents({ a: rec({ label: 'a', title: 'A', priority: 'high' }), b: rec({ label: 'b', title: 'B', priority: 'high' }) });
  renderBacklog();
  expect(headings()).toEqual([]);
});

test('arrow keys step over headings from row to row', async () => {
  localStorage.clear();
  bandSeed();
  renderBacklog('/tasks?tab=backlog&task=h2');
  screen.getByRole('button', { name: 'Urgent two' }).focus();
  await userEvent.keyboard('{ArrowDown}');
  expect(location()).toContain('task=n1');
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Plain one' }));
});

test('a drop that would cross a heading is refused', () => {
  localStorage.clear();
  bandSeed();
  renderBacklog();
  const list = screen.getByRole('list');
  const rowsEls = Array.from(list.querySelectorAll('[data-brow]')) as HTMLElement[];
  rowsEls.forEach((el, i) => { el.getBoundingClientRect = () => ({ top: i * 50, height: 50, bottom: i * 50 + 50 } as DOMRect); });
  const dataTransfer = { effectAllowed: '', setData: () => {}, getData: () => '' };
  const at = (e: Event, y: number) => { Object.defineProperty(e, 'clientY', { value: y }); return e; };
  const dropAt = (y: number) => {
    fireEvent.dragStart(rowsEls[0], { dataTransfer });   // an urgent row
    fireEvent(list, at(createEvent.dragOver(list, { dataTransfer }), y));
    fireEvent(list, at(createEvent.drop(list, { dataTransfer }), y));
  };
  dropAt(160);   // between "Plain one" and "Whenever": no urgent neighbour
  expect(connection.act).not.toHaveBeenCalledWith('task_reorder', expect.anything());
  dropAt(60);    // inside its own band
  expect(connection.act).toHaveBeenCalledWith('task_reorder', expect.objectContaining({ label: 'h1' }));
});

// ---- the open item is always visible -----------------------------------------
const manyRows = () => {
  const o: Record<string, AgentRecord> = {};
  for (let i = 0; i < 60; i++) o[`t${i}`] = rec({ label: `t${i}`, title: `Item ${i}`, queued_at: 1000 - i });
  setAgents(o);
};

test('?task= naming an item on page 3 opens page 3 with that row current', () => {
  manyRows();
  renderBacklog('/tasks?tab=backlog&task=t55', { openTask: rec({ label: 't55', title: 'Item 55' }) });
  expect(location()).toContain('page=3');
  expect(screen.getByRole('button', { name: 'Item 55' })).toHaveAttribute('aria-current', 'true');
});

test('a link opened before the list has arrived still turns to the item\'s page once it does', () => {
  renderBacklog('/tasks?tab=backlog&task=t55', { openTask: rec({ label: 't55', title: 'Item 55' }) });
  expect(location()).not.toContain('page=');
  act(() => manyRows());
  expect(location()).toContain('page=3');
  expect(screen.getByRole('button', { name: 'Item 55' })).toHaveAttribute('aria-current', 'true');
});

test('the Next: line names the item without its markdown', () => {
  setAgents({ a: rec({ label: 'a', title: '## **Renew** the `domain`', executor: 'assistant' }) });
  renderBacklog();
  expect(screen.getByRole('button', { name: 'Run next' }).parentElement).toHaveAttribute('title', 'Next: Renew the domain');
});

test('a row click does not move the page', async () => {
  manyRows();
  renderBacklog('/tasks?tab=backlog&page=2');
  await userEvent.click(screen.getByRole('button', { name: 'Item 30' }));
  expect(location()).toContain('page=2');
  expect(location()).toContain('task=t30');
});

test('an open item hidden by the filters is said so, with a way back', async () => {
  manyRows();
  renderBacklog('/tasks?tab=backlog&task=t5&q=zzz');
  // nothing matches "zzz" anywhere, so the whole backlog is empty under the filter
  expect(screen.getByText(/The open item is hidden by the filters\./)).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
  expect(location()).not.toContain('q=');
  expect(screen.queryByText(/hidden by the filters/)).toBeNull();
  expect(screen.getByRole('button', { name: 'Item 5' })).toHaveAttribute('aria-current', 'true');
});

test('on a phone the toolbar is the same three things', () => {
  bp.desktop = false; bp.wide = false;
  setAgents({ a: rec({ label: 'a', title: 'Only one' }) });
  renderBacklog();
  const bar = screen.getByTestId('backlog-toolbar');
  expect(within(bar).getAllByRole('button').map((b) => b.textContent)).toEqual(['Filter', 'Run next']);
});

// ---- a project folder is grouped by the project's own sections ---------

function sectioned() {
  const rows = [
    { n: 0, task_line_id: 'l1', title: '**1.1 Desk store**', done: true, heading: '1. Desk store', line_from: 1, line_to: 1, board: '' },
    { n: 1, task_line_id: 'l2', title: '**3.3 Section 3: why voice**', done: false, heading: '3. Homepage', line_from: 2, line_to: 2, board: 'queued' },
    { n: 2, task_line_id: 'l3', title: '**3.9 Section 8: numbers**', done: false, heading: '3. Homepage', line_from: 3, line_to: 3, board: 'queued' },
    { n: 3, task_line_id: 'l4', title: '**4.1 Build the pricing page**', done: false, heading: '4. Pricing', line_from: 4, line_to: 4, board: 'queued' },
  ];
  setProjects([project('website', [], { name: 'Website', tasks: { done: 1, open: 3, board_open: 3, rows } })]);
  setAgents({
    a: rec({ label: 'a', title: '3.3 Section 3: why voice', task_line_id: 'l2', project_slug: 'website' }),
    b: rec({ label: 'b', title: '3.9 Section 8: numbers', task_line_id: 'l3', project_slug: 'website' }),
    c: rec({ label: 'c', title: '4.1 Build the pricing page', task_line_id: 'l4', project_slug: 'website' }),
  });
}

test('a project folder groups its rows under the project\'s sections, with how many are left in each', () => {
  sectioned();
  renderBacklog('/tasks?tab=backlog&folder=website');
  const heads = Array.from(document.querySelectorAll('[data-section-heading]')).map((h) => h.textContent);
  expect(heads).toEqual(['3. Homepage2 left', '4. Pricing1 left']);
  // the number sits in its own column; the title is after it
  const row = screen.getByRole('button', { name: '3.3 Section 3: why voice' });
  expect(row.textContent).toMatch(/^3\.3Section 3: why voice/);
});

test('a project folder says how far along it is, with Open project, beneath the toolbar', () => {
  sectioned();
  renderBacklog('/tasks?tab=backlog&folder=website');
  expect(screen.getByText('Website · 1 of 4 done')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Open project ›' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Run next' }).parentElement).toHaveAttribute('title', 'Next: 3.3 Section 3: why voice');
});

test('a chosen sort leaves the sections behind: the list is flat again', () => {
  sectioned();
  renderBacklog('/tasks?tab=backlog&folder=website&sort=title');
  expect(document.querySelectorAll('[data-section-heading]')).toHaveLength(0);
  expect(listTitles()).toHaveLength(3);
});

test('a row\'s category chip sits on the muted line', () => {
  setAgents({ a: rec({ label: 'a', title: 'Tagged', category: 'Work', due: '2999-11-14' }) });
  renderBacklog();
  const meta = document.querySelector('[data-brow-meta]') as HTMLElement;
  expect(meta.textContent).toContain('Work');
  expect(meta.textContent).toContain('due 14 Nov');
});
