import { beforeEach, describe, expect, test, vi } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { AgentRecord, ReviewSlice, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useAgents, useReview } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { ProjectDetail } from './ProjectDetail';
import { projectFocus, projectStageLabel } from './projectFocus';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

function project(): WorkProject {
  return {
    slug: 'retry', name: 'Retry delivery', product: '', status: 'active',
    problem: 'Deliver each request once, even after a connection drops.',
    stage: 'design', stage_label: 'design stage', updated_at: 100,
    stages: {
      research: { exists: true, state: 'accepted', fact: '4 findings', updated_at: 100 },
      requirements: { exists: true, state: 'accepted', fact: '6 statements', updated_at: 100 },
      design: { exists: true, state: 'drafted', fact: 'assumptions: 2', updated_at: 100 },
      tasks: { exists: false, state: 'not-started', fact: '', updated_at: 0 },
    },
    tasks: { open: 0, done: 0, board_open: 0, rows: [] },
    learned: { total: 0, decisions: 0, conventions: 0 },
  };
}
const emptyReview: ReviewSlice = { active: {}, lease_paths: [], pending: [] };
const worker = (status: AgentRecord['status'], extras: Partial<AgentRecord> = {}) => ({
  label: `worker-${status}`, title: `Task ${status}`, project_slug: 'retry', status, ...extras,
}) as AgentRecord;

beforeEach(() => {
  vi.clearAllMocks();
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  useReview.getState().apply(emptyReview, 1);
  useWiredStore.getState().setFromHello({ projects: 1, agents: 1, review: 1 }, ['stage_review', 'note_edit', 'set_active']);
});

function Location() { const l = useLocation(); return <output>{l.pathname}{l.search}</output>; }
function mount(p = project()) {
  return render(<MemoryRouter initialEntries={['/work/projects/retry']}><ProjectDetail p={p} products={[]} active="" /><Location /></MemoryRouter>);
}

