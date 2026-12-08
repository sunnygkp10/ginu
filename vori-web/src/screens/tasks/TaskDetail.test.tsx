import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import { DetailPopup } from './DetailPopup';
import { TaskDetail } from './TaskDetail';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const bp = vi.hoisted(() => ({ desktop: true }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));

const rec = (c: Partial<AgentRecord> = {}): AgentRecord => ({
  label: 't1', title: 'Fix nav overlap', task: 'The nav covers the hero.', summary: '',
  status: 'queued', executor: 'specialist', priority: 'normal', project_slug: '', task_line_id: '',
  due: '', ...c,
}) as AgentRecord;

const open = (r: AgentRecord, onClose = vi.fn(), onOpenLog = vi.fn()) => {
  render(<MemoryRouter><DetailPopup r={r} onClose={onClose} onOpenLog={onOpenLog} /></MemoryRouter>);
  return { onClose, onOpenLog };
};
const acts = (name: string) => vi.mocked(connection.act).mock.calls.filter(([n]) => n === name);

beforeEach(() => {
  vi.clearAllMocks();
  useLive.setState({ toasts: [] });
  useWiredStore.getState().setFromHello({}, [
    'task_edit', 'task_prompt', 'task_run', 'task_run_request', 'task_done', 'task_cancel',
    'task_delete', 'task_seen', 'task_resume', 'review_open', 'task_show']);
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_prompt') cb?.(true, '', { prompt: 'The nav covers the hero on phones.' });
    else cb?.(true, '', {});
    return '';
  });
});

test('queued: the status word, the full brief as the description, Run, and no run section', async () => {
  open(rec());
  expect(screen.getByText('Queued')).toBeInTheDocument();
  expect(await screen.findByText('The nav covers the hero on phones.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Run' })).toBeInTheDocument();
  expect(screen.queryByRole('region', { name: 'Run' })).toBeNull();
  expect(within(screen.getByRole('group', { name: 'Project' })).getByText('None')).toBeInTheDocument();
});

test('a reminder calls its description a note and offers Done, not Run', () => {
  open(rec({ executor: 'me', task: '' }));
  expect(screen.getByRole('region', { name: 'Note' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Run' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '✓ Done' }));
  expect(acts('task_done')[0][1]).toEqual({ label: 't1' });
});

test('an empty brief says "No description."', async () => {
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_prompt') cb?.(true, '', { prompt: '' });
    return '';
  });
  open(rec({ task: '' }));
  expect(await screen.findByText('No description.')).toBeInTheDocument();
});

test('Run on a project task asks Ginu with the line id; it never calls task_run', async () => {
  open(rec({ project_slug: 'website', task_line_id: 'line-9' }));
  fireEvent.click(screen.getByRole('button', { name: 'Run' }));
  expect(acts('task_run_request')).toHaveLength(0);
  fireEvent.click(within(await screen.findByRole('dialog', { name: /^run / })).getByRole('button', { name: 'Run' }));
  expect(acts('task_run_request')[0][1]).toEqual({ project: 'website', task_line_id: 'line-9' });
  expect(acts('task_run')).toHaveLength(0);
  await waitFor(() => expect(useLive.getState().toasts[0]?.text).toMatch(/Sent to Ginu/));
});

test('Run on a loose task confirms before task_run', () => {
  open(rec());
  fireEvent.click(screen.getByRole('button', { name: 'Run' }));
  expect(acts('task_run')).toHaveLength(0);
  fireEvent.click(screen.getByRole('button', { name: 'Run now' }));
  expect(acts('task_run')[0][1]).toEqual({ label: 't1' });
});

test('the description edits in place: Save sends only the prompt, Cancel sends nothing', async () => {
  const user = userEvent.setup();
  open(rec());
  await screen.findByText('The nav covers the hero on phones.');
  await user.click(screen.getByRole('button', { name: 'Edit' }));
  const box = screen.getByRole('textbox', { name: 'description' });
  expect(box).toHaveValue('The nav covers the hero on phones.');
  await user.clear(box);
  await user.type(box, 'New brief');
  await user.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(acts('task_edit')).toHaveLength(0);
  await user.click(screen.getByRole('button', { name: 'Edit' }));
  await user.clear(screen.getByRole('textbox', { name: 'description' }));
  await user.type(screen.getByRole('textbox', { name: 'description' }), 'New brief');
  await user.click(screen.getByRole('button', { name: 'Save' }));
  expect(acts('task_edit')[0][1]).toEqual({ label: 't1', prompt: 'New brief' });
});

test('Esc in the title field cancels the edit and sends nothing', async () => {
  const user = userEvent.setup();
  open(rec());
  await user.click(screen.getByRole('button', { name: 'edit title: Fix nav overlap' }));
  await user.type(screen.getByRole('textbox', { name: 'title' }), 'xx{Escape}');
  expect(screen.queryByRole('textbox', { name: 'title' })).toBeNull();
  expect(acts('task_edit')).toHaveLength(0);
});

test('a refused edit shows why and keeps the field open', async () => {
  const user = userEvent.setup();
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_edit') cb?.(false, 'it is running now', undefined);
    return '';
  });
  open(rec());
  await user.click(screen.getByRole('button', { name: 'edit title: Fix nav overlap' }));
  await user.type(screen.getByRole('textbox', { name: 'title' }), '!{Enter}');
  expect(await screen.findByRole('alert')).toHaveTextContent('it is running now');
});

