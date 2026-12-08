import { beforeEach, describe, expect, test, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import type { StageName, WorkProject } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useReview } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { StageFilePage, splitAssumptions } from './StageFilePage';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
vi.mock('../../scratchpad/MarkdownView', () => ({ default: ({ text }: { text: string }) => <div data-testid="md">{text}</div> }));

const stages = (over: Partial<Record<StageName, string>> = {}): WorkProject['stages'] => Object.fromEntries(
  (['research', 'requirements', 'design', 'tasks'] as StageName[]).map((s) => [s, over[s]
    ? { exists: true, state: over[s], fact: '', updated_at: 100 } : { exists: false, state: 'not-started', fact: '', updated_at: 0 }]),
) as WorkProject['stages'];
const project = (over: Partial<WorkProject> = {}): WorkProject => ({
  slug: 'retry', name: 'Retry delivery', product: '', status: 'active', problem: '', stage: 'research', stage_label: '',
  stages: stages({ research: 'drafted' }), tasks: { open: 3, done: 0, board_open: 0, rows: [] },
  learned: { total: 0, decisions: 0, conventions: 0 }, updated_at: 100, ...over,
});
const FILE = { content: '## Findings\n\n- one', content_hash: 'h1', updated_at: 100 };

function Where() { const l = useLocation(); return <output data-testid="at">{l.pathname}{l.search}</output>; }
function mount(p: WorkProject, stage: StageName = 'research', at = '/work/projects/retry/files/research') {
  return render(<MemoryRouter initialEntries={[at]}><StageFilePage p={p} stage={stage} /><Where /><a href="/work/products">elsewhere</a></MemoryRouter>);
}
type Reply = (name: string, params: Record<string, unknown>) => [boolean, string, unknown?];
function actReplies(fn: Reply) {
  vi.mocked(connection.act).mockImplementation(((name: string, params: Record<string, unknown>, cb?: (ok: boolean, why: string, data: unknown) => void) => {
    const [ok, why, data] = fn(name, params); cb?.(ok, why, data); return '';
  }) as never);
}
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(connection.query).mockResolvedValue(FILE as never);
  useReview.getState().apply({ active: {}, lease_paths: [], pending: [] }, 1);
  useWiredStore.getState().setFromHello({ projects: 1, review: 1 }, ['section_write', 'stage_accept', 'stage_delete', 'stage_create']);
  actReplies(() => [true, '']);
});