describe('project orientation', () => {
  test('half-drafted design: state, ownership and one next action precede the brief; no empty task section', () => {
    mount();
    const now = screen.getByRole('region', { name: 'Current project state' });
    expect(within(now).getByRole('heading', { name: 'Continue the design' })).toBeVisible();
    expect(within(now).getByText('Review and refine the design.')).toBeVisible();
    expect(within(now).getByText('Add a stage file when it helps, or just start on the tasks.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Review design' })).toBeEnabled();
    expect(screen.queryByText(/No tasks yet/)).not.toBeInTheDocument();
    expect(screen.queryByText('open the board ›')).not.toBeInTheDocument();
    expect(now.compareDocumentPosition(screen.getByText(project().problem)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test('review action sends exact project/stage, prevents double submission, and displays refusal', () => {
    mount();
    const button = screen.getByRole('button', { name: 'Review design' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(connection.act).toHaveBeenCalledTimes(1);
    expect(connection.act).toHaveBeenCalledWith('stage_review', { project: 'retry', stage: 'design' }, expect.any(Function));
    expect(screen.getByRole('button', { name: 'Review design' })).toBeDisabled();
  });

  test('failed review requests show the server reason and permit retry', () => {
    vi.mocked(connection.act).mockImplementation((_name, _params, cb) => { cb?.(false, 'File is leased by another review', undefined); return ''; });
    mount();
    fireEvent.click(screen.getByRole('button', { name: 'Review design' }));
    expect(screen.getByRole('alert')).toHaveTextContent('File is leased by another review');
    expect(screen.getByRole('button', { name: 'Review design' })).toBeEnabled();
  });

  test('an active review points to the existing editor; another review explains why opening is blocked', () => {
    useReview.getState().apply({ ...emptyReview, active: { id: 'r1', agent: 'vori:projects/other/design.md' } }, 2);
    mount();
    expect(screen.getByRole('button', { name: 'Review design' })).toBeDisabled();
    expect(screen.getByText(/Another review is open/)).toBeVisible();
  });

  test('a blocked task wins over a running worker and links by the task label', () => {
    useAgents.getState().apply({ agents: { a: worker('running'), b: worker('blocked', { label: 'stable id', question: 'Which retry limit?' }) }, scratchpad: {} }, 2);
    mount();
    expect(screen.getByText('Needs your answer')).toBeVisible();
    expect(screen.getByText('Which retry limit?')).toBeVisible();
    expect(screen.getByText('1 project worker running.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Answer blocker' }));
    expect(screen.getByRole('status')).toHaveTextContent('/tasks?project=retry&task=stable%20id');
  });

  // task-board-and-backlog T5.4: a queued record lives on the Backlog, not
  // the board, so its link has to say so — everything else stays put.
  test('THE RULE: a queued task assigned to you opens the backlog, not the board', () => {
    const p = project(); p.stage = 'tasks';
    p.stages.tasks = { exists: true, state: 'accepted', fact: 'tasks 0/3', updated_at: 100 };
    useAgents.getState().apply({ agents: { a: worker('queued', { executor: 'me', label: 'my-task' }) }, scratchpad: {} }, 2);
    mount(p);
    fireEvent.click(screen.getByRole('button', { name: 'Open your task' }));
    expect(screen.getByRole('status')).toHaveTextContent('/tasks?tab=backlog&project=retry&task=my-task');
  });

  test('THE RULE: running work still opens the board, never the backlog', () => {
    const p = project(); p.stage = 'tasks';
    p.stages.tasks = { exists: true, state: 'accepted', fact: 'tasks 0/3', updated_at: 100 };
    useAgents.getState().apply({ agents: { a: worker('running', { label: 'run-1' }) }, scratchpad: {} }, 2);
    mount(p);
    fireEvent.click(screen.getByRole('button', { name: 'View running work' }));
    expect(screen.getByRole('status')).toHaveTextContent('/tasks?project=retry&task=run-1');
  });

  test('missing activity is unknown; unrelated and closed records do not become project work', () => {
    expect(projectFocus(project(), null, null).activity).toBe('Worker status unavailable.');
    const result = projectFocus(project(), { a: worker('blocked', { project_slug: 'other' }), b: worker('running', { closed_at: 1 }) }, emptyReview);
    expect(result.state).toBe('Draft available');
    expect(result.activity).toBe('No project worker running.');
  });

  test('a record is claimed by its resolved project_slug, and a foreign or empty one is refused', () => {
    // unified-state Phase 1/4: `project` is dead and unread; resolution is
    // `project_slug`, resolved server-side from `task_line_id` — the
    // component never re-derives it from `task_line_id` itself.
    const p = project();
    const claimed = projectFocus(p, { a: worker('running', { project_slug: 'retry' }) }, emptyReview);
    expect(claimed.activity).toBe('1 project worker running.');

    // the refusal side: a project_slug naming a different project stays
    // out, and so does a record with no project_slug at all.
    const refused = projectFocus(p, {
      a: worker('running', { project_slug: 'elsewhere' }),
      b: worker('running', { project_slug: '' }),
    }, emptyReview);
    expect(refused.activity).toBe('No project worker running.');
  });

  test('a parked review can resume, and this project’s open review names its editor', () => {
    const parked: ReviewSlice = { ...emptyReview, pending: [{ key: 'p1', kind: 'review-pending', label: 'r', display: 'design', deferred_at: 1, target: { type: 'work', project: 'retry', stage: 'design' } }] };
    expect(projectFocus(project(), {}, parked).action?.label).toBe('Resume design');
    const active = projectFocus(project(), {}, { ...emptyReview, active: { id: 'r1', agent: 'vori:projects/retry/design.md' } });
    expect(active.you).toContain('review editor beside this page');
    expect(active.action).toBeNull();
  });

  test('completion does not hide stopped work; archived projects do not offer a new operation', () => {
    const p = project(); p.tasks.done = 3; p.stage = 'tasks'; p.stages.tasks = { exists: true, state: 'accepted', fact: 'tasks 3/3', updated_at: 100 };
    expect(projectFocus(p, {}, emptyReview).state).toBe('All tasks checked');
    expect(projectFocus(p, { a: worker('failed') }, emptyReview).state).toBe('Work stopped');
    p.status = 'archived';
    expect(projectFocus(p, { a: worker('running') }, emptyReview).action).toBeNull();
  });

  test('no research file means a brief action, never a review of a missing file', () => {
    const p = project(); p.stage = 'research'; p.stage_label = 'not started'; p.problem = '';
    Object.values(p.stages).forEach((s) => { s.exists = false; s.state = 'not-started'; });
    expect(projectFocus(p, {}, emptyReview).action).toEqual({ kind: 'note', label: 'Write project brief' });
  });

  test('stage files are optional: no stage is named as required, and nothing reads "Not started"', () => {
    const none = project(); none.stage = 'research';
    Object.values(none.stages).forEach((s) => { s.exists = false; s.state = 'not-started'; });
    const f = projectFocus(none, {}, emptyReview);
    expect(f.state).toBe('No stage files yet');
    expect(f.next).toBe('Add a stage file when it helps, or just start on the tasks.');
    expect(projectStageLabel(none)).toBe('No stage files');
    const skipped = project();   // research and requirements exist, design drafted, tasks missing
    expect(projectFocus(skipped, {}, emptyReview).next).not.toMatch(/Tasks, after|Research first/);
    mount(none);
    expect(document.body.textContent).not.toMatch(/Not started|not started|Research first/);
  });
});

describe('stage files section', () => {
  const files = (n: number) => {
    const p = project();
    const names = ['research', 'requirements', 'design', 'tasks'] as const;
    names.forEach((s, i) => { p.stages[s] = i < n ? { exists: true, state: i < 2 ? 'accepted' : 'drafted', fact: `fact ${s}`, updated_at: 100 } : { exists: false, state: 'not-started', fact: '', updated_at: 0 }; });
    return p;
  };
  beforeEach(() => useWiredStore.getState().setFromHello({ projects: 1, agents: 1, review: 1 }, ['stage_review', 'note_edit', 'set_active', 'stage_create']));

  test('0 files: no rows, only the optional line and the add control', () => {
    mount(files(0));
    const sec = screen.getByRole('region', { name: 'Stage files' });
    expect(within(sec).queryAllByRole('listitem')).toHaveLength(0);
    expect(within(sec).getByText(/are optional/)).toBeVisible();
    expect(within(sec).getByRole('button', { name: 'Add a stage file' })).toBeEnabled();
    // the plus sits beside the words, on one line, not above them
    expect(within(sec).getByRole('button', { name: 'Add a stage file' })).toHaveClass('inline-flex', 'whitespace-nowrap');
  });

  test('2 files: only those two rows, with state tag and fact; the menu offers only the missing ones', () => {
    mount(files(2));
    const sec = screen.getByRole('region', { name: 'Stage files' });
    expect(within(sec).getAllByRole('listitem').filter((li) => li.closest('ul')?.className.includes('border-edge'))).toHaveLength(2);
    expect(within(sec).getByRole('button', { name: 'Read Research — Accepted' })).toBeVisible();
    expect(within(sec).queryByText('Design')).not.toBeInTheDocument();
    fireEvent.click(within(sec).getByRole('button', { name: 'Add a stage file' }));
    const dlg = screen.getByRole('dialog', { name: 'Add a stage file' });
    expect(within(dlg).getAllByRole('button', { name: /^Add / }).map((b) => b.textContent)).toEqual([
      expect.stringContaining('Design'), expect.stringContaining('Tasks')]);
  });

  test('4 files: no add control at all', () => {
    mount(files(4));
    expect(screen.queryByRole('button', { name: 'Add a stage file' })).not.toBeInTheDocument();
  });

  test('choosing a stage calls stage_create with the project and stage; a refusal shows in the menu', () => {
    vi.mocked(connection.act).mockImplementation((_n, _p, cb) => { cb?.(false, 'retry already has a design file', undefined); return ''; });
    mount(files(2));
    fireEvent.click(screen.getByRole('button', { name: 'Add a stage file' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add Design' }));
    expect(connection.act).toHaveBeenCalledWith('stage_create', { project: 'retry', stage: 'design' }, expect.any(Function));
    expect(screen.getByRole('alert')).toHaveTextContent('already has a design file');
  });

  test('a closed project offers no add control', () => {
    mount({ ...files(1), status: 'complete' });
    expect(screen.queryByRole('button', { name: 'Add a stage file' })).not.toBeInTheDocument();
  });
});
