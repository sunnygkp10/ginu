import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { usePermissions } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { PermissionsGroup, resetFullAutoConfirm } from './Permissions';
const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = usePermissions.getState().data;
const mount = () => render(<MemoryRouter initialEntries={['/settings/permissions']}><PermissionsGroup /></MemoryRouter>);
beforeEach(() => { send.mockReset(); resetFullAutoConfirm(); useWiredStore.setState({ ready: true, slices: new Set(['permissions']), acts: null }); usePermissions.getState().apply({ ...base, mode: 'bypassPermissions' }, -1); });
afterEach(() => usePermissions.getState().apply(base, -1));
const MODES = {
  claude: { full_auto: { available: true, reason: '' }, edit: { available: true, reason: '' }, ask: { available: true, reason: '' }, read_only: { available: true, reason: '' } },
  gemini: { full_auto: { available: true, reason: '' }, edit: { available: false, reason: 'Gemini can’t ask yet, so it runs on Full auto or Read only' },
    ask: { available: false, reason: 'Gemini can’t ask yet, so it runs on Full auto or Read only' }, read_only: { available: true, reason: '' } },
};
const live = (over: Record<string, unknown> = {}) => usePermissions.getState().apply({
  ...base, mode: 'full_auto', engine: 'claude', modes: MODES,
  serious: ['push', 'publish', 'sudo', 'delete', 'history', 'system'], ...over }, -1);
const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) });

test('four modes, widest first, the current one checked', () => {
  live(); mount();
  const rows = within(screen.getByRole('radiogroup', { name: 'Ginu’s mode' })).getAllByRole('radio');
  const want = ['Full auto (default)', 'Edit automatically', 'Ask', 'Read only'];
  expect(rows).toHaveLength(4);
  rows.forEach((r, k) => expect(r.textContent?.startsWith(want[k])).toBe(true));
  expect(radio('Full auto')).toHaveAttribute('aria-checked', 'true');
  expect(radio('Ask')).toHaveAttribute('aria-checked', 'false');
  expect(screen.getByText('Checks with you before every change.')).toBeVisible();
  expect(screen.getByText('Engine: Claude · switches instantly')).toBeVisible();
});
test('choosing a mode sends the act and spins on that row until it lands', () => {
  live(); mount();
  fireEvent.click(radio('Ask'));
  expect(send).toHaveBeenCalledWith('set_permission_mode', { mode: 'ask' }, expect.any(Function));
  expect(radio('Ask')).toHaveAttribute('aria-busy', 'true');
  act(() => { send.mock.calls[0][2](true, ''); usePermissions.getState().apply({ ...usePermissions.getState().data, mode: 'ask' }, -1); });
  expect(radio('Ask')).toHaveAttribute('aria-checked', 'true');
  expect(radio('Ask')).not.toHaveAttribute('aria-busy');
  expect(screen.getByText('Engine: Claude · switched')).toBeVisible();
});
test('a refusal snaps back and says why', () => {
  live(); mount();
  fireEvent.click(radio('Read only'));
  act(() => send.mock.calls[0][2](false, 'that engine cannot do it'));
  expect(radio('Full auto')).toHaveAttribute('aria-checked', 'true');
  expect(radio('Read only')).toHaveAttribute('aria-checked', 'false');
  expect(screen.getByRole('alert')).toHaveTextContent('that engine cannot do it');
});
test('loosening to Full auto confirms once per session; going down never does', async () => {
  live({ mode: 'ask' }); mount();
  fireEvent.click(radio('Read only'));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(send).toHaveBeenLastCalledWith('set_permission_mode', { mode: 'read_only' }, expect.any(Function));
  act(() => send.mock.calls[0][2](true, ''));
  send.mockReset();
  fireEvent.click(radio('Full auto'));
  expect(send).not.toHaveBeenCalled();
  const dialog = screen.getByRole('dialog');
  expect(dialog).toHaveTextContent('only pushes, publishing, sudo and deletes outside the project reach you');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Full auto' }));
  expect(send).toHaveBeenCalledWith('set_permission_mode', { mode: 'full_auto' }, expect.any(Function));
  act(() => send.mock.calls[0][2](true, ''));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  send.mockReset();
  fireEvent.click(radio('Full auto'));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(send).toHaveBeenCalledWith('set_permission_mode', { mode: 'full_auto' }, expect.any(Function));
});
test('choosing the mode already on sends nothing and never confirms', () => {
  live(); mount();
  fireEvent.click(radio('Full auto'));
  expect(send).not.toHaveBeenCalled(); expect(screen.queryByRole('dialog')).toBeNull();
});
test('a mode the engine cannot honour is disabled, with the reason as its line', () => {
  live({ engine: 'gemini' }); mount();
  expect(radio('Ask')).toHaveAttribute('aria-disabled', 'true');
  expect(radio('Edit automatically')).toHaveTextContent('Gemini can’t ask yet');
  fireEvent.click(radio('Ask'));
  expect(send).not.toHaveBeenCalled();
  expect(radio('Read only')).not.toHaveAttribute('aria-disabled');
  expect(screen.getByText(/runs without Ginu’s gate in Full auto/)).toBeVisible();
});
test('the serious list is shown as chips from the slice, and the baselines are gone', () => {
  live(); mount();
  expect(within(screen.getByRole('list', { name: 'Always asks' })).getAllByRole('listitem').map((li) => li.textContent))
    .toEqual(['push', 'publish', 'sudo', 'delete outside', 'history rewrites', 'system changes']);
  expect(screen.queryByText('Not reported')).toBeNull();
  expect(screen.queryByText(/Baselines are read-only/)).toBeNull();
  expect(screen.getByRole('link', { name: 'Set a ceiling per agent →' })).toHaveAttribute('href', '/extensions/agents');
});
test('an older server: no chips, no mode rows, and it says what is running and that it cannot be switched', () => {
  usePermissions.getState().apply({ ...base, mode: 'bypassPermissions' }, -1);
  useWiredStore.setState({ acts: new Set(['approve']) }); mount();
  expect(screen.queryByRole('list', { name: 'Always asks' })).toBeNull();
  expect(screen.getByText('This server cannot switch the mode from here.')).toBeVisible();
  expect(screen.getByText('Ginu is running in Full auto.')).toBeVisible();
  expect(screen.queryByRole('radio')).toBeNull(); expect(send).not.toHaveBeenCalled();
});
test('shows every grant in its own category without truncating its value', () => {
  const path = '/Users/reviewer/work/a-very-long-project-name/with/a/nested/directory';
  usePermissions.getState().apply({ ...base, standing_grants: [path, 'Read(*)'], server_grants: ['local-tools'], tool_grants: ['mcp__local__read'] }, -1); mount();
  expect(within(screen.getByRole('region', { name: 'Standing grants' })).getAllByRole('listitem').map((el) => el.textContent?.split(' · ')[0])).toEqual([path, 'Read(*)']);
  expect(screen.getByRole('region', { name: 'Servers' })).toHaveTextContent('local-tools');
  expect(screen.getByRole('region', { name: 'Tools' })).toHaveTextContent('mcp__local__read');
});
test('empty and legacy missing arrays each explain that no grants were reported', () => {
  const data = { ...base }; Reflect.deleteProperty(data, 'server_grants'); Reflect.deleteProperty(data, 'tool_grants');
  usePermissions.getState().apply(data, -1); mount(); expect(screen.getAllByText('None reported')).toHaveLength(3);
});

