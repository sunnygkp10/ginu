import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { AgentRecord, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents, useProjects } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { DetailPopup, parseProjectFilter, TasksScreen } from './TasksScreen';
import { TaskCard } from './TaskCard';

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location">{loc.pathname}{loc.search}</div>;
}

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const bp = vi.hoisted(() => ({ desktop: true }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));
vi.mock('../../app/useWide', () => ({ useIsWide: () => false }));

const FRESH = () => Date.now() / 1000 - 600;

// Shaped like the 253-of-254 production records the destructive-edit bug
// actually hit: no `project`, bound only by `task_line_id`.
const rec = (changes: Partial<AgentRecord> = {}): AgentRecord => ({
  label: 'website-42', title: 'Ship the thing', task: 'do the thing',
  status: 'queued', executor: 'assistant', priority: 'normal',
  project: '', task_line_id: 'line-abc', due: '', ...changes,
}) as AgentRecord;

// A project carrying one stamped tasks.md checkbox line. Fixtures below
// mostly set `project_slug` directly now (unified-state Phase 1/4: it's
// server-resolved, never re-derived from these here) — this stays in use
// only where a test cares about the `projects` slice itself (option
// lists, archived status), not about resolving a record to a project.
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

beforeEach(() => {
  vi.clearAllMocks();
  bp.desktop = true;
  useWiredStore.getState().setFromHello({}, ['task_edit', 'task_prompt']);
  vi.mocked(connection.act).mockImplementation((name, _params, cb) => {
    if (name === 'task_prompt') cb?.(true, '', { prompt: 'the full brief' });
    return '';
  });
});

const detail = (r: AgentRecord) => render(
  <MemoryRouter><DetailPopup r={r} onClose={() => {}} onOpenLog={() => {}} /></MemoryRouter>);

test('changing only priority sends no project field, leaving task_line_id alone', async () => {
  const user = userEvent.setup();
  detail(rec());
  await user.click(screen.getByRole('button', { name: 'edit Priority' }));
  await user.click(screen.getByRole('option', { name: 'High' }));
  const call = vi.mocked(connection.act).mock.calls.find(([name]) => name === 'task_edit');
  expect(call).toBeTruthy();
  const payload = call?.[1] as Record<string, unknown>;
  expect(payload).not.toHaveProperty('project');
  expect(payload).toEqual({ label: 'website-42', priority: 'high' });
});

test('editing the title in place sends only the title', async () => {
  const user = userEvent.setup();
  detail(rec());
  await user.click(screen.getByRole('button', { name: 'edit title: Ship the thing' }));
  const field = screen.getByRole('textbox', { name: 'title' });
  await user.clear(field);
  await user.type(field, 'Ship it{Enter}');
  const call = vi.mocked(connection.act).mock.calls.find(([name]) => name === 'task_edit');
  expect(call?.[1]).toEqual({ label: 'website-42', title: 'Ship it' });
});

// T7.1: the detail popup's project row — shared by the board, the
// backlog and (later) History, since all three open this one component.
// `project_slug` is resolved server-side (unified-state §1.2c); the popup
// just reads it, never re-derives it from `task_line_id` client-side.
test('the detail popup shows the record\'s resolved project', () => {
  render(
    <MemoryRouter>
      <DetailPopup r={rec({ project_slug: 'website' })} onClose={() => {}} onOpenLog={() => {}} />
    </MemoryRouter>,
  );
  expect(screen.getByText('website')).toBeInTheDocument();
});

test('the detail popup says "No project" when project_slug is empty — never guesses', () => {
  render(
    <MemoryRouter>
      <DetailPopup r={rec({ project_slug: '' })} onClose={() => {}} onOpenLog={() => {}} />
    </MemoryRouter>,
  );
  expect(within(screen.getByRole('group', { name: 'Project' })).getByText('None')).toBeInTheDocument();
  expect(screen.queryByText('website')).not.toBeInTheDocument();
});

test('a failed card keeps a permanent error border; a seen finished card is not dimmed', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      f1: rec({ label: 'f1', status: 'failed', title: 'Broke card', seen_at: 1, terminal_at: FRESH() }),
      f2: rec({ label: 'f2', status: 'finished', title: 'Shipped card', seen_at: 1, terminal_at: FRESH() }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  const failedCard = screen.getByText('Broke card').closest('[role="group"]') as HTMLElement;
  const finishedCard = screen.getByText('Shipped card').closest('[role="group"]') as HTMLElement;
  expect(failedCard.style.borderLeft).toContain('var(--error)');
  expect(finishedCard.style.borderLeft).toBe('');
  expect(finishedCard.style.opacity).toBe('');
  expect(screen.getByText(/^Failed/)).toBeInTheDocument();
  expect(screen.getByText(/^Finished/)).toBeInTheDocument();
});