test('a closed task is read-only and says where the work landed, with the log and review', () => {
  const { onOpenLog } = open(rec({
    status: 'finished', outcome: 'merged_release', delivery_branch: 'task/release04',
    summary: 'Moved the nav.', branch: 'task/nav', commits: 2, worktree_path: '/w', seen_at: 1,
    spawned_at: 100, updated_at: 700,
  }));
  expect(screen.getByText('Merged to release')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /edit title/ })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
  expect(screen.getByText('Moved the nav.')).toBeInTheDocument();
  expect(screen.getByText(/2 commits/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Open review' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Open agent log' }));
  expect(onOpenLog).toHaveBeenCalled();
});

test('opening an unseen finished task acknowledges it once', () => {
  open(rec({ status: 'finished', outcome: 'awaiting_review' }));
  expect(acts('task_seen')).toHaveLength(1);
});

test('a live task offers the panel and an armed Cancel in the ⋯ menu', async () => {
  const user = userEvent.setup();
  const { onClose } = open(rec({ status: 'running', spawned_at: Date.now() / 1000 - 60 }));
  expect(screen.getByRole('button', { name: 'Open agent panel' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Run' })).toBeNull();
  await user.click(screen.getByRole('button', { name: /more actions/ }));
  await user.click(screen.getByRole('menuitem', { name: 'Cancel task' }));
  expect(acts('task_cancel')).toHaveLength(0);
  await user.click(screen.getByRole('menuitem', { name: 'Sure? Cancel task' }));
  expect(acts('task_cancel')[0][1]).toEqual({ label: 't1' });
  await waitFor(() => expect(onClose).toHaveBeenCalled());
});

test('an orphaned task offers Resume from its branch', () => {
  open(rec({ status: 'orphaned', outcome: 'orphaned' }));
  fireEvent.click(screen.getByRole('button', { name: 'Resume from its branch' }));
  expect(acts('task_resume')[0][1]).toEqual({ label: 't1' });
});

test('Delete is in the ⋯ menu, asks first, then calls task_delete and closes', async () => {
  const user = userEvent.setup();
  const { onClose } = open(rec());
  await user.click(screen.getByRole('button', { name: /more actions/ }));
  await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
  expect(acts('task_delete')).toHaveLength(0);
  await user.click(screen.getByRole('button', { name: 'Delete' }));
  expect(acts('task_delete')[0][1]).toEqual({ label: 't1' });
  await waitFor(() => expect(onClose).toHaveBeenCalled());
});

// ---- comments (D4) ----------------------------------------------------

const withComments = (rows: Array<{ id: number; at: number; by: string; text: string }>) => {
  useWiredStore.getState().setFromHello({}, [
    'task_edit', 'task_prompt', 'task_run', 'task_run_request', 'task_comment', 'task_seen', 'task_delete'],
    undefined, undefined, ['task.comments']);
  vi.mocked(connection.query).mockResolvedValue({ label: 't1', comments: rows } as never);
};

test('comments list author, time and text, oldest first, for any state', async () => {
  withComments([
    { id: 1, at: 100, by: 'robin', text: 'Check the phone width first.' },
    { id: 2, at: 200, by: 'ginu', text: 'Noted.' },
  ]);
  open(rec({ status: 'finished', outcome: 'awaiting_review', seen_at: 1, comment_count: 2 }));
  expect(await screen.findByText('Check the phone width first.')).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Comments (2)' })).toBeInTheDocument();
  const items = screen.getAllByRole('listitem').map((li) => li.textContent);
  expect(items[0]).toMatch(/robin/);
  expect(items[1]).toMatch(/Noted/);
  expect(connection.query).toHaveBeenCalledWith('task.comments', { label: 't1' });
});

test('Comment sends task_comment and the new comment appears; the box clears', async () => {
  const user = userEvent.setup();
  withComments([]);
  vi.mocked(connection.act).mockImplementation((name, p, cb) => {
    if (name === 'task_comment') cb?.(true, 'ok', { comment: { id: 9, at: 300, by: 'robin', text: (p as { text: string }).text } });
    return '';
  });
  open(rec());
  const box = screen.getByRole('textbox', { name: 'Add a comment' });
  // the button appears with text, not before
  expect(screen.queryByRole('button', { name: 'Comment' })).toBeNull();
  await user.type(box, 'Use the staging token');
  await user.click(screen.getByRole('button', { name: 'Comment' }));
  expect(acts('task_comment')[0][1]).toEqual({ label: 't1', text: 'Use the staging token' });
  expect(await screen.findByText('Use the staging token', { selector: 'span' })).toBeInTheDocument();
  expect(box).toHaveValue('');
});

test('Ctrl+Enter sends the comment too', async () => {
  const user = userEvent.setup();
  withComments([]);
  open(rec());
  await user.type(screen.getByRole('textbox', { name: 'Add a comment' }), 'via keys{Control>}{Enter}{/Control}');
  expect(acts('task_comment')[0][1]).toEqual({ label: 't1', text: 'via keys' });
});

test('a refused comment shows why and keeps the text', async () => {
  const user = userEvent.setup();
  withComments([]);
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_comment') cb?.(false, 'too long', undefined);
    return '';
  });
  open(rec());
  await user.type(screen.getByRole('textbox', { name: 'Add a comment' }), 'hello');
  await user.click(screen.getByRole('button', { name: 'Comment' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('too long');
  expect(screen.getByRole('textbox', { name: 'Add a comment' })).toHaveValue('hello');
});

test('an older backend without task_comment shows no comments section', () => {
  useWiredStore.getState().setFromHello({}, ['task_edit', 'task_prompt']);
  open(rec());
  expect(screen.queryByRole('region', { name: 'Comments' })).toBeNull();
});

test('a queued task offers its category, and choosing one files task_category', async () => {
  useWiredStore.getState().setFromHello({}, ['task_category', 'task_categories', 'task_prompt', 'task_edit']);
  open(rec({ category: 'Work', category_by: 'auto' }));
  // reads as text first; clicking it opens the picker
  expect(screen.queryByRole('combobox', { name: 'Category' })).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'edit Category' }));
  expect(screen.getByRole('combobox', { name: 'Category' })).toHaveTextContent('Work');
  await userEvent.click(screen.getByRole('option', { name: 'Personal' }));
  expect(acts('task_category')[0][1]).toEqual({ label: 't1', category: 'Personal' });
});

test('the status line sits in the dialog header band and the run actions in the footer band', () => {
  open(rec({ status: 'running', branch: 'task/t1' }));
  const zone = (z: string) => document.querySelector(`[data-dialog-zone="${z}"]`) as HTMLElement;
  expect(zone('header')).toContainElement(screen.getByText('Running'));
  expect(zone('footer')).toContainElement(screen.getByRole('button', { name: 'Open agent panel' }));
  expect(zone('body')).not.toContainElement(screen.getByRole('button', { name: 'Open agent panel' }));
  expect(zone('body')).toContainElement(screen.getByRole('region', { name: 'Run' }));
});

test('the title comes first, then a labelled property list, then the description', async () => {
  open(rec({ project_slug: 'website', due: '2026-12-01', priority: 'high' }));
  const title = screen.getByRole('button', { name: /edit title/ });
  const props = screen.getByRole('region', { name: 'Properties' });
  const desc = screen.getByRole('region', { name: 'Description' });
  const before = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  expect(before(title, props)).toBe(true);
  expect(before(props, desc)).toBe(true);
  for (const label of ['Assigned to', 'Priority', 'Due', 'Category', 'Project']) {
    expect(within(props).getByText(label)).toBeInTheDocument();
  }
  // the id is no longer a property: it is Copy ID in the ⋯ menu
  expect(within(props).queryByText('ID')).toBeNull();
  expect(within(props).queryByText('t1')).toBeNull();
  expect(within(props).getByRole('link', { name: 'website' })).toBeInTheDocument();
  // values read as text; the control appears on request, with its accessible name
  expect(within(props).getByText('High')).toBeInTheDocument();
  expect(within(props).getByText('2026-12-01')).toBeInTheDocument();
  expect(within(props).queryByLabelText('due date')).toBeNull();
  expect(within(props).queryByRole('combobox', { name: 'priority' })).toBeNull();
  await userEvent.click(within(props).getByRole('button', { name: 'edit Priority' }));
  expect(within(props).getByRole('combobox', { name: 'priority' })).toBeInTheDocument();
});

test('an empty value reads None, and the description is hidden when it only repeats the title', async () => {
  vi.mocked(connection.act).mockImplementation((name, _p, cb) => {
    if (name === 'task_prompt') cb?.(true, '', { prompt: 'Fix nav overlap' });
    return '';
  });
  open(rec());
  const props = screen.getByRole('region', { name: 'Properties' });
  expect(within(props.querySelector('[aria-label="Due"]') as HTMLElement).getByText('None')).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Description' })).toBeNull());
  expect(screen.getByRole('button', { name: 'Add a description' })).toBeInTheDocument();
});

test('the ⋯ menu copies the task id', async () => {
  const user = userEvent.setup();
  const write = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText: write }, configurable: true });
  open(rec());
  await user.click(screen.getByRole('button', { name: /more actions/ }));
  await user.click(screen.getByRole('menuitem', { name: 'Copy ID' }));
  expect(write).toHaveBeenCalledWith('t1');
});

