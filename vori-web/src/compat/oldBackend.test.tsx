/** A 0.4 frontend against a 0.3.4 desktop: the hello lists the acts 0.3.4
 *  serves (none of the 0.4 verbs), and the slices carry none of the 0.4
 *  fields. Nothing may throw, and nothing may offer what that server
 *  cannot honour. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { usePermissions, useProfile } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { PermissionsGroup } from '../screens/settings/Permissions';
import { PermissionCard } from '../components/AttentionCard';
import { AgentCeiling } from '../screens/extensions/AgentCeiling';
import { EchoRecheckNotice } from '../components/EchoRecheckNotice';
import { ModelModeChip } from '../app/ModelModeChip';
import { ProfileGroup } from '../screens/settings/Profile';
import { EngineGroup } from '../screens/settings/Engine';

const send = vi.fn();
vi.mock('../connection/connection', () => ({ connection: { act: (...a: unknown[]) => send(...a), query: vi.fn() } }));

/** What 0.3.4's hello lists: the permission answers and grant edits, and none of the 0.4 verbs. */
const ACTS_034 = ['say', 'approve', 'deny', 'always', 'permission_dismiss', 'permission_reopen',
  'perm_grant_class', 'perm_revoke_class', 'perm_revoke_tool', 'perm_revoke_server'];
const base = usePermissions.getState().data;
const ask = { request_id: 'r1', agent: 'main', tool: 'Bash', obj: 'run a command', action_class: 'shell', asked_at: 1 } as never;

beforeEach(() => {
  send.mockReset();
  useWiredStore.setState({ ready: true, slices: new Set(['permissions', 'profile', 'settings']), acts: new Set(ACTS_034) });
  // 0.3.4's permissions slice: the mode in the CLI's own spelling, no modes table, no serious list, no log.
  usePermissions.getState().apply({ ...base, mode: 'bypassPermissions' }, -1);
});
afterEach(() => usePermissions.getState().apply(base, -1));

test('permissions page on 0.3.4 offers no mode to pick and says what is running', () => {
  render(<MemoryRouter><PermissionsGroup /></MemoryRouter>);
  expect(screen.queryByRole('radiogroup', { name: 'Ginu’s mode' })).toBeNull();
  expect(screen.queryAllByRole('radio')).toHaveLength(0);
  expect(screen.getByText(/cannot switch the mode/)).toBeVisible();
  expect(screen.getByText(/Full auto/)).toBeVisible();
  expect(send).not.toHaveBeenCalled();
});

test('permissions page on 0.3.4 keeps the grants it can revoke', () => {
  usePermissions.getState().apply({ ...base, mode: 'bypassPermissions', standing_grants: ['commit'] }, -1);
  render(<MemoryRouter><PermissionsGroup /></MemoryRouter>);
  const revoke = screen.getByRole('button', { name: 'Revoke commit' });
  expect(revoke).toBeEnabled();
  fireEvent.click(revoke);
  expect(send).toHaveBeenCalledWith('perm_revoke_class', { cls: 'commit' }, expect.any(Function));
});

test('refusal: mode radios never answer a click when set_permission_mode is not served', () => {
  usePermissions.getState().apply({ ...base, mode: 'ask', engine: 'claude',
    modes: { claude: { full_auto: { available: true, reason: '' }, edit: { available: true, reason: '' },
      ask: { available: true, reason: '' }, read_only: { available: true, reason: '' } } } }, -1);
  render(<MemoryRouter><PermissionsGroup /></MemoryRouter>);
  for (const r of screen.queryAllByRole('radio')) fireEvent.click(r);
  expect(send).not.toHaveBeenCalledWith('set_permission_mode', expect.anything(), expect.anything());
});

test('the permission card on 0.3.4 renders without a why, and approve is live', () => {
  render(<PermissionCard ask={ask} />);
  expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
  expect(send).not.toHaveBeenCalledWith('set_permission_mode', expect.anything(), expect.anything());
});

test('refusal: a server that does not serve approve shows an Approve and Deny that cannot be pressed', () => {
  useWiredStore.setState({ acts: new Set(ACTS_034.filter((a) => a !== 'approve' && a !== 'deny')) });
  render(<PermissionCard ask={ask} />);
  expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Deny' })).toBeDisabled();
});

test('the agent ceiling is not offered on 0.3.4', () => {
  render(<AgentCeiling slug="a" mandate="write" />);
  expect(screen.queryAllByRole('radio').filter((r) => !r.hasAttribute('aria-disabled'))).toHaveLength(0);
  expect(screen.getByText(/cannot set a ceiling/)).toBeVisible();
});

test('the echo re-check notice is absent on 0.3.4', () => {
  const { container } = render(<EchoRecheckNotice />);
  expect(container).toBeEmptyDOMElement();
});

test('the mode chip reads the CLI spelling and nothing else', () => {
  const { rerender } = render(<MemoryRouter><ModelModeChip model={undefined} rawMode="bypassPermissions" /></MemoryRouter>);
  expect(screen.getByText('Full auto')).toBeVisible();
  rerender(<MemoryRouter><ModelModeChip model={undefined} rawMode={undefined} /></MemoryRouter>);
  expect(screen.queryByText('Full auto')).toBeNull();
});

test('Profile on 0.3.4 offers no voice-ask choice it cannot save', () => {
  useProfile.getState().apply({ fields: [{ key: 'name', value: 'Alex', learned: 'told' }] } as never, -1);
  render(<MemoryRouter><ProfileGroup /></MemoryRouter>);
  expect(screen.getByText('Alex')).toBeVisible();
  expect(screen.queryByRole('group', { name: 'Ask me by voice' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Never' })).toBeNull();
});

test('control: Profile on 0.4 does show the voice-ask choice', () => {
  useWiredStore.setState({ acts: new Set([...ACTS_034, 'profile_ask_set']) });
  useProfile.getState().apply({ fields: [{ key: 'name', value: 'Alex', learned: 'told' }] } as never, -1);
  render(<MemoryRouter><ProfileGroup /></MemoryRouter>);
  expect(screen.getByRole('group', { name: 'Ask me by voice' })).toBeVisible();
});

test('Engine Rules tab on 0.3.4 says it is not served and offers no editor', () => {
  render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
  fireEvent.click(screen.getByRole('tab', { name: 'Rules' }));
  expect(screen.getByRole('tabpanel', { name: 'Rules' })).toBeVisible();
  expect(screen.queryByRole('textbox', { name: /new rule/ })).toBeNull();
  expect(screen.getByText(/runtime rules/i)).toBeVisible();
  expect(send).not.toHaveBeenCalled();
});