// Next up is derived (design §4.2): each active project's Run-next task, plus
// loose tasks due within a week. An undated loose task is the Backlog's.
const tomorrow = () => {
  const d = new Date(Date.now() + 86_400_000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
};

test('Next up holds what runs next, not every queued record; the Backlog tab carries the full count', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-1', 'line-2'])],
  }, 1);
  useAgents.getState().apply({
    agents: {
      p1: rec({ label: 'p1', status: 'queued', title: 'Website first', task_line_id: 'line-1', project_slug: 'website' }),
      p2: rec({ label: 'p2', status: 'queued', title: 'Website second', task_line_id: 'line-2', project_slug: 'website' }),
      q1: rec({ label: 'q1', status: 'queued', title: 'Due tomorrow', task_line_id: '', due: tomorrow() }),
      q2: rec({ label: 'q2', status: 'queued', title: 'Undated old one', task_line_id: '' }),
    },
    scratchpad: {},
  }, 1);
  render(
    <MemoryRouter initialEntries={['/tasks']}>
      <LocationProbe />
      <TasksScreen />
    </MemoryRouter>,
  );
  expect(screen.getByText('Website first')).toBeInTheDocument();
  expect(screen.getByText('Due tomorrow')).toBeInTheDocument();
  expect(screen.queryByText('Website second')).not.toBeInTheDocument();
  expect(screen.queryByText('Undated old one')).not.toBeInTheDocument();
  expect(screen.getByText('Next up · 2')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Backlog · 4' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=backlog');
});

test('Next up says so when nothing is queued to run, and links to the Backlog', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({ agents: {
    q2: rec({ label: 'q2', status: 'queued', title: 'Undated old one', task_line_id: '' }),
  }, scratchpad: {} }, 1);
  render(<MemoryRouter initialEntries={['/tasks']}><LocationProbe /><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Nothing queued to run.')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Open backlog →' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=backlog');
});

test('Next up puts the project active for voice first, and loose tasks newest created first', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: 'relay',
    projects: [{ ...project('website', ['line-w']), updated_at: 99 }, { ...project('relay', ['line-r']), updated_at: 1 }],
  }, 1);
  useAgents.getState().apply({
    agents: {
      w1: rec({ label: 'w1', status: 'queued', title: 'Website one', task_line_id: 'line-w', project_slug: 'website' }),
      r1: rec({ label: 'r1', status: 'queued', title: 'Relay one', task_line_id: 'line-r', project_slug: 'relay' }),
      o1: rec({ label: 'o1', status: 'queued', title: 'Older loose', task_line_id: '', due: tomorrow(), queued_at: 100 }),
      n1: rec({ label: 'n1', status: 'queued', title: 'Newer loose', task_line_id: '', due: tomorrow(), queued_at: 200 }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  const order = screen.getAllByRole('group', { name: /^(Relay|Website|Older|Newer)/ }).map((b) => b.getAttribute('aria-label'));
  expect(order).toEqual(['Relay one', 'Website one', 'Newer loose', 'Older loose']);
});

test('New task opens the one create dialog; there is no inline quick-add', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_queue']);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.queryByPlaceholderText('Add a task…')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'New task' }));
  expect(screen.getByRole('dialog', { name: /new task/i })).toBeInTheDocument();
});

test('the Backlog tab\'s count carries the active project filter across the switch', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-w']), project('other', ['line-o'])],
  }, 1);
  useAgents.getState().apply({
    agents: {
      q1: rec({ label: 'q1', status: 'queued', title: 'Website work',
               task_line_id: 'line-w', project_slug: 'website' }),
      q2: rec({ label: 'q2', status: 'queued', title: 'Other work',
               task_line_id: 'line-o', project_slug: 'other' }),
    },
    scratchpad: {},
  }, 1);
  render(
    <MemoryRouter initialEntries={['/tasks?project=website']}>
      <LocationProbe />
      <TasksScreen />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('tab', { name: 'Backlog · 1' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?project=website&tab=backlog');
});

// Unlike the old pointer (which disappeared at zero), the tab is always
// there and just reads zero — `other`'s queued record proves the count is
// genuinely scoped to the filter, not just coincidentally zero board-wide.
test('the Backlog tab reads zero rather than disappearing when the filtered project has no queued work', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-w']), project('other', ['line-o'])],
  }, 1);
  useAgents.getState().apply({
    agents: {
      r1: rec({ label: 'r1', status: 'running', title: 'Website work',
               task_line_id: 'line-w', project_slug: 'website' }),
      q1: rec({ label: 'q1', status: 'queued', title: 'Other work',
               task_line_id: 'line-o', project_slug: 'other' }),
    },
    scratchpad: {},
  }, 1);
  render(
    <MemoryRouter initialEntries={['/tasks?project=website']}>
      <LocationProbe />
      <TasksScreen />
    </MemoryRouter>,
  );
  expect(screen.getByRole('tab', { name: 'Backlog · 0' })).toBeInTheDocument();
});