test('unavailable permissions do not expose stale grants or controls', () => {
  useWiredStore.setState({ slices: new Set() }); mount();
  expect(screen.getByText(/permissions — not wired/)).toBeVisible(); expect(screen.queryByRole('radiogroup')).toBeNull();
});
test('help explains the modes and opening it sends nothing', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'about Permissions' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('Always asks');
  expect(send).not.toHaveBeenCalled(); expect(screen.queryByRole('tablist')).toBeNull();
});

const grants = () => usePermissions.getState().apply({ ...base, standing_grants: ['commit'], server_grants: ['chrome-devtools'], tool_grants: ['mcp__local__read'] }, -1);
test.each([
  ['Revoke commit', 'perm_revoke_class', { cls: 'commit' }],
  ['Revoke chrome-devtools', 'perm_revoke_server', { server: 'chrome-devtools' }],
  ['Revoke mcp__local__read', 'perm_revoke_tool', { tool: 'mcp__local__read' }],
])('%s sends its act and spins until acknowledged', (name, act_, params) => {
  grants(); mount();
  fireEvent.click(screen.getByRole('button', { name }));
  expect(send).toHaveBeenCalledWith(act_, params, expect.any(Function));
  expect(screen.getByRole('button', { name })).toHaveAttribute('aria-busy', 'true');
  act(() => send.mock.calls[0][2](true, ''));
  expect(screen.getByRole('button', { name })).not.toHaveAttribute('aria-busy');
});
test('a safe class grants in one click', () => {
  grants(); mount(); fireEvent.click(screen.getByRole('button', { name: 'Allow install' }));
  expect(send).toHaveBeenCalledWith('perm_grant_class', { cls: 'install' }, expect.any(Function));
});
test('an ask-tier class sends nothing until the modal is confirmed, then carries confirm', () => {
  grants(); mount(); fireEvent.click(screen.getByRole('button', { name: 'Allow network' }));
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Allow network' }));
  expect(send).toHaveBeenCalledWith('perm_grant_class', { cls: 'network', confirm: true }, expect.any(Function));
});
test('the serious list is never offered as a grant', () => {
  grants(); mount();
  for (const cls of ['push', 'publish', 'sudo', 'delete', 'history', 'system']) {
    expect(screen.queryByRole('button', { name: `Allow ${cls}` })).toBeNull();
  }
});
test('a refusal is shown, not swallowed', () => {
  grants(); mount(); fireEvent.click(screen.getByRole('button', { name: 'Allow install' }));
  act(() => send.mock.calls[0][2](false, 'install is not a grantable class'));
  expect(screen.getByRole('alert')).toHaveTextContent('not a grantable class');
});
test('an older server without the acts disables the controls with a plain reason', () => {
  grants(); useWiredStore.setState({ acts: new Set(['approve']) }); mount();
  expect(screen.getByRole('button', { name: 'Revoke commit' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Allow install' })).toBeDisabled();
  expect(screen.getByText('This server cannot grant classes from here.')).toBeVisible();
  expect(screen.getAllByText('This server cannot revoke these grants.')).toHaveLength(3);
});

test('each grant says where it was made', () => {
  usePermissions.getState().apply({ ...base, standing_grants: ['commit'], server_grants: [], tool_grants: ['mcp__local__read', 'mcp__local__old'],
    grant_origins: { 'class:commit': 'app', 'tool:mcp__local__read': 'ide:vscode-site-1' } }, -1);
  mount();
  expect(screen.getByText(/made in VS Code \(vscode-site-1\)/)).toBeInTheDocument();
  expect(screen.getByText(/made in the app/)).toBeInTheDocument();
  expect(screen.getByText(/origin not recorded/)).toBeInTheDocument();
});

// T16: Activity (permission modes §6.3)
const ROWS = [
  { ts: 1700000000, outcome: 'judged_allow', label: 'modelpick', actor: 'worker', obj: 'use the firefox list pages tool', reason: 'the brief names the browser', mode: 'full_auto', verdict: 'judge' },
  { ts: 1700000060, outcome: 'ask', label: 'main', actor: 'main', obj: 'push to origin main', mode: 'full_auto', verdict: 'user' },
  { ts: 1700000120, outcome: 'notify', label: 'modelpick', actor: 'worker', obj: 'edit a.py', mode: 'full_auto', verdict: 'allow_mention' },
  { ts: 1700000180, outcome: 'denied', label: 'other', actor: 'worker', obj: 'write outside the workspace: ~/y', mode: 'ask', verdict: 'user' },
];
const activity = () => within(screen.getByRole('list', { name: 'Activity' })).getAllByRole('listitem');
const mountAt = (path: string) => render(<MemoryRouter initialEntries={[path]}><PermissionsGroup /></MemoryRouter>);
test('activity: newest first, one line each, and the three filters', () => {
  live({ recent: ROWS }); mount();
  expect(activity().map((li) => li.textContent)).toEqual([
    expect.stringContaining('you denied'), expect.stringContaining('done, mentioned'),
    expect.stringContaining('asked you'), expect.stringContaining('Ginu: ok')]);
  expect(activity()[2]).toHaveTextContent('Ginu');          // the main engine is named Ginu
  fireEvent.click(screen.getByRole('button', { name: 'Ginu decided' }));
  expect(activity().map((li) => li.textContent)).toEqual([
    expect.stringContaining('done, mentioned'), expect.stringContaining('Ginu: ok')]);
  fireEvent.click(screen.getByRole('button', { name: 'Asked you' }));
  expect(activity()).toHaveLength(2);
});
test('activity: tapping a row expands the reason, mode and verdict', () => {
  live({ recent: ROWS }); mount();
  const row = activity()[3];
  const line = within(row).getByRole('button');
  expect(line).toHaveAttribute('aria-expanded', 'false');
  expect(within(row).queryByText('the brief names the browser')).toBeNull();
  fireEvent.click(line);
  expect(line).toHaveAttribute('aria-expanded', 'true');
  expect(within(row).getByText('the brief names the browser')).toBeVisible();
  expect(within(row).getByText('full_auto')).toBeVisible();
});
test('activity: a task link filters to that task and shows what Ginu decided', () => {
  live({ recent: ROWS }); mountAt('/settings/permissions?label=modelpick');
  expect(activity()).toHaveLength(2);
  expect(screen.getByRole('button', { name: 'Ginu decided' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'Show every task, not just modelpick' }));
  expect(screen.queryByRole('button', { name: /not just modelpick/ })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'All' }));
  expect(activity()).toHaveLength(4);
});
test('activity: capped at 50 rows; an older server says it reports none', () => {
  live({ recent: Array.from({ length: 100 }, (_, k) => ({ ts: 1700000000 + k, outcome: 'ask', label: 'x', obj: `o${k}` })) });
  mount(); expect(activity()).toHaveLength(50);
  expect(activity()[0]).toHaveTextContent('o99');
});
test('activity: no recent field from the server', () => {
  live({ recent: undefined }); mount();
  expect(screen.getByText('This server does not report its decisions.')).toBeVisible();
});
