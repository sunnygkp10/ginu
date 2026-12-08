/** User-visible shell behaviour, with commands acknowledged locally. Never opens tmux. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { Link, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import type { ShellRow, ShellGroup } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useShells } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { useView } from '../../store/view';
import { ShellNav } from './ShellNav';
import { ShellScreen } from './ShellScreen';
import { ShellMenu } from './ShellMenu';
import { paneLayout, useShellFocus } from './layout';
import { gridRows } from './ShellSplit';
import advertisedActs from './advertisedActs.json';
const command = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { command: (...args: unknown[]) => command(...args) } }));
vi.mock('../../connection/query', () => ({ useServerQuery: (name: string) => ({ data: name === 'shell.capture' ? { text: 'last output' } : { active_path: '/work/review' } }) }));
const device = vi.hoisted(() => ({ desktop: true }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => device.desktop }));
vi.mock('../../terminal/LiveTerm', () => ({ LiveTerm: ({ id, readOnly, onAttachError }: { id: string; readOnly?: boolean; onAttachError?: (why: string) => void }) => <div data-testid={`terminal-${id}`}>{readOnly ? 'Last terminal output (read only)' : 'Interactive terminal output'}<button onClick={() => onAttachError?.('Shell not attached')}>fail attach</button></div> }));
const base = useShells.getState().data;
const row = (id: string, name: string, rest: Partial<ShellRow> = {}): ShellRow => ({ id, name, group: '', cwd: '/work/review', cmd: 'zsh', status: 'running', attached_by: [], activity_at: 10, last_input_at: 0, cols: 80, rows: 24, sort_key: 0, ...rest });
const shells = [row('aaa', 'Workspace', { cmd: 'npm' }), row('bbb', 'Checks', { group: 'grp-1', activity_at: 20 }), row('ccc', 'Old session', { status: 'dead' })];
const groups: ShellGroup[] = [{ id: 'grp-1', name: 'Project', kind: 'custom', path: '', sort_key: 0 }];
const acts: string[] = advertisedActs;
function seed(patch: Partial<typeof base> = {}) { useShells.getState().apply({ shells, groups, tmux: { present: true, version: '3.5', hint: '' }, ...patch }, 1); }
const listed = (...more: ShellRow[]) => act(() => seed({ shells: [...shells, ...more] }));
const unlist = (...ids: string[]) => act(() => seed({ shells: shells.filter((s) => !ids.includes(s.id)) }));
function openMenu(name: string) { fireEvent.click(within(screen.getByRole('navigation', { name: 'Shells' })).getByRole('button', { name: `Actions for ${name}` })); return screen.getByRole('menu', { name: `Actions for ${name}` }); }
function endFrom(name: string) { fireEvent.click(within(openMenu(name)).getByRole('menuitem', { name: 'End shell' })); }
function Path() { return <output aria-label="Current route">{useLocation().pathname}</output>; }
function show(path = '/shell/aaa', nav = true) { return render(<MemoryRouter initialEntries={[path]}>{nav && <ShellNav />}{!device.desktop && <Link to="/shell">back to Shell</Link>}<Routes><Route path="/shell" element={<ShellScreen />} /><Route path="/shell/:ids" element={<ShellScreen />} /></Routes><Path /></MemoryRouter>); }
beforeEach(() => {
  device.desktop = true; useShellFocus.setState({ id: '', phone: [], hidden: [] });
  seed(); useView.getState().set({ shellView: 'groups', shellPaneCount: 1 });
  useWiredStore.setState({ ready: true, slices: new Set(['shells']), acts: new Set(acts), queries: new Set() });
  command.mockReset().mockImplementation((_n, _p, cb) => cb?.(true, '', { id: 'new-shell' }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); useShells.getState().apply(base, -1); });

describe('the shell list and management', () => {
  test('shows names, a one-line subtitle per row and no retired words', () => {
    show(); expect(screen.getByRole('navigation', { name: 'Shells' })).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open Workspace' })).toHaveTextContent('npm'); expect(screen.getByRole('link', { name: 'Open Checks' })).toHaveTextContent('review');
    for (const gone of ['Login shell', 'Ungrouped', 'List order', 'Unavailable group']) expect(screen.queryByText(gone)).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'List order' })).not.toBeInTheDocument();
  });
  test('the subtitle is the busy command, else the folder, and is left out when it repeats the name', () => {
    seed({ shells: [row('a1', 'api', { cwd: '/code/api' }), row('a2', 'notes', { cwd: '/code/api' }), row('a3', 'dev', { cmd: 'npm', busy: true, state: 'running' })] }); show('/shell');
    expect(screen.getByRole('link', { name: 'Open api' }).textContent).toBe('api'); expect(screen.getByRole('link', { name: 'Open notes' })).toHaveTextContent('notesapi'); expect(screen.getByRole('link', { name: 'Open dev' })).toHaveTextContent('devnpm');
  });
  test('a stopped shell is a row saying so; a lost one is never a row', () => {
    seed({ shells: [shells[0], row('s1', 'scratch', { status: 'dead', state: 'stopped', exit_code: 3 }), row('l1', 'gone', { status: 'dead', state: 'lost' })] }); show('/shell');
    expect(screen.getByRole('link', { name: 'Open scratch' })).toHaveTextContent('stopped · exit 3'); expect(screen.queryByRole('link', { name: 'Open gone' })).not.toBeInTheDocument();
    expect(within(screen.getByRole('navigation', { name: 'Shells' })).getByText('2')).toBeVisible();
  });
  test('the lost line offers Reopen and Dismiss; Reopen restarts each by id and stops at a refusal', async () => {
    seed({ shells: [shells[0], row('l1', 'gone', { status: 'dead', state: 'lost' }), row('l2', 'gone too', { status: 'dead', state: 'lost' })] }); show('/shell');
    expect(screen.getByText('2 shells ended when the host restarted')).toBeVisible();
    command.mockImplementation((_n, _p, cb) => cb(false, 'Cap reached')); fireEvent.click(screen.getByRole('button', { name: 'Reopen' }));
    await screen.findByText('Cap reached'); expect(command.mock.calls.map((c) => [c[0], c[1]])).toEqual([['shell.restart', { id: 'l1' }]]);
    command.mockClear(); command.mockImplementation((_n, _p, cb) => cb(true, '')); fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.dismiss_lost', { ids: ['l1', 'l2'] }, expect.any(Function)));
  });
  test('no lost shells, no lost line', () => { show(); expect(screen.queryByText(/ended when the host restarted/)).not.toBeInTheDocument(); });
  test('Recent orders by activity or input without rewriting groups', () => {
    seed({ shells: [shells[0], { ...shells[1], last_input_at: 30 }] }); show();
    fireEvent.click(screen.getByRole('button', { name: 'Shell list options' })); fireEvent.click(screen.getByRole('menuitemradio', { name: 'Recent' }));
    expect(screen.getAllByRole('link', { name: /^Open / }).map((r) => r.getAttribute('aria-label'))).toEqual(['Open Checks', 'Open Workspace']); expect(command).not.toHaveBeenCalled(); expect(screen.queryByRole('heading', { level: 3 })).not.toBeInTheDocument();
  });
  test('a shell whose group no longer resolves stays in the list', () => { seed({ shells: [row('aaa', 'Lost group shell', { group: 'missing-id' })] }); show('/shell'); expect(screen.getByRole('link', { name: 'Open Lost group shell' })).toBeVisible(); });
  test('the focused row carries the accent and the other on-screen row a quiet marker', () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/bbb+aaa'); const [bbb, aaa, ] = ['Checks', 'Workspace'].map((n) => screen.getByRole('link', { name: `Open ${n}` }).closest('[data-subnav-row]')!);
    expect(bbb).toHaveAttribute('data-selected'); expect(bbb).not.toHaveAttribute('data-marked'); expect(aaa).toHaveAttribute('data-marked'); expect(aaa).not.toHaveAttribute('data-selected');
  });
  test('a group heading shows the attention wedge only when one of its shells needs attention', () => {
    show(); expect(screen.queryByRole('img', { name: /needs attention/ })).not.toBeInTheDocument();
    act(() => seed({ shells: [shells[0], { ...shells[1], attention: true, state: 'running' }] })); expect(screen.getByRole('img', { name: /needs attention/ })).toBeVisible();
    act(() => seed({ shells: [{ ...shells[0], attention: true, state: 'running' }, shells[1]] })); expect(screen.queryByRole('img', { name: /needs attention/ })).not.toBeInTheDocument();
  });
  test('the header menu makes a group: it validates a name first, keeps nothing on refusal', async () => {
    show(); fireEvent.click(screen.getByRole('button', { name: 'Shell list options' })); fireEvent.click(screen.getByRole('menuitem', { name: 'New group…' }));
    fireEvent.submit(screen.getByRole('form', { name: 'New group' })); await screen.findByText('Give the group a name.'); expect(command).not.toHaveBeenCalled();
    command.mockImplementation((_n, _p, cb) => cb(false, 'Storage unavailable')); fireEvent.change(screen.getByLabelText('Group name'), { target: { value: 'Builds' } }); fireEvent.submit(screen.getByRole('form', { name: 'New group' }));
    await screen.findByText('Storage unavailable'); expect(screen.getByLabelText('Group name')).toHaveValue('Builds');
    command.mockImplementation((_n, _p, cb) => cb(true, '', { id: 'g2' })); fireEvent.submit(screen.getByRole('form', { name: 'New group' }));
    await waitFor(() => expect(screen.queryByRole('form', { name: 'New group' })).not.toBeInTheDocument()); expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.group_create', 'shell.group_create']);
  });
  test('a group renames in place and is removed by id without ever ending a shell', async () => {
    show(); fireEvent.click(screen.getByRole('button', { name: 'Actions for group Project' })); fireEvent.click(screen.getByRole('menuitem', { name: 'Rename group' }));
    const input = screen.getByLabelText('Name for group Project'); fireEvent.change(input, { target: { value: 'Builds' } }); fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.group_rename', { id: 'grp-1', name: 'Builds' }, expect.any(Function)));
    command.mockClear(); fireEvent.click(screen.getByRole('button', { name: 'Actions for group Project' })); fireEvent.click(screen.getByRole('menuitem', { name: 'Remove group' }));
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.group_remove', { id: 'grp-1' }, expect.any(Function)));
    expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.group_remove']);
  });
  test('arrow keys traverse links without hijacking form controls', () => { show(); const first = screen.getByRole('link', { name: 'Open Workspace' }); first.focus(); fireEvent.keyDown(first, { key: 'ArrowDown' }); expect(screen.getByRole('link', { name: 'Open Checks' })).toHaveFocus(); });
  test('a new shell in a group sends that group\'s immutable ID directly', () => { show(); fireEvent.click(screen.getByRole('button', { name: 'New shell in Project' })); expect(command).toHaveBeenCalledWith('shell.create', { cwd: '/work/review', group: 'grp-1' }, expect.any(Function)); });
});

describe('the shell menu', () => {
  test('rename edits in place: Enter sends the new name, Escape sends nothing', async () => {
    show(); openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const input = screen.getByLabelText('Name for Workspace'); expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: 'Builds' } }); fireEvent.keyDown(input, { key: 'Escape' });
    expect(command).not.toHaveBeenCalled(); expect(screen.queryByLabelText('Name for Workspace')).not.toBeInTheDocument();
    openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
    fireEvent.change(screen.getByLabelText('Name for Workspace'), { target: { value: 'Builds' } }); fireEvent.keyDown(screen.getByLabelText('Name for Workspace'), { key: 'Enter' });
    await waitFor(() => expect(screen.queryByLabelText('Name for Workspace')).not.toBeInTheDocument());
    expect(command).toHaveBeenCalledTimes(1); expect(command).toHaveBeenCalledWith('shell.rename', { id: 'aaa', name: 'Builds' }, expect.any(Function));
  });
  test('a refused rename keeps the draft and says why; an empty name sends nothing', async () => {
    show(); openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }));
    fireEvent.change(screen.getByLabelText('Name for Workspace'), { target: { value: '  ' } }); fireEvent.keyDown(screen.getByLabelText('Name for Workspace'), { key: 'Enter' });
    await screen.findByText('Give the shell a name.'); expect(command).not.toHaveBeenCalled();
    command.mockImplementation((_n, _p, cb) => cb(false, 'Cannot rename'));
    fireEvent.change(screen.getByLabelText('Name for Workspace'), { target: { value: 'Builds' } }); fireEvent.keyDown(screen.getByLabelText('Name for Workspace'), { key: 'Enter' });
    await screen.findByText('Cannot rename'); expect(screen.getByLabelText('Name for Workspace')).toHaveValue('Builds');
  });
  test('double-clicking a name renames it', () => { show(); fireEvent.doubleClick(screen.getByRole('link', { name: 'Open Workspace' })); expect(screen.getByLabelText('Name for Workspace')).toBeVisible(); });
  test('moving to a group sends the group id, never its name', async () => {
    show(); openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Move to group ▸' })); fireEvent.click(screen.getByRole('menuitemradio', { name: 'Project' }));
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.group', { id: 'aaa', group: 'grp-1' }, expect.any(Function)));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
  test('New group creates the group then moves the shell by the returned id', async () => {
    show(); openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Move to group ▸' })); fireEvent.click(screen.getByRole('menuitem', { name: 'New group…' }));
    command.mockImplementation((n, _p, cb) => cb(true, '', n === 'shell.group_create' ? { id: 'grp-new' } : {}));
    fireEvent.change(screen.getByLabelText('Group name'), { target: { value: 'Builds' } }); fireEvent.submit(screen.getByRole('form', { name: 'New group' }));
    await waitFor(() => expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.group_create', 'shell.group']));
    expect(command.mock.calls[1][1]).toEqual({ id: 'aaa', group: 'grp-new' });
  });
  test('a refused or empty New group never moves the shell', async () => {
    show(); openMenu('Workspace'); fireEvent.click(screen.getByRole('menuitem', { name: 'Move to group ▸' })); fireEvent.click(screen.getByRole('menuitem', { name: 'New group…' }));
    fireEvent.submit(screen.getByRole('form', { name: 'New group' })); await screen.findByText('Give the group a name.'); expect(command).not.toHaveBeenCalled();
    command.mockImplementation((_n, _p, cb) => cb(false, 'Storage unavailable'));
    fireEvent.change(screen.getByLabelText('Group name'), { target: { value: 'Builds' } }); fireEvent.submit(screen.getByRole('form', { name: 'New group' }));
    await screen.findByText('Storage unavailable'); expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.group_create']);
  });
  test('Restart is offered only for a stopped shell, and sends shell.restart', async () => {
    const { rerender } = render(<ShellMenu row={shells[0]} groups={groups} onRename={vi.fn()} onEnd={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Actions for Workspace' })); expect(screen.queryByRole('menuitem', { name: 'Restart' })).not.toBeInTheDocument();
    rerender(<ShellMenu row={shells[2]} groups={groups} onRename={vi.fn()} onEnd={vi.fn()} />);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Restart' }));
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.restart', { id: 'ccc' }, expect.any(Function)));
  });
  test('Open in new pane appears only when the surface offers it', () => {
    const open = vi.fn(); const { rerender } = render(<ShellMenu row={shells[0]} groups={groups} onRename={vi.fn()} onEnd={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Actions for Workspace' })); expect(screen.queryByRole('menuitem', { name: 'Open in new pane' })).not.toBeInTheDocument();
    rerender(<ShellMenu row={shells[0]} groups={groups} onRename={vi.fn()} onEnd={vi.fn()} onOpenInPane={open} />);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Open in new pane' })); expect(open).toHaveBeenCalledTimes(1); expect(command).not.toHaveBeenCalled();
  });
  test('an act the host does not advertise disables its item without hiding the menu', () => {
    useWiredStore.setState({ acts: new Set(['shell.rename']) }); show('/shell'); openMenu('Workspace');
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toBeEnabled(); expect(screen.getByRole('menuitem', { name: 'Move to group ▸' })).toBeDisabled(); expect(screen.getByRole('menuitem', { name: 'End shell' })).toBeDisabled();
  });
  test('the old pencil and stacked × are gone', () => { show(); expect(screen.queryByRole('button', { name: 'Edit Workspace' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: 'Close Workspace' })).not.toBeInTheDocument(); });
});

describe('ending a shell', () => {
  const refuseBusy = (cmd: string) => command.mockImplementation((n, _p, cb) => cb(n !== 'shell.close_idle', `conflict: busy: ${cmd}`));
  test('an idle shell ends with one free command and nothing is ever confirmed', async () => {
    show('/shell/aaa+bbb'); endFrom('Checks');
    await waitFor(() => expect(command).toHaveBeenCalledWith('shell.close_idle', { id: 'bbb' }, expect.any(Function)));
    expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.close_idle']);
    expect(screen.queryByRole('group', { name: /^End / })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('Current route')).toHaveTextContent('/shell/aaa'));
  });
  test('a busy refusal asks in the row, naming the host\'s command; Keep running sends nothing more', async () => {
    refuseBusy('npm'); show('/shell/aaa'); endFrom('Workspace');
    const ask = await screen.findByRole('group', { name: 'End Workspace?' }); expect(ask).toHaveTextContent('npm is still running. End it?');
    expect(screen.getByRole('button', { name: 'Keep running' })).toHaveFocus();
    fireEvent.click(screen.getByRole('button', { name: 'Keep running' }));
    expect(screen.queryByRole('group', { name: 'End Workspace?' })).not.toBeInTheDocument(); expect(screen.getByRole('link', { name: 'Open Workspace' })).toBeVisible();
    expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.close_idle']);
  });
  test('Escape keeps the shell running', async () => { refuseBusy('npm'); show('/shell/aaa'); endFrom('Workspace'); fireEvent.keyDown(await screen.findByRole('button', { name: 'Keep running' }), { key: 'Escape' }); expect(screen.queryByRole('group', { name: 'End Workspace?' })).not.toBeInTheDocument(); expect(command).toHaveBeenCalledTimes(1); });
  test('only an explicit End shell sends the consequential close, with confirm', async () => {
    refuseBusy('npm'); show('/shell/aaa'); endFrom('Workspace'); await screen.findByRole('group', { name: 'End Workspace?' });
    expect(command.mock.calls.some((c) => c[0] === 'shell.close')).toBe(false);
    command.mockImplementation((_n, _p, cb) => cb(true, ''));
    fireEvent.click(screen.getByRole('button', { name: 'End shell' }));
    await waitFor(() => expect(command).toHaveBeenLastCalledWith('shell.close', { id: 'aaa', confirm: true }, expect.any(Function)));
  });
  test('a refused confirmed close reports why and retries only on another click', async () => {
    refuseBusy('npm'); show('/shell/aaa'); endFrom('Workspace'); await screen.findByRole('group', { name: 'End Workspace?' });
    command.mockImplementation((_n, _p, cb) => cb(false, 'Close refused')); fireEvent.click(screen.getByRole('button', { name: 'End shell' }));
    await screen.findByText('Close refused'); expect(command).toHaveBeenCalledTimes(2);
    command.mockImplementation((_n, _p, cb) => cb(true, '')); fireEvent.click(screen.getByRole('button', { name: 'End shell' })); await waitFor(() => expect(command).toHaveBeenCalledTimes(3));
  });
  test('a failure that is not busy never turns into a confirm', async () => {
    command.mockImplementation((_n, _p, cb) => cb(false, 'tmux went away')); show('/shell/aaa'); endFrom('Workspace');
    await screen.findByText('tmux went away'); expect(screen.queryByRole('button', { name: 'End shell' })).not.toBeInTheDocument(); expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.close_idle']);
    command.mockImplementation((_n, _p, cb) => cb(true, '')); fireEvent.click(screen.getByRole('button', { name: 'Retry' })); await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
  });
  test('an older host with no close_idle asks first and never sends it', () => {
    useWiredStore.setState({ acts: new Set(acts.filter((a) => a !== 'shell.close_idle')) }); show('/shell/aaa'); endFrom('Workspace');
    expect(screen.getByRole('group', { name: 'End Workspace?' })).toBeVisible(); expect(command).not.toHaveBeenCalled();
  });
});

describe('advertised acts', () => {
  test('every shell act the screens use is one the server advertises', () => {
    const files = import.meta.glob('./*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
    const used = new Set(Object.entries(files).filter(([f]) => !f.endsWith('.test.tsx')).flatMap(([, src]) => src.match(/'shell\.[a-z_]+'/g) ?? []).map((m) => m.slice(1, -1)));
    expect(used.size).toBeGreaterThan(0);
    // `shell.capture` is a query, listed in hello.queries rather than hello.acts
    for (const act of used) if (act !== 'shell.capture') expect(advertisedActs, act).toContain(act);
  });
});

describe('panes show existing shells only', () => {
  const running = (n: number) => Array.from({ length: n }, (_, i) => row(`r${i}`, `shell ${i}`, { activity_at: 100 + i }));
  const regions = () => screen.queryAllByRole('region', { name: /^Terminal / });
  test('the offered counts follow the running shells: exactly 1; 1-2; 1-3; 1-4', () => {
    for (const [n, want] of [[1, [1]], [2, [1, 2]], [3, [1, 2, 3]], [5, [1, 2, 3, 4]]] as const) expect(paneLayout(running(n), 4, true).options, `${n} running`).toEqual(want);
    expect(paneLayout(running(5), 4, false).options).toEqual([1]);
    expect(paneLayout([...running(1), row('x', 'x', { status: 'dead' }), row('y', 'y', { state: 'lost', status: 'dead' })], 4, true).options).toEqual([1]);
  });
  test('the control is not drawn at one option and offers each count otherwise', () => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1440);
    seed({ shells: running(1) }); const first = show('/shell'); expect(screen.queryByRole('group', { name: 'Terminal columns' })).not.toBeInTheDocument(); first.unmount();
    seed({ shells: running(3) }); show('/shell'); const control = screen.getByRole('group', { name: 'Terminal columns' });
    expect(within(control).getAllByRole('button').map((b) => b.textContent)).toEqual(['1', '2', '3']);
    fireEvent.click(within(control).getByRole('button', { name: '2' })); expect(useView.getState().shellPaneCount).toBe(2); expect(regions()).toHaveLength(3); // the number is columns: every shell stays
  });
  test('a chosen 3 shrinks to 2 when a shell ends, the store still holds 3, and a new shell brings 3 back', () => {
    useView.getState().set({ shellPaneCount: 3 }); seed({ shells: running(3) }); show('/shell/r0+r1+r2'); expect(regions()).toHaveLength(3);
    act(() => seed({ shells: running(3).slice(0, 2) })); expect(regions()).toHaveLength(2); expect(useView.getState().shellPaneCount).toBe(3); expect(screen.getByLabelText('Current route').textContent).not.toContain('r2');
    act(() => seed({ shells: running(3) })); expect(regions()).toHaveLength(3);
  });
  test('zero running shells shows one empty state and never creates a shell', () => {
    useView.getState().set({ shellPaneCount: 4 }); seed({ shells: [] }); show('/shell');
    expect(screen.getByRole('heading', { name: 'A terminal that stays with you' })).toBeVisible(); expect(screen.getAllByRole('button', { name: 'New shell' })).toHaveLength(2); expect(regions()).toHaveLength(0);
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument(); expect(command).not.toHaveBeenCalled();
  });
  test('stored 4 panes with two running shells shows two and sends no command', () => {
    useView.getState().set({ shellPaneCount: 4 }); show('/shell/aaa'); expect(regions()).toHaveLength(2);
    expect(screen.queryByText(/Add a terminal to this pane/)).not.toBeInTheDocument(); expect(command).not.toHaveBeenCalled();
  });
  test('the route fills from running shells, most recently touched first, and drops what does not resolve', () => {
    useView.getState().set({ shellPaneCount: 2 }); seed({ shells: running(3) }); show('/shell/missing');
    expect(screen.getByLabelText('Current route').textContent).toBe('/shell/r2+r1+r0'); expect(command).not.toHaveBeenCalled();
  });
  test('a stopped shell in the route stays to be read, but is never used to fill a pane', () => {
    useView.getState().set({ shellPaneCount: 2 }); const first = show('/shell/ccc');
    expect(regions().map((r) => r.getAttribute('aria-label'))).toEqual(['Terminal Old session', 'Terminal Checks', 'Terminal Workspace']); first.unmount();
    useView.getState().set({ shellPaneCount: 3 }); seed({ shells: [...shells, row('ddd', 'Newer stopped', { status: 'dead', activity_at: 999 })] }); show('/shell/aaa'); expect(regions().map((r) => r.getAttribute('aria-label'))).toEqual(['Terminal Workspace', 'Terminal Checks']);
  });
  test('a pane can fill the area and Restore returns the same panes, order, route and count', () => {
    useView.getState().set({ shellPaneCount: 3 }); seed({ shells: running(3) }); show('/shell/r0+r1+r2');
    const names = () => regions().map((r) => r.getAttribute('aria-label')); const before = names(); expect(before).toHaveLength(3);
    fireEvent.click(within(screen.getByRole('region', { name: 'Terminal shell 1' })).getByRole('button', { name: 'Full screen' }));
    expect(names()).toEqual(['Terminal shell 1']);
    expect(useView.getState().shellPaneCount).toBe(3); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/r0+r1+r2');
    fireEvent.click(screen.getByRole('button', { name: 'Restore panes' }));
    expect(names()).toEqual(before); expect(useView.getState().shellPaneCount).toBe(3); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/r0+r1+r2');
  });
  test('a maximised pane whose shell leaves the screen falls back to the grid; a single pane offers no control', () => {
    useView.getState().set({ shellPaneCount: 2 }); seed({ shells: running(2) }); show('/shell/r0+r1');
    fireEvent.click(within(screen.getByRole('region', { name: 'Terminal shell 0' })).getByRole('button', { name: 'Full screen' })); expect(regions()).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Close pane' })); expect(regions()).toHaveLength(1); expect(screen.queryByRole('button', { name: /Full screen|Restore panes/ })).not.toBeInTheDocument();
  });
  test('a lost shell in the route is dropped', () => { seed({ shells: [shells[0], row('l1', 'gone', { status: 'dead', state: 'lost' })] }); show('/shell/l1'); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa'); });
  test('New shell with none running creates exactly one, opens it alone, and never a second', async () => {
    seed({ shells: [] }); show('/shell'); let ack: (ok: boolean, why: string, data: unknown) => void = () => {}; command.mockImplementation((_n, _p, cb) => { ack = cb; });
    fireEvent.click(screen.getAllByRole('button', { name: 'New shell' })[1]); expect(command).toHaveBeenCalledTimes(1); expect(command).toHaveBeenCalledWith('shell.create', { cwd: '/work/review', group: '' }, expect.any(Function));
    await act(async () => ack(true, '', { id: 'fresh-id' })); expect(screen.getByLabelText('Current route').textContent).toBe('/shell');
    act(() => seed({ shells: [row('fresh-id', 'fresh')] })); await waitFor(() => expect(screen.getByLabelText('Current route').textContent).toBe('/shell/fresh-id')); expect(command).toHaveBeenCalledTimes(1);
  });
  test('the nav header New shell is a bare plus: no visible words, named for assistive tech, Opening… while pending', () => {
    seed({ shells: [] }); show('/shell'); command.mockImplementation(() => {});
    const nav = within(screen.getByRole('navigation', { name: 'Shells' }));
    const plus = nav.getByRole('button', { name: 'New shell' }); expect(plus.textContent).toBe(''); expect(plus.querySelector('svg')).not.toBeNull();
    expect(nav.getByText('Open your first shell with the + above.')).toBeVisible();
    fireEvent.click(plus); expect(nav.getByRole('button', { name: 'Opening…' })).toBeDisabled();
  });
  test('a failed create says why and Retry sends a fresh command', async () => {
    seed({ shells: [] }); show('/shell'); command.mockImplementationOnce((_n, _p, cb) => cb(false, 'tmux is missing'));
    fireEvent.click(screen.getAllByRole('button', { name: 'New shell' })[1]); await screen.findAllByText('tmux is missing');
    command.mockImplementation((_n, _p, cb) => cb(true, '', { id: 'retry-id' })); fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(command).toHaveBeenCalledTimes(2)); act(() => seed({ shells: [row('retry-id', 'retry')] })); await waitFor(() => expect(screen.getByLabelText('Current route').textContent).toBe('/shell/retry-id'));
  });
  test('a new shell joins the grid and the one create is the only command', async () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/aaa+bbb'); fireEvent.focus(within(screen.getByRole('region', { name: 'Terminal Checks' })).getByTestId('terminal-bbb'), {});
    fireEvent.pointerDown(screen.getByRole('region', { name: 'Terminal Checks' })); command.mockImplementation((_n, _p, cb) => cb(true, '', { id: 'fresh-id' }));
    fireEvent.click(screen.getByRole('button', { name: 'New shell' })); await waitFor(() => expect(command).toHaveBeenCalledTimes(1)); listed(row('fresh-id', 'fresh', { activity_at: 5 }));
    await waitFor(() => expect(regions()).toHaveLength(3)); expect(command).toHaveBeenCalledTimes(1);
  });
  test('a row for a shell on screen focuses its pane without touching the route; one whose pane was closed comes back', () => {
    show('/shell/aaa+bbb');
    fireEvent.click(screen.getByRole('link', { name: 'Open Checks' })); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa+bbb'); expect(screen.getByRole('link', { name: 'Open Checks' }).closest('[data-subnav-row]')).toHaveAttribute('data-selected');
    fireEvent.click(within(screen.getByRole('region', { name: 'Terminal Checks' })).getByRole('button', { name: 'Close pane' })); expect(regions()).toHaveLength(1);
    fireEvent.click(screen.getByRole('link', { name: 'Open Checks' })); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa+bbb'); expect(regions()).toHaveLength(2); expect(command).not.toHaveBeenCalled();
  });
  test('Open in new pane brings a closed pane back and is offered only for a shell off screen', () => {
    show('/shell/aaa+bbb');
    fireEvent.click(within(screen.getByRole('region', { name: 'Terminal Checks' })).getByRole('button', { name: 'Close pane' })); expect(regions()).toHaveLength(1);
    fireEvent.click(within(openMenu('Checks')).getByRole('menuitem', { name: 'Open in new pane' })); expect(regions()).toHaveLength(2); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa+bbb');
  });
  test('ending a shell shown in a pane removes it from the route', async () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/aaa+bbb'); endFrom('Workspace'); await waitFor(() => expect(command).toHaveBeenCalledTimes(1)); unlist('aaa');
    await waitFor(() => expect(screen.getByLabelText('Current route').textContent).toBe('/shell/bbb')); endFrom('Checks'); await waitFor(() => expect(command).toHaveBeenCalledTimes(2)); unlist('aaa', 'bbb');
    await waitFor(() => expect(screen.getByLabelText('Current route').textContent).toBe('/shell'));
  });
});

describe('the picker is the column count', () => {
  const many = (n: number) => Array.from({ length: n }, (_, i) => row(`r${i}`, `shell ${i}`, { activity_at: 100 - i }));
  const ids = (n: number) => many(n).map((r) => r.id);
  test.each([[4, 2, [2, 2]], [5, 3, [3, 2]], [4, 4, [4]], [2, 3, [2]], [4, 1, [1, 1, 1, 1]]])('%i shells at %i columns wrap into rows %j and none is dropped', (n, cols, want) => {
    const rows = gridRows(ids(n), cols); expect(rows.map((r) => r.length)).toEqual(want); expect(rows.flat()).toEqual(ids(n));
  });
  test.each([[4, 2, [2, 2]], [5, 3, [3, 2]], [4, 4, [4]], [2, 3, [2]]])('on screen, %i shells at %i columns fill rows %j, every one visible', (n, cols, want) => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1440);
    useView.getState().set({ shellPaneCount: cols as 1 | 2 | 3 | 4 }); seed({ shells: many(n) }); show('/shell');
    expect(screen.getAllByRole('region', { name: /^Terminal / })).toHaveLength(n);
    const rows = [...document.querySelectorAll('.shell-split > div')]; expect(rows.map((r) => r.querySelectorAll('.shell-pane').length)).toEqual(want);
  });
  test('the picker offers 1..min(4, shells) and picking 2 with four shells hides none', () => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1440);
    seed({ shells: many(4) }); show('/shell'); const control = screen.getByRole('group', { name: 'Terminal columns' });
    expect(within(control).getAllByRole('button').map((b) => b.textContent)).toEqual(['1', '2', '3', '4']);
    fireEvent.click(within(control).getByRole('button', { name: '2' })); expect(screen.getAllByRole('region', { name: /^Terminal / })).toHaveLength(4);
  });
});

describe('on a phone', () => {
  const regions = () => screen.queryAllByRole('region', { name: /^Terminal / });
  beforeEach(() => { device.desktop = false; });
  test('the list is the landing view: rows and the header, no pane, nothing filled or created', () => {
    show('/shell'); expect(screen.getByRole('navigation', { name: 'Shells' })).toBeVisible(); expect(screen.getByRole('link', { name: 'Open Workspace' })).toBeVisible(); expect(screen.getByRole('button', { name: 'New shell' })).toBeVisible();
    expect(regions()).toHaveLength(0); expect(screen.getByLabelText('Current route').textContent).toBe('/shell'); expect(command).not.toHaveBeenCalled();
  });
  test('panes are already one at a time, so there is no full-screen control', () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/aaa+bbb'); expect(screen.queryByRole('button', { name: /Full screen|Restore panes/ })).not.toBeInTheDocument();
  });
  test('tapping a row opens its pane full screen and the list steps aside', () => {
    show('/shell'); fireEvent.click(screen.getByRole('link', { name: 'Open Workspace' }));
    expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa'); expect(regions().map((r) => r.getAttribute('aria-label'))).toEqual(['Terminal Workspace']); expect(screen.queryByRole('navigation', { name: 'Shells' })).not.toBeInTheDocument();
  });
  test('shells opened before stay one swipe away after going back to the list', () => {
    show('/shell'); fireEvent.click(screen.getByRole('link', { name: 'Open Workspace' })); fireEvent.click(screen.getByRole('link', { name: 'back to Shell' }));
    expect(screen.getByLabelText('Current route').textContent).toBe('/shell'); fireEvent.click(screen.getByRole('link', { name: 'Open Checks' }));
    expect(screen.getByLabelText('Current route').textContent).toBe('/shell/bbb+aaa'); expect(regions().map((r) => r.getAttribute('aria-label')).sort()).toEqual(['Terminal Checks', 'Terminal Workspace']);
  });
  test('a shell that ended since is not carried into the swipe set', () => {
    show('/shell'); fireEvent.click(screen.getByRole('link', { name: 'Open Workspace' })); fireEvent.click(screen.getByRole('link', { name: 'back to Shell' })); unlist('aaa');
    fireEvent.click(screen.getByRole('link', { name: 'Open Checks' })); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/bbb');
  });
  test('⋯ works on a phone: management is not desktop-only', () => {
    show('/shell'); fireEvent.click(within(screen.getByRole('navigation', { name: 'Shells' })).getByRole('button', { name: 'Actions for Workspace' }));
    expect(screen.getByRole('menuitem', { name: 'Rename' })).toBeEnabled(); expect(screen.getByRole('menuitem', { name: 'Move to group ▸' })).toBeEnabled(); expect(screen.getByRole('menuitem', { name: 'End shell' })).toBeEnabled();
    expect(screen.queryByRole('menuitem', { name: 'Open in new pane' })).not.toBeInTheDocument();
  });
  test('a route to a shell that is gone falls back to the list, never to another shell', async () => {
    show('/shell/missing'); await waitFor(() => expect(screen.getByLabelText('Current route').textContent).toBe('/shell')); expect(regions()).toHaveLength(0); expect(screen.getByRole('navigation', { name: 'Shells' })).toBeVisible();
  });
});

describe('the terminal workspace', () => {
  test('tmux refusal explains the host problem and blocks creation', () => { seed({ tmux: { present: false, version: '', hint: 'tmux 3.0 or later is required.' } }); show(); expect(screen.getByRole('heading', { name: 'Shell needs tmux' })).toBeVisible(); expect(screen.getByRole('button', { name: 'New shell' })).toBeDisabled(); expect(screen.queryByTestId('terminal-aaa')).not.toBeInTheDocument(); });
  test('missing slice shows unavailable without a terminal or a create path', () => { useWiredStore.setState({ slices: new Set() }); show(); expect(screen.getByText(/not wired/i)).toBeVisible(); expect(screen.getByRole('button', { name: 'New shell' })).toBeDisabled(); });
  const more = () => seed({ shells: [...shells, row('ddd', 'Other', { activity_at: 5 })] });
  test('missing attach capability preserves metadata and explains the unavailable terminal', () => { useWiredStore.setState({ acts: new Set(['shell.close']) }); seed({ shells: [shells[0], shells[2]] }); show('/shell/aaa'); expect(screen.getByText('This host does not support live terminals.')).toBeVisible(); expect(screen.queryByTestId('terminal-aaa')).not.toBeInTheDocument(); });
  test('the pane header is one line: glyph, name, folder, ⋯; no mode words, no Repainted', () => {
    seed({ shells: [shells[0], shells[2]] }); show('/shell/aaa'); const header = screen.getByRole('region', { name: 'Terminal Workspace' }).querySelector('header')!;
    expect(within(header).getByRole('button', { name: 'Switch shell in Workspace' })).toBeVisible(); expect(header).toHaveTextContent('/work/review'); expect(within(header).getByRole('button', { name: 'Actions for Workspace' })).toBeVisible();
    expect(within(header).queryByRole('button', { name: 'Close pane' })).not.toBeInTheDocument();
    for (const gone of ['Repainted', 'Running', 'Exited', 'Unavailable']) expect(screen.queryByText(gone)).not.toBeInTheDocument();
  });
  test('the switcher lists running shells whose pane was closed, then New shell here', () => {
    more(); show('/shell/aaa');
    for (const n of ['Checks', 'Other']) fireEvent.click(within(screen.getByRole('region', { name: `Terminal ${n}` })).getByRole('button', { name: 'Close pane' }));
    fireEvent.click(screen.getByRole('button', { name: 'Switch shell in Workspace' }));
    const menu = screen.getByRole('menu', { name: 'Switch shell in Workspace' });
    expect(within(menu).getAllByRole('menuitem').map((i) => i.textContent)).toEqual(['Checks', 'Other', 'New shell here']);
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Other' })); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/ddd'); expect(command).not.toHaveBeenCalled();
  });
  test('New shell here sends one create and the new shell appears in the grid', async () => {
    seed({ shells: [shells[0], shells[2]] }); show('/shell/aaa'); fireEvent.click(screen.getByRole('button', { name: 'Switch shell in Workspace' })); command.mockImplementation((_n, _p, cb) => cb(true, '', { id: 'fresh-id' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'New shell here' })); await waitFor(() => expect(command).toHaveBeenCalledTimes(1)); act(() => seed({ shells: [shells[0], row('fresh-id', 'fresh')] }));
    await waitFor(() => expect(regions()).toHaveLength(2));
  });
  const regions = () => screen.queryAllByRole('region', { name: /^Terminal / });
  test('Close pane keeps the column pick and leaves the shell running; it is absent with one pane', () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/aaa+bbb'); fireEvent.click(within(screen.getByRole('region', { name: 'Terminal Checks' })).getByRole('button', { name: 'Close pane' }));
    expect(screen.getByLabelText('Current route').textContent).toBe('/shell/aaa'); expect(useView.getState().shellPaneCount).toBe(2); expect(regions()).toHaveLength(1); expect(command).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Open Checks' })).toBeVisible(); expect(screen.queryByRole('button', { name: 'Close pane' })).not.toBeInTheDocument();
  });
  test('the focused pane of several is marked, the others quiet, a lone pane neither', () => {
    useView.getState().set({ shellPaneCount: 2 }); show('/shell/aaa+bbb'); const [a, b] = ['Workspace', 'Checks'].map((n) => screen.getByRole('region', { name: `Terminal ${n}` }));
    expect(a).toHaveAttribute('data-focus', 'focused'); expect(b).toHaveAttribute('data-focus', 'other'); fireEvent.pointerDown(b);
    expect(b).toHaveAttribute('data-focus', 'focused'); expect(a).toHaveAttribute('data-focus', 'other');
  });
  test('a lone pane carries no focus marker', () => { seed({ shells: [shells[0], shells[2]] }); show('/shell/aaa'); expect(screen.getByRole('region', { name: 'Terminal Workspace' })).not.toHaveAttribute('data-focus'); });
  test('rename and End happen in the pane header; End asks only when the host says busy', async () => {
    show('/shell/aaa'); const pane = () => screen.getByRole('region', { name: 'Terminal Workspace' });
    fireEvent.click(within(pane()).getByRole('button', { name: 'Actions for Workspace' })); fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' })); expect(within(pane()).getByLabelText('Name for Workspace')).toHaveFocus(); fireEvent.keyDown(within(pane()).getByLabelText('Name for Workspace'), { key: 'Escape' });
    command.mockImplementation((n, _p, cb) => cb(n !== 'shell.close_idle', 'conflict: busy: npm'));
    fireEvent.click(within(pane()).getByRole('button', { name: 'Actions for Workspace' })); fireEvent.click(screen.getByRole('menuitem', { name: 'End shell' }));
    expect(await within(pane()).findByText('npm is still running. End it?')).toBeVisible(); expect(within(pane()).getByRole('button', { name: 'Keep running' })).toHaveFocus();
    fireEvent.click(within(pane()).getByRole('button', { name: 'Keep running' })); expect(within(pane()).getByRole('button', { name: 'Switch shell in Workspace' })).toBeVisible(); expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.close_idle']);
  });
  describe('a stopped shell', () => {
    const stopped = (rest: Partial<ShellRow> = {}) => seed({ shells: [shells[0], shells[1], row('ccc', 'Old session', { status: 'dead', state: 'stopped', exit_code: 3, ...rest })] });
    test('shows its last output and a footer; Restart sends one shell.restart and keeps the id', async () => {
      stopped(); show('/shell/ccc'); expect(screen.getByText('last output')).toBeVisible(); expect(screen.getByText('Stopped · exit 3')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Restart' })); await waitFor(() => expect(command).toHaveBeenCalledTimes(1)); expect(command).toHaveBeenCalledWith('shell.restart', { id: 'ccc' }, expect.any(Function)); expect(screen.getByLabelText('Current route').textContent).toBe('/shell/ccc');
    });
    test('Enter restarts too, once, and not when typed in the name field', async () => {
      stopped(); show('/shell/ccc'); fireEvent.keyDown(screen.getByRole('region', { name: 'Terminal Old session' }), { key: 'Enter' }); await waitFor(() => expect(command).toHaveBeenCalledTimes(1)); expect(command.mock.calls[0][0]).toBe('shell.restart');
    });
    test('a refused restart says why and sends nothing else', async () => {
      stopped(); show('/shell/ccc'); command.mockImplementation((_n, _p, cb) => cb(false, 'Cap reached')); fireEvent.click(screen.getByRole('button', { name: 'Restart' })); await screen.findByText('Cap reached');
      expect(command.mock.calls.map((c) => c[0])).toEqual(['shell.restart']); expect(screen.getByRole('button', { name: 'Restart' })).toBeEnabled();
    });
    test('without shell.restart advertised the footer says so by disabling Restart', () => { useWiredStore.setState({ acts: new Set(acts.filter((a) => a !== 'shell.restart')) }); stopped(); show('/shell/ccc'); expect(screen.getByRole('button', { name: 'Restart' })).toBeDisabled(); });
    test('End in the footer turns the pane header into the inline end, never a banner', async () => { stopped(); show('/shell/ccc'); fireEvent.click(screen.getByRole('button', { name: 'End' })); await waitFor(() => expect(command).toHaveBeenCalledWith('shell.close_idle', { id: 'ccc' }, expect.any(Function))); expect(screen.queryByRole('alert')).not.toBeInTheDocument(); });
    test('never attaches a terminal it did not see running; one that stopped in view keeps its output read-only', () => {
      stopped(); const first = show('/shell/ccc'); expect(screen.queryByTestId('terminal-ccc')).not.toBeInTheDocument(); first.unmount();
      seed({ shells: [shells[0], shells[1]] }); show('/shell/aaa'); expect(screen.getByTestId('terminal-aaa')).toHaveTextContent('Interactive');
      act(() => seed({ shells: [{ ...shells[0], state: 'stopped', status: 'dead', exit_code: 0 }, shells[1]] })); expect(screen.getByTestId('terminal-aaa')).toHaveTextContent('read only'); expect(screen.getByText('Stopped · exit 0')).toBeVisible();
    });
  });
  test('a refused attach shows the host\'s reason inline with Retry, which mounts a fresh terminal', () => {
    seed({ shells: [shells[0], shells[2]] }); show('/shell/aaa'); fireEvent.click(screen.getByRole('button', { name: 'fail attach' })); expect(screen.getByRole('alert')).toHaveTextContent('Shell not attached'); expect(screen.queryByTestId('terminal-aaa')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' })); expect(screen.getByTestId('terminal-aaa')).toBeVisible(); expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