// ---- T6.1: the History tab ------------------------------------------------

test('the History tab switches the URL, hides the board panel and shows the history panel', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  render(
    <MemoryRouter initialEntries={['/tasks']}>
      <LocationProbe />
      <TasksScreen />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('tab', { name: 'History' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=history');
  expect(document.getElementById('tasks-panel-board')).toHaveAttribute('hidden');
  expect(screen.getByText('history — not wired to a backend yet')).toBeInTheDocument();
});

// R9: DONE's own "History →" link is the direct hop from the lane a person
// is already looking at, on top of the tab strip itself.
test('the Done lane\'s "View all in History →" link switches to the History tab', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { d1: rec({ label: 'd1', status: 'finished', title: 'Finished one', terminal_at: FRESH() }) },
    scratchpad: {},
  }, 1);
  render(
    <MemoryRouter initialEntries={['/tasks']}>
      <LocationProbe />
      <TasksScreen />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('button', { name: 'View all in History →' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=history');
});

// Bug: the board filter matched `r.project`, empty on 253/254 live
// records, so "Open board" from a project page always showed nothing.
// Resolution is `project_slug` (server-resolved from `task_line_id`,
// unified-state §1.2c), never the dead `project` field.
test('the filter narrows on project_slug, not the empty project field', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      r1: rec({ label: 'r1', status: 'running', title: 'Ship the website',
               task_line_id: 'line-w', project_slug: 'website' }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks?project=website']}><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Ship the website')).toBeInTheDocument();
});

// decision 0035: a record with no project_slug is excluded by a project
// filter, never shown under every project as a wider guess would do.
test('a record with no project_slug is excluded by a project filter, not shown under every project', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      r1: rec({ label: 'r1', status: 'running', title: 'Ship the website',
               task_line_id: 'line-w', project_slug: 'website' }),
      r2: rec({ label: 'r2', status: 'running', title: 'Unresolvable work',
               task_line_id: 'line-nowhere', project_slug: '' }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks?project=website']}><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Ship the website')).toBeInTheDocument();
  expect(screen.queryByText('Unresolvable work')).not.toBeInTheDocument();
});

test('phone view stacks Blocked, Running, Next up, Done', () => {
  bp.desktop = false;
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Running one' }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Blocked · 0')).toBeInTheDocument();
  expect(screen.getByText('Running one')).toBeInTheDocument();
  expect(screen.getByText('Next up · 0')).toBeInTheDocument();
  // Done sits collapsed behind `Done · N`
  expect(screen.getByRole('button', { name: /^Done · 0/ })).toBeInTheDocument();
});

test('BLOCKED stays a permanent column at 0 records, desktop — three lanes always render', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Running one' }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Blocked · 0')).toBeInTheDocument();
  expect(screen.getByText('Running · 1')).toBeInTheDocument();
  expect(screen.getByText('Done · 0')).toBeInTheDocument();
  // the empty-lane placeholder — BLOCKED did not just vanish
  expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(1);
});

test('BLOCKED stays a permanent column at 0 records, phone width', () => {
  bp.desktop = false;
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Running one' }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Blocked · 0')).toBeInTheDocument();
  expect(screen.getByText('Running one')).toBeInTheDocument();
});

// ---- T6.2: DONE's rolling 24h window --------------------------------------

const HOUR = 3600;

test('a finished record older than 24h no longer renders in DONE', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      old: rec({
        label: 'old', status: 'finished', title: 'Old finished one',
        terminal_at: Date.now() / 1000 - 25 * HOUR,
      }),
      recent: rec({
        label: 'recent', status: 'finished', title: 'Recent finished one',
        terminal_at: Date.now() / 1000 - HOUR,
      }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.queryByText('Old finished one')).not.toBeInTheDocument();
  expect(screen.getByText('Recent finished one')).toBeInTheDocument();
  expect(screen.getByText('Done · 1')).toBeInTheDocument();
});