test('a closed task shows the same properties as plain text, with no edit affordance on them', () => {
  open(rec({ status: 'done', executor: 'specialist', priority: 'high' }));
  const props = screen.getByRole('region', { name: 'Properties' });
  expect(within(props).getByText('High')).toBeInTheDocument();
  for (const n of ['Assigned to', 'Priority', 'Due']) {
    expect(within(props).queryByRole('button', { name: `edit ${n}` })).toBeNull();
  }
  expect(within(props).queryByRole('combobox', { name: 'priority' })).toBeNull();
});

test('a running task\'s executor, priority and due are read-only; its category can still change', () => {
  useWiredStore.getState().setFromHello({}, ['task_category', 'task_categories', 'task_prompt', 'task_edit']);
  open(rec({ status: 'running', branch: 'task/t1' }));
  const props = screen.getByRole('region', { name: 'Properties' });
  for (const n of ['Assigned to', 'Priority', 'Due']) {
    expect(within(props).queryByRole('button', { name: `edit ${n}` })).toBeNull();
  }
  expect(within(props).getByRole('button', { name: 'edit Category' })).toBeInTheDocument();
});

test('a markdown title is shown clean', () => {
  open(rec({ status: 'done', title: '**T0.3 — Write `x.py`.** Runs it' }));
  expect(screen.getByRole('heading', { level: 2, name: 'T0.3 — Write x.py. Runs it' })).toBeInTheDocument();
});