describe('read view', () => {
  test('renders the file, state tag, updated, breadcrumb and Back to project', async () => {
    mount(project());
    await screen.findByText(/## Findings/);
    expect(connection.query).toHaveBeenCalledWith('work.read', { scope: 'projects/retry', file: 'research.md' });
    expect(screen.getByRole('link', { name: 'Retry delivery' })).toHaveAttribute('href', '/work/projects/retry');
    expect(screen.getByText('In progress')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Back to project' }));
    expect(screen.getByTestId('at')).toHaveTextContent(/^\/work\/projects\/retry$/);
  });

  test('design pulls Assumptions to the top', async () => {
    vi.mocked(connection.query).mockResolvedValue({ ...FILE, content: '## Design\n\nthe plan\n\n## Assumptions\n\n- a1\n\n## Risks\n\nr' } as never);
    mount(project({ stages: stages({ design: 'drafted' }) }), 'design');
    const panel = await screen.findByRole('region', { name: 'Assumptions' });
    expect(panel).toHaveTextContent('- a1');
    const mds = screen.getAllByTestId('md');
    expect(mds[0]).toBe(within(panel).getByTestId('md'));
    expect(mds[1].textContent).not.toMatch(/Assumptions/);
    expect(splitAssumptions('no section').assumptions).toBe('');
  });

  test('tasks shows the managed-on-the-project-page note', async () => {
    mount(project({ stages: stages({ tasks: 'drafted' }) }), 'tasks');
    await screen.findByText(/## Findings/);
    expect(screen.getByText(/Tasks are managed on the/)).toBeVisible();
  });

  test('a missing file says so', () => {
    mount(project(), 'design');
    expect(screen.getByText(/has no design file/)).toBeVisible();
  });
});

describe('edit and save', () => {
  test('Save sends section_write with the content hash read, then returns to the read view', async () => {
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const box = screen.getByRole('textbox', { name: 'Research text' });
    expect(box).toHaveValue(FILE.content);
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.change(box, { target: { value: 'changed' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(connection.act).toHaveBeenCalledWith('section_write',
      { scope: 'projects/retry', file: 'research.md', content: 'changed', expected_hash: 'h1' }, expect.any(Function));
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Research text' })).not.toBeInTheDocument());
  });

  test('a stale hash is a conflict: inline message, Save off, Reload re-reads', async () => {
    actReplies(() => [false, 'conflict: research.md changed']);
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Research text' }), { target: { value: 'mine' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(screen.getByText(/changed since you opened it/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    vi.mocked(connection.query).mockResolvedValue({ ...FILE, content: 'theirs', content_hash: 'h2' } as never);
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    await screen.findByText('theirs');
    expect(screen.queryByRole('textbox', { name: 'Research text' })).not.toBeInTheDocument();
  });

  test('Discard asks only when text changed', async () => {
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Research text' }), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(screen.getByRole('dialog', { name: 'Discard your changes?' })).toBeVisible();
  });

  test('unsaved edits block leaving through a link until confirmed', async () => {
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Research text' }), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('link', { name: 'elsewhere' }));
    expect(screen.getByRole('dialog', { name: 'Leave without saving?' })).toBeVisible();
    expect(screen.getByTestId('at')).toHaveTextContent('/work/projects/retry/files/research');
    fireEvent.click(screen.getByRole('button', { name: 'Leave' }));
    expect(screen.getByTestId('at')).toHaveTextContent(/^\/work\/products$/);
  });

  test('?edit=1 (from Add a stage file) opens straight in the editor', async () => {
    mount(project(), 'research', '/work/projects/retry/files/research?edit=1');
    await screen.findByRole('textbox', { name: 'Research text' });
    expect(screen.getByTestId('at')).not.toHaveTextContent('edit=1');
  });
});

describe('accept, reopen, delete', () => {
  test('Accept on tasks names the board consequence and sends stage_accept', async () => {
    mount(project({ stages: stages({ tasks: 'drafted' }) }), 'tasks');
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    expect(screen.getByText('Accepting tasks puts 3 open tasks on the board.')).toBeVisible();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Accept' }));
    expect(connection.act).toHaveBeenCalledWith('stage_accept', { project: 'retry', stage: 'tasks', accepted: true }, expect.any(Function));
  });

  test('a refusal from the server shows in the dialog and the dialog stays', async () => {
    actReplies(() => [false, 'project is complete']);
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Accept' }));
    expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('project is complete');
  });

  test('an accepted stage shows the tag and Reopen; no Accept', async () => {
    mount(project({ stages: stages({ research: 'accepted' }) }));
    await screen.findByText(/## Findings/);
    expect(screen.getByText('Accepted')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Accept' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Reopen' }));
    expect(connection.act).toHaveBeenCalledWith('stage_accept', { project: 'retry', stage: 'research', accepted: false }, expect.any(Function));
  });

  test('accepted with a missing next stage offers it quietly', async () => {
    mount(project({ stages: stages({ research: 'accepted' }) }));
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Add Requirements' }));
    expect(connection.act).toHaveBeenCalledWith('stage_create', { project: 'retry', stage: 'requirements' }, expect.any(Function));
    // this harness keeps the page mounted, so it also consumes ?edit=1; the real route remounts per stage
    expect(screen.getByTestId('at')).toHaveTextContent('/work/projects/retry/files/requirements');
  });

  test('Delete file confirms, sends stage_delete and returns to the project', async () => {
    mount(project());
    await screen.findByText(/## Findings/);
    fireEvent.click(screen.getByRole('button', { name: 'Research actions' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete file…' }));
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Delete research?' })).getByRole('button', { name: 'Delete' }));
    expect(connection.act).toHaveBeenCalledWith('stage_delete', { project: 'retry', stage: 'research' }, expect.any(Function));
    expect(screen.getByTestId('at')).toHaveTextContent(/^\/work\/projects\/retry$/);
  });
});

describe('review lease', () => {
  test('a lease on this file shows the banner and turns Edit and Accept off', async () => {
    useReview.getState().apply({ active: { agent: 'vori:projects/retry/research.md' }, lease_paths: [], pending: [] } as never, 2);
    mount(project());
    await screen.findByText(/## Findings/);
    expect(screen.getByText(/In review in the scratchpad/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Edit' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
  });
});