// The server's rule (`tasks_page`): updated_at is the last resort, and a
// record with no clock at all ages out instead of staying forever.
test('a terminal record with no terminal_at or done_at is dated by updated_at; with no clock it ages out', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      undated: rec({
        label: 'undated', status: 'finished', title: 'Undated finished one',
        terminal_at: 0, done_at: 0, updated_at: FRESH(),
      }),
      clockless: rec({
        label: 'clockless', status: 'finished', title: 'Clockless finished one',
        terminal_at: 0, done_at: 0, updated_at: 0,
      }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Undated finished one')).toBeInTheDocument();
  expect(screen.queryByText('Clockless finished one')).not.toBeInTheDocument();
  expect(screen.getByText('Done · 1')).toBeInTheDocument();
});

// the ticked-reminder path (T1.1) sets done_at, not terminal_at directly —
// falls back correctly rather than reading as "undated" and staying forever.
test('a ticked reminder never enters Done, however fresh — History serves it', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      d1: rec({
        label: 'd1', status: 'done', executor: 'me', title: 'Ticked reminder',
        terminal_at: 0, done_at: Date.now() / 1000 - HOUR,
      }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.queryByText('Ticked reminder')).not.toBeInTheDocument();
  expect(screen.getByText('Done · 0')).toBeInTheDocument();
});

// The head carries one number — the cards in the lane. An unseen finish keeps
// its dot and sorts first; it is no longer counted beside the name.
test('an unseen finish keeps its dot and sorts first, and the head carries no "new" count', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      seen: rec({ label: 'seen', status: 'finished', title: 'Seen one', terminal_at: FRESH(), updated_at: FRESH() + 100, seen_at: 5 }),
      fresh: rec({ label: 'fresh', status: 'finished', title: 'Fresh one', terminal_at: FRESH(), updated_at: FRESH(), seen_at: 0 }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.queryByText(/new/)).not.toBeInTheDocument();
  expect(screen.getByText('Done · 2')).toBeInTheDocument();
  expect(screen.getAllByLabelText('not yet viewed')).toHaveLength(1);
  const titles = screen.getAllByRole('group', { name: /one$/ }).map((b) => b.getAttribute('aria-label'));
  expect(titles).toEqual(['Fresh one', 'Seen one']);
});

test('Done shows every card in the window and scrolls — no five-card cap, no "all N" button', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  const agents: Record<string, AgentRecord> = {};
  for (let i = 0; i < 9; i++) {
    agents[`d${i}`] = rec({ label: `d${i}`, status: 'finished', title: `Done ${i}`, terminal_at: FRESH(), updated_at: FRESH() - i, seen_at: 1 });
  }
  useAgents.getState().apply({ agents, scratchpad: {} }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Done · 9')).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: /^Done \d$/ })).toHaveLength(9);
  expect(screen.queryByRole('button', { name: /^all \d+$/ })).toBeNull();
});

// ---- the project filter (T5.1 predicate, T5.2 control) -------------------

/** three projects, one running card each — the smallest board on which
 *  "the union of two" is distinguishable from "everything". */
function threeProjectBoard() {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-w']), project('relay', ['line-r']), project('docs', ['line-d'])],
  }, 1);
  useAgents.getState().apply({
    agents: {
      r1: rec({ label: 'r1', status: 'running', title: 'Ship the website',
               task_line_id: 'line-w', project_slug: 'website' }),
      r2: rec({ label: 'r2', status: 'running', title: 'Fix the relay',
               task_line_id: 'line-r', project_slug: 'relay' }),
      r3: rec({ label: 'r3', status: 'running', title: 'Write the docs',
               task_line_id: 'line-d', project_slug: 'docs' }),
    },
    scratchpad: {},
  }, 1);
}

const openBoard = (url = '/tasks') => render(
  <MemoryRouter initialEntries={[url]}>
    <LocationProbe />
    <TasksScreen />
  </MemoryRouter>,
);

test('parseProjectFilter reads the comma contract, and an unnamed project filters nothing', () => {
  expect(Array.from(parseProjectFilter('website,relay')).sort()).toEqual(['relay', 'website']);
  expect(parseProjectFilter('website').has('website')).toBe(true);
  // a URL that names no project shows every project, never an empty board
  expect(parseProjectFilter(null).size).toBe(0);
  expect(parseProjectFilter(',, ,').size).toBe(0);
});

// R5: the link every project page's "open board" produces.
test('/tasks?project=website shows the website work and only that', () => {
  threeProjectBoard();
  openBoard('/tasks?project=website');
  expect(screen.getByText('Ship the website')).toBeInTheDocument();
  expect(screen.queryByText('Fix the relay')).not.toBeInTheDocument();
  expect(screen.queryByText('Write the docs')).not.toBeInTheDocument();
});