test('the pane\'s scrolling body leaves room for the voice pill', () => {
  render(<MemoryRouter><TaskDetail r={rec()} onClose={vi.fn()} onOpenLog={vi.fn()} onRun={vi.fn()} /></MemoryRouter>);
  expect(screen.getByTestId('task-detail-body').getAttribute('style')).toContain('var(--voice-pill-clear');
});

test('a closed task says until when it can be reopened, in the run section', () => {
  open(rec({ status: 'finished', outcome: 'awaiting_review', seen_at: 1, worktree_path: '/w', resumable_until: Date.now() / 1000 + 3600 }));
  expect(screen.getByText(/^until \d{1,2}:\d{2}/)).toBeInTheDocument();
  expect(screen.getByText('reopen')).toBeInTheDocument();
});

// ---- the one body: details, description, rule, comments ----------------------

test('the details are label + value rows, each with an icon, under a Details heading; Comments follow a short centred rule', async () => {
  withComments([{ id: 1, at: 100, by: 'robin', text: 'First.' }]);
  open(rec({ queued_at: 100, comment_count: 1 }));
  const body = await screen.findByTestId('task-details');
  expect(within(body).getByRole('heading', { name: 'Details' })).toBeInTheDocument();
  for (const label of ['Assigned to', 'Priority', 'Due', 'Category', 'Project', 'Added']) {
    const row = within(body).getByRole('group', { name: label });
    expect(row.querySelector('svg'), `${label} has an icon`).not.toBeNull();
  }
  expect(within(body).getByRole('heading', { name: /^Comments/ })).toBeInTheDocument();
  const rule = body.querySelector('[data-divider="rail"]') as HTMLElement;
  expect(rule).not.toBeNull();                        // short and centred, never the row rule
  const comments = within(body).getByRole('region', { name: 'Comments' });
  expect(rule.compareDocumentPosition(comments) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test('every surface that shows a task uses this one body: no other file draws the Details rows or the Description label', () => {
  const root = join(__dirname, '..', '..');
  const files: string[] = [];
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const full = join(dir, name);
      if (statSync(full).isDirectory()) walk(full);
      else if (/\.tsx$/.test(name) && !/\.test\./.test(name)) files.push(full);
    }
  };
  walk(root);
  const draws = files.filter((f) => /label="Assigned to"/.test(readFileSync(f, 'utf8')));
  expect(draws.map((f) => f.slice(root.length + 1))).toEqual(['screens/tasks/TaskDetail.tsx']);
  // and the surfaces open it: Backlog's reader, History/Board/Home/bell's dialog
  const uses = (rel: string, name: RegExp) => expect(readFileSync(join(root, rel), 'utf8')).toMatch(name);
  uses('screens/backlog/BacklogScreen.tsx', /<TaskDetail /);
  uses('screens/tasks/DetailPopup.tsx', /<TaskDetail /);
  uses('screens/tasks/TasksScreen.tsx', /<DetailPopup /);
  uses('screens/home/HomeScreen.tsx', /<DetailPopup /);
  uses('app/overlays.tsx', /<DetailPopup /);
});