const filterButton = () => screen.getByRole('button', { name: /^Filter/ });
const openFilter = async (user = userEvent.setup()) => { await user.click(filterButton()); return user; };

test('selecting two projects in the Filter control shows the union of both, and says so in the URL', async () => {
  const user = userEvent.setup();
  threeProjectBoard();
  openBoard();
  await openFilter(user);
  await user.click(screen.getByRole('checkbox', { name: 'website' }));
  await user.click(screen.getByRole('checkbox', { name: 'relay' }));
  expect(screen.getByText('Ship the website')).toBeInTheDocument();
  expect(screen.getByText('Fix the relay')).toBeInTheDocument();
  expect(screen.queryByText('Write the docs')).not.toBeInTheDocument();
  // the comma survives the round trip (URLSearchParams writes it as %2C;
  // both forms parse back to the same two slugs)
  expect(decodeURIComponent(screen.getByTestId('location').textContent ?? ''))
    .toBe('/tasks?project=relay,website');
  // the button counts what is set, and each value is a chip that removes itself
  expect(filterButton()).toHaveTextContent('Filter · 2');
  const chips = screen.getByRole('group', { name: 'Active filters' });
  await user.click(within(chips).getByRole('button', { name: 'remove filter website' }));
  expect(screen.queryByText('Ship the website')).not.toBeInTheDocument();
  expect(filterButton()).toHaveTextContent('Filter · 1');
});

test('the Filter control shows project names, and only projects with a card on the board plus whatever the URL asks for', async () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    // `docs` is a real project with no card on the board — filtering to
    // it could only ever empty the board, so it is not offered
    projects: [{ ...project('website', ['line-w']), name: 'The Website' }, project('docs', ['line-d'])],
  }, 1);
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Ship the website',
                        task_line_id: 'line-w', project_slug: 'website' }) },
    scratchpad: {},
  }, 1);
  openBoard();
  await openFilter();
  const group = screen.getByRole('group', { name: 'Project' });
  expect(within(group).getAllByRole('checkbox').map((o) => o.textContent)).toEqual(['The Website']);
});

test('with nothing set there is no chip row and the button just says Filter', () => {
  threeProjectBoard();
  openBoard();
  expect(filterButton()).toHaveTextContent(/^Filter$/);
  expect(screen.queryByRole('group', { name: 'Active filters' })).toBeNull();
});

test('at desktop width the Filter control is an anchored popover, not the InfoPanel flyout', async () => {
  threeProjectBoard();
  openBoard();
  await openFilter();
  expect(screen.getByRole('group', { name: 'Project' })).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('below md the Filter control keeps InfoPanel\'s bottom sheet', async () => {
  bp.desktop = false;
  threeProjectBoard();
  openBoard();
  await openFilter();
  expect(screen.getByRole('dialog', { name: 'Filter' })).toBeInTheDocument();
  expect(screen.getByRole('group', { name: 'Project' })).toBeInTheDocument();
});

test('the Filter control is operable by keyboard alone, and Escape gives the button its focus back', async () => {
  const user = userEvent.setup();
  threeProjectBoard();
  openBoard();
  const trigger = filterButton();
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  for (let i = 0; i < 14 && document.activeElement !== trigger; i++) await user.tab();
  expect(document.activeElement).toBe(trigger);
  await user.keyboard('{Enter}');
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  const rows = within(screen.getByRole('group', { name: 'Project' })).getAllByRole('checkbox');
  expect(rows.map((o) => o.textContent)).toEqual(['docs', 'relay', 'website']);
  rows[2].focus();
  await user.keyboard('{Enter}');
  expect(rows[2]).toHaveAttribute('aria-checked', 'true');
  expect(screen.queryByText('Fix the relay')).not.toBeInTheDocument();
  await user.keyboard('{Escape}');
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(document.activeElement).toBe(trigger);
});

test('an unrecognised status folds into Done and counts as unseen', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: { weird: rec({ label: 'weird', status: 'weird-new-status', title: 'A weird one', terminal_at: FRESH() }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('A weird one')).toBeInTheDocument();
  expect(screen.getByLabelText('not yet viewed')).toBeInTheDocument();
});

// tbqueuedead — the pencil, the bin and the priority badge went from
// `lane(r) === 'queued'` to `r.status === 'queued'` so they'd render on
// Backlog (every record there is `status: 'queued'`, and `lane()` is null
// for all of them). The board must stay exactly as before: nothing on it
// is ever `status: 'queued'` (T3.1), so none of these should start showing
// up there just because the test now reads the record instead of the lane.
test('the board never shows a queued-only affordance — priority badge or edit — whatever the record\'s priority', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_delete']);
  useAgents.getState().apply({
    agents: {
      r1: rec({ label: 'r1', status: 'running', title: 'Running high', priority: 'high' }),
      b1: rec({ label: 'b1', status: 'blocked', title: 'Blocked high', priority: 'high' }),
      f1: rec({ label: 'f1', status: 'finished', title: 'Finished high', priority: 'high', seen_at: 1, terminal_at: FRESH() }),
    },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.getByText('Running high')).toBeInTheDocument();
  expect(screen.getByText('Blocked high')).toBeInTheDocument();
  expect(screen.getByText('Finished high')).toBeInTheDocument();
  // the priority badge is queued-only — never on the board, whatever the priority
  expect(screen.queryByText('↑ high')).not.toBeInTheDocument();
  // edit only ever reaches a brief before it runs — never on the board
  expect(screen.queryByRole('button', { name: /^edit / })).not.toBeInTheDocument();
  // delete lives in the detail's ⋯ menu now, never on a card
  expect(screen.queryByRole('button', { name: 'delete Running high' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'delete Blocked high' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'delete Finished high' })).not.toBeInTheDocument();
});

// T3.7 — BLOCKED is a permanent column at 0 records, with no layout shift
// at the moment attention matters (R2). The structural claim is stronger
// than a screenshot: LANES is a fixed four-entry literal rendered
// unconditionally into `repeat(4, minmax(0, 1fr))` (boardbuild: Next up
// rejoined the grid), so BLOCKED's track is one of four equal fractions
// whatever it holds, and minmax(0, 1fr) stops content widening it. On the
// phone `phoneOrder` is the literal ['blocked', 'running', 'queued',
// 'done'] — BLOCKED first, always present; Review (finished work awaiting you) sits
// after it.
test('THE RULE: BLOCKED holds its column at 0 records — five equal tracks either way', () => {
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Running card' }) },
    scratchpad: {},
  }, 1);
  const { container } = render(<MemoryRouter><TasksScreen /></MemoryRouter>);

  const grid = container.querySelector('[style*="repeat(5"]') as HTMLElement;
  expect(grid).toBeTruthy();
  expect(grid.style.gridTemplateColumns).toBe('repeat(5, minmax(0, 1fr))');
  expect(grid.children).toHaveLength(5);
  expect(screen.getByText(/^Blocked · 0$/)).toBeVisible();
  // the empty lane's placeholder, so the column has height as well as
  // width — BLOCKED is track index 2 (Next up, RUNNING, BLOCKED, REVIEW, DONE)
  expect(grid.children[2].textContent).toContain('—');
});

test('THE RULE: the same five tracks when BLOCKED is the one holding records', () => {
  useAgents.getState().apply({
    agents: { b1: rec({ label: 'b1', status: 'blocked', title: 'Needs you' }) },
    scratchpad: {},
  }, 1);
  const { container } = render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  const grid = container.querySelector('[style*="repeat(5"]') as HTMLElement;
  expect(grid.style.gridTemplateColumns).toBe('repeat(5, minmax(0, 1fr))');
  expect(grid.children).toHaveLength(5);
  expect(screen.getByText('Needs you')).toBeVisible();
});

test('THE RULE: at phone width BLOCKED still renders first, empty, with its placeholder', () => {
  bp.desktop = false;
  useAgents.getState().apply({
    agents: { r1: rec({ label: 'r1', status: 'running', title: 'Running card' }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  const heads = screen.getAllByText(/^(Blocked|Running|Done) · /).map((e) => (e.textContent || '').split(' · ')[0]);
  expect(heads[0]).toBe('Blocked');
  // Next up is also empty here (no loose queued records), so more than
  // one lane shows the placeholder — any one of them proves the column
  // has height as well as width
  expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(1);
});

// ---- Next up: run gating -------------------------------------------------------

test('Next up\'s ▶ on a loose task opens the run confirm, not a bare task_run', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_run']);
  useAgents.getState().apply({
    agents: { q1: rec({ label: 'q1', status: 'queued', title: 'Loose task', task_line_id: '', due: tomorrow() }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: 'run Loose task now' }));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
  expect(screen.getByText('Run “Loose task” now?')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Run now' }));
  expect(connection.act).toHaveBeenCalledWith('task_run', { label: 'q1' }, expect.any(Function));
});

// T4.3's rule, reaffirmed with the lane back: Next up's own DetailPopup
// (the same shared popup the whole screen uses) still confirms too.
test('Next up\'s DetailPopup Run now confirms too — no single-click run path anywhere', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_run']);
  useAgents.getState().apply({
    agents: { q1: rec({ label: 'q1', status: 'queued', title: 'Popup task', task_line_id: '', due: tomorrow() }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  fireEvent.click(screen.getByText('Popup task'));
  fireEvent.click(screen.getByRole('button', { name: 'Run' }));
  expect(connection.act).not.toHaveBeenCalledWith('task_run', expect.anything(), expect.anything());
  expect(screen.getByText('Run “Popup task” now?')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Run now' }));
  expect(connection.act).toHaveBeenCalledWith('task_run', { label: 'q1' }, expect.any(Function));
});

// ---- the two tabs, and D5's fix (§3.1, §3.5) --------------------------

test('the Backlog tab renders a populated list on arrival, not six collapsed headings', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', ['line-w'])],
  }, 1);
  useAgents.getState().apply({
    agents: { w1: rec({ label: 'w1', status: 'queued', title: 'Bound task',
                        task_line_id: 'line-w', project_slug: 'website' }) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks?tab=backlog']}><TasksScreen /></MemoryRouter>);
  // (the hidden Board panel also lists it: it is website's Run-next task)
  expect(screen.getAllByText('Bound task').length).toBeGreaterThan(0);
});

// D5: the board honoured `?task=` already; the backlog inherited the URL
// contract but not the code (research §2). Now there is only ONE detail
// popup for both tabs (this file's own), so the fix is structural rather
// than a second copy of the read.
test('?task= opens the shared detail on the Backlog tab and selects the folder that holds it', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  const lineIds = Array.from({ length: 14 }, (_, i) => `line-${i}`);
  useProjects.getState().apply({
    products: [], active: '',
    projects: [project('website', lineIds)],
  }, 1);
  const agents: Record<string, AgentRecord> = {};
  lineIds.forEach((id, i) => {
    agents[`w${i}`] = rec({ label: `w${i}`, status: 'queued', title: `Task ${i}`,
                            task_line_id: id, project_slug: 'website', sort_key: i });
  });
  useAgents.getState().apply({ agents, scratchpad: {} }, 1);
  render(
    <MemoryRouter initialEntries={['/tasks?tab=backlog&task=w13']}>
      <TasksScreen />
    </MemoryRouter>,
  );
  // the item opens in Backlog's own reader; the list beside it is website's
  expect(screen.queryByRole('dialog', { name: 'Task 13' })).toBeNull();
  const backlog = document.getElementById('tasks-panel-backlog') as HTMLElement;
  expect(within(backlog).getByRole('button', { name: 'Task 13' })).toHaveAttribute('aria-current', 'true');
});

// permission modes §3.4 / §6.3: what Ginu decided for a task, from the task.
test('the detail popup counts the decisions Ginu made for this task and links to them', async () => {
  const { usePermissions } = await import('../../store/slices');
  const base = usePermissions.getState().data;
  usePermissions.getState().apply({ ...base, recent: [
    { ts: 1, outcome: 'judged_allow', label: 'website-42', obj: 'write outside the workspace: ~/x' },
    { ts: 2, outcome: 'notify', label: 'website-42', obj: 'edit a.py' },
    { ts: 3, outcome: 'ask', label: 'website-42', obj: 'push to origin main' },
    { ts: 4, outcome: 'judged_deny', label: 'another', obj: 'curl' },
  ] }, -1);
  const closed = vi.fn();
  render(
    <MemoryRouter>
      <DetailPopup r={rec({ status: 'running' })} onClose={closed} onOpenLog={() => {}} />
      <LocationProbe />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('button', { name: '2 decisions by Ginu →' }));
  expect(closed).toHaveBeenCalled();
  expect(screen.getByTestId('location')).toHaveTextContent('/settings/permissions?label=website-42');
  usePermissions.getState().apply(base, -1);
});

test('no decisions by Ginu: the popup says nothing about permissions', () => {
  render(<MemoryRouter><DetailPopup r={rec({ status: 'running' })} onClose={() => {}} onOpenLog={() => {}} /></MemoryRouter>);
  expect(screen.queryByText(/decisions? by Ginu/)).toBeNull();
});

test('a running card says when Ginu is checking a permission for it — and only while running', () => {
  const card = (r: AgentRecord) => render(<MemoryRouter><TaskCard r={r} onOpen={() => {}} onRun={() => {}} /></MemoryRouter>);
  const { unmount } = card(rec({ status: 'running', checking: 'write outside the workspace: ~/x' }));
  expect(screen.getByText('Ginu is checking… write outside the workspace: ~/x')).toBeInTheDocument();
  unmount();
  card(rec({ status: 'blocked', checking: 'stale', question: 'permission to push' }));
  expect(screen.queryByText(/Ginu is checking/)).toBeNull();
});

test('Done shows "Mark all seen" only with two or more unseen, and files task_seen once per unseen card', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_seen']);
  const done = (label: string, seen_at?: number) =>
    rec({ label, title: `Finished ${label}`, status: 'finished', terminal_at: FRESH(), seen_at } as Partial<AgentRecord>);
  useAgents.getState().apply({
    agents: { a: done('a'), b: done('b'), c: done('c', 5) }, scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks']}><TasksScreen /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: 'Mark all seen' }));
  const seen = vi.mocked(connection.act).mock.calls.filter(([n]) => n === 'task_seen').map(([, p]) => (p as { label: string }).label).sort();
  expect(seen).toEqual(['a', 'b']);
});

test('"Mark all seen" is absent with a single unseen card', () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'task_seen']);
  useAgents.getState().apply({
    agents: { a: rec({ label: 'a', status: 'finished', terminal_at: FRESH() }) }, scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks']}><TasksScreen /></MemoryRouter>);
  expect(screen.queryByRole('button', { name: 'Mark all seen' })).toBeNull();
});

test('Filter holds Project, Category and the workflow switch in plain words', async () => {
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt']);
  useAgents.getState().apply({
    agents: {
      a: rec({ label: 'a', project_slug: 'web', category: 'work' } as Partial<AgentRecord>),
      w: rec({ label: 'w', source: 'workflow:x' } as Partial<AgentRecord>),
    }, scratchpad: {},
  }, 1);
  render(<MemoryRouter initialEntries={['/tasks']}><TasksScreen /></MemoryRouter>);
  const user = userEvent.setup();
  await user.click(filterButton());
  expect(screen.getByRole('group', { name: 'Project' })).toBeInTheDocument();
  expect(screen.getByRole('group', { name: 'Category' })).toBeInTheDocument();
  await user.click(screen.getByRole('checkbox', { name: 'Include workflow tasks' }));
  expect(filterButton()).toHaveTextContent('Filter · 1');
  expect(screen.getByRole('button', { name: 'remove filter Include workflow tasks' })).toBeInTheDocument();
});

test('on History the one control also carries Status, and choosing it writes ?status= and returns to page 1', async () => {
  const user = userEvent.setup();
  useWiredStore.getState().setFromHello({ agents: 1 }, ['task_edit', 'task_prompt', 'history_list']);
  openBoard('/tasks?tab=history&page=3');
  await user.click(filterButton());
  await user.click(screen.getByRole('radio', { name: 'Awaiting review' }));
  expect(screen.getByTestId('location').textContent).toBe('/tasks?tab=history&status=awaiting_review');
});

test('on Backlog the tab row carries no Filter: the page draws its own toolbar beside its list', () => {
  openBoard('/tasks?tab=backlog');
  const tabRow = document.querySelector('[role="tablist"]')!.closest('div')!.parentElement as HTMLElement;
  expect(tabRow.querySelector('[data-tasks-filter]')).toBeNull();
  expect(within(screen.getByTestId('backlog-toolbar')).getByRole('button', { name: 'Filter' })).toBeInTheDocument();
});

// ---- Review is split out of Done ---------------------------------------

test('finished work awaiting your review is the Review column; Done holds the rest', () => {
  useAgents.getState().apply({
    agents: {
      rv: rec({ label: 'rv', status: 'finished', title: 'Check this one', outcome: 'awaiting_review', terminal_at: FRESH(), seen_at: 1 } as Partial<AgentRecord>),
      dn: rec({ label: 'dn', status: 'finished', title: 'Shipped already', outcome: 'merged_main', terminal_at: FRESH(), seen_at: 1 } as Partial<AgentRecord>),
    },
    scratchpad: {},
  }, 1);
  const { container } = render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  const grid = container.querySelector('[style*="repeat(5"]') as HTMLElement;
  expect(grid.children[3].textContent).toContain('Review · 1');
  expect(grid.children[3].textContent).toContain('Check this one');
  expect(grid.children[3].textContent).not.toContain('Shipped already');
  expect(grid.children[4].textContent).toContain('Done · 1');
  expect(grid.children[4].textContent).toContain('Shipped already');
});

test('a finished card no longer reads "resumable until"', () => {
  useAgents.getState().apply({
    agents: { rv: rec({ label: 'rv', status: 'finished', title: 'Check this one', outcome: 'awaiting_review', terminal_at: FRESH(), seen_at: 1, resumable_until: Date.now() / 1000 + 3600 } as Partial<AgentRecord>) },
    scratchpad: {},
  }, 1);
  render(<MemoryRouter><TasksScreen /></MemoryRouter>);
  expect(screen.queryByText(/resumable until/)).toBeNull();
});
