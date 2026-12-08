import { act, fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render, chooseOption } from '../../testUtils';
import { useLive } from '../../store/live';
import { useSession } from '../../store/slices';
import { useView } from '../../store/view';
import { useWiredStore } from '../../store/wired';
import type { AccountState } from '../../account/account';
import { ConnectionsGroup } from './Connections';
import { articleFor } from '../../help/help';
/** The detail an ⓘ panel no longer has room for lives in its guide article's
 *  `panel-<key>` section — what Ask Ginu and `taskctl help surface` read. */
const panelDetail = (key: string, slug: string) =>
  articleFor(slug)?.blocks.find((b) => b.id === `panel-${key}`)?.md ?? '';
const send = vi.fn(), resync = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn(), resync: () => resync() } }));
vi.mock('../../scratchpad/renderers', () => ({ ComponentRenderer: ({ obj }: { obj: { url: string } }) => <div aria-label="Pairing QR">{obj.url}</div> }));
// RemoteConnections' own gate is exercised here as a unit — account.ts's
// query/doors machinery already has its own suite in AccountRow.test.tsx.
let accountState: AccountState;
const signedIn = (overrides: Partial<AccountState> = {}): AccountState => ({
  view: { kind: 'signed-in', doors: [] }, canSignIn: true, canEmailSignIn: false, canSignOut: true, canDelete: true,
  pending: '', error: '', picture: null, signIn: vi.fn(), signOut: vi.fn(), deleteAccount: vi.fn(),
  ...overrides,
});
const signedOut = (overrides: Partial<AccountState> = {}): AccountState => ({
  view: { kind: 'signed-out' }, canSignIn: true, canEmailSignIn: false, canSignOut: false, canDelete: false,
  pending: '', error: '', picture: null, signIn: vi.fn(), signOut: vi.fn(), deleteAccount: vi.fn(),
  ...overrides,
});
// SignInDoors reads the real SIGN_IN_PROVIDERS/continueWithLabel and mounts
// the real EmailSignIn (gated on useWired, unaffected by this mock), so only
// useAccount itself is swapped for the fixture above.
vi.mock('../../account/account', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../account/account')>();
  return { ...actual, useAccount: () => accountState };
});
const base = useSession.getState().data;
const machine = { id: 'machine-a', name: 'Studio', url: 'https://studio.example.invalid' };
const mount = () => render(<MemoryRouter initialEntries={['/settings/connections']}><ConnectionsGroup /></MemoryRouter>);
const state = (remote: Partial<typeof base.remote>) => useSession.getState().apply({ ...base, remote: { state: 'off', capability: '', remaining_s: 0, ...remote } }, -1);
const remoteRegion = () => within(screen.getByRole('region', { name: 'Remote connections' }));
beforeEach(() => { send.mockReset(); resync.mockReset(); accountState = signedIn(); useWiredStore.setState({ ready: true, slices: new Set(['session']), acts: new Set(['session_command', 'remote_disconnect']), queries: new Set() }); state({}); useLive.setState({ pairing: null, conn: 'live' }); useView.setState({ machines: [machine], activeMachine: '' }); });
afterEach(() => { vi.restoreAllMocks(); useSession.getState().apply(base, -1); useLive.setState({ pairing: null }); useView.setState({ machines: [], activeMachine: '' }); });

test('opens the default one-hour window through the existing remote command', () => { mount(); fireEvent.click(screen.getByRole('button', { name: 'Open connection' })); expect(send).toHaveBeenCalledWith('session_command', { name: 'remote', arg: '60m' }, expect.any(Function)); expect(screen.getByRole('button', { name: 'Open connection' })).toBeDisabled(); });
test('setting hours and minutes directly, then choosing a preset, both drive the open command', () => {
  mount();
  const hours = screen.getByRole('spinbutton', { name: 'Open hours' });
  const minutes = screen.getByRole('spinbutton', { name: 'Open minutes' });
  fireEvent.change(hours, { target: { value: '1' } }); fireEvent.blur(hours);
  fireEvent.change(minutes, { target: { value: '30' } }); fireEvent.blur(minutes);
  fireEvent.click(screen.getByRole('button', { name: 'Open connection' }));
  expect(send.mock.calls[0][1]).toEqual({ name: 'remote', arg: '90m' });
  act(() => send.mock.calls[0][2](false, 'Try again'));
  chooseOption(screen.getByRole('combobox', { name: 'Open duration' }), '120');
  expect(hours).toHaveValue('2');
  expect(minutes).toHaveValue('00');
  fireEvent.click(screen.getByRole('button', { name: 'Open connection' }));
  expect(send.mock.calls[1][1]).toEqual({ name: 'remote', arg: '120m' });
});
test('any refusal on open is shown, never swallowed, and the chosen duration survives it', () => {
  mount();
  const hours = screen.getByRole('spinbutton', { name: 'Open hours' });
  const minutes = screen.getByRole('spinbutton', { name: 'Open minutes' });
  fireEvent.change(hours, { target: { value: '0' } }); fireEvent.blur(hours);
  fireEvent.change(minutes, { target: { value: '45' } }); fireEvent.blur(minutes);
  fireEvent.click(screen.getByRole('button', { name: 'Open connection' }));
  expect(send.mock.calls[0][1]).toEqual({ name: 'remote', arg: '45m' });
  act(() => send.mock.calls[0][2](false, 'Relay is unavailable'));
  expect(screen.getByRole('alert')).toHaveTextContent('Relay is unavailable');
  expect(hours).toHaveValue('0');
  expect(minutes).toHaveValue('45');
  expect(screen.getByRole('button', { name: 'Open connection' })).toBeEnabled();
});
test('waiting shows the pairing payload and closes only via remote off', () => { useLive.setState({ pairing: { url: 'https://pair.example.invalid/one', passcode: '123456' } }); mount(); expect(screen.getByText('123456')).toBeVisible(); fireEvent.click(screen.getByRole('button', { name: 'Close pairing window' })); expect(send.mock.calls[0][1]).toEqual({ name: 'remote', arg: 'off' }); act(() => send.mock.calls[0][2](false, 'Cannot close yet')); expect(screen.getByText('123456')).toBeVisible(); expect(screen.getByRole('alert')).toHaveTextContent('Cannot close yet'); });
test('connected state hides a stale pairing payload and supports extend/disconnect', () => {
  state({ state: 'connected', capability: 'display', remaining_s: 3600 });
  useLive.setState({ pairing: { url: 'https://pair.example.invalid/stale', passcode: '123456' } });
  mount();
  expect(screen.queryByText('123456')).toBeNull();
  expect(screen.getByText('Your phone is connected')).toBeVisible();
  const hours = screen.getByRole('spinbutton', { name: 'Extend hours' });
  const minutes = screen.getByRole('spinbutton', { name: 'Extend minutes' });
  fireEvent.change(hours, { target: { value: '1' } }); fireEvent.blur(hours);
  fireEvent.change(minutes, { target: { value: '30' } }); fireEvent.blur(minutes);
  fireEvent.click(screen.getByRole('button', { name: 'Extend' }));
  expect(send.mock.calls[0][1]).toEqual({ name: 'remote', arg: 'extend 90m' });
  act(() => send.mock.calls[0][2](true, ''));
  const pageDisconnect = screen.getByRole('button', { name: 'Disconnect' });
  fireEvent.click(pageDisconnect);
  // the dialog asks first; cancel changes nothing
  const dialog = within(screen.getByRole('dialog'));
  expect(send).toHaveBeenCalledTimes(1);
  expect(dialog.getByRole('button', { name: 'Disconnect' })).toBeDisabled();
  fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
  expect(send).toHaveBeenCalledTimes(1);
  fireEvent.click(pageDisconnect);
  const again = within(screen.getByRole('dialog'));
  fireEvent.change(again.getByRole('textbox'), { target: { value: 'confirm' } });
  fireEvent.click(again.getByRole('button', { name: 'Disconnect' }));
  expect(send.mock.calls[1][0]).toBe('remote_disconnect');
  expect(send.mock.calls[1][1]).toEqual({});
});
test('a dropped connection keeps its extend draft and identifies audio-only mode', () => {
  state({ state: 'connected', capability: 'audio_only', remaining_s: 3000 });
  mount();
  const minutes = screen.getByRole('spinbutton', { name: 'Extend minutes' });
  fireEvent.change(minutes, { target: { value: '45' } }); fireEvent.blur(minutes);
  act(() => state({ state: 'dropped', capability: 'audio_only', remaining_s: 2900 }));
  expect(screen.getByRole('spinbutton', { name: 'Extend minutes' })).toHaveValue('45');
  expect(screen.getByText(/Waiting for the phone/)).toBeVisible();
  expect(screen.getByText(/Audio-only connection/)).toBeVisible();
  expect(screen.getByText('Observed on this page')).toBeVisible();
});
test('burned windows hide stale codes and explain that a fresh window is needed', () => { state({ state: 'burned' }); useLive.setState({ pairing: { url: 'https://pair.example.invalid/stale', passcode: '123456' } }); mount(); expect(screen.queryByText('123456')).toBeNull(); expect(screen.getByText(/too many incorrect codes/)).toBeVisible(); expect(screen.getByRole('button', { name: 'Open connection' })).toBeEnabled(); });
test('relay degradation remains visible alongside the current state', () => { state({ relay_health: { state: 'degraded', reason: 'Connection interrupted' } }); mount(); expect(screen.getByText(/Relay connection needs attention/)).toHaveTextContent('Connection interrupted'); });
test('missing command capability disables remote controls with an explanation', () => { useWiredStore.setState({ acts: new Set() }); mount(); expect(screen.getByRole('button', { name: 'Open connection' })).toBeDisabled(); expect(screen.getByText('Remote controls are unavailable on this server.')).toBeVisible(); });
test('an unreported session does not claim there is no connected phone', () => { useWiredStore.setState({ slices: new Set() }); mount(); expect(screen.getByText(/remote connections — not wired/)).toBeVisible(); expect(screen.queryByText('No phone connected')).toBeNull(); });

const statusServed = () => useWiredStore.setState({ queries: new Set(['account.status']) });
test('signed out: the whole panel is disabled except the explicit sign-in doors', () => {
  accountState = signedOut();
  statusServed();
  mount();
  const region = remoteRegion();
  expect(region.getByText('Remote access needs you signed in to Ginu')).toBeVisible();
  const buttons = region.getAllByRole('button');
  expect(buttons.map((button) => button.textContent))
    .toEqual(['Continue with Google', 'Continue with Apple', 'Continue with GitHub']);
  buttons.forEach((button) => expect(button).toBeEnabled());
  expect(region.queryByRole('spinbutton')).toBeNull();
  expect(region.queryByRole('combobox')).toBeNull();
  fireEvent.click(region.getByRole('button', { name: 'Continue with GitHub' }));
  expect(accountState.signIn).toHaveBeenCalledWith('github');
  expect(send).not.toHaveBeenCalled();
});
// A boot fault left account.* unserved; the page read that as
// signed out and the gate locked an already-enrolled Mac out of remote
// access. Remote access rides the saved relay credential, and Open shows
// any refusal itself — so a gate that can offer no way in is no gate.
test('sign-in unavailable here: the remote controls stay, nothing is gated', () => {
  accountState = signedOut({ canSignIn: false });
  statusServed();
  mount();
  const region = remoteRegion();
  expect(region.queryByText('Remote access needs you signed in to Ginu')).toBeNull();
  expect(region.getByRole('button', { name: 'Open connection' })).toBeEnabled();
});
test('account.status unserved: not read as signed out, controls stay', () => {
  accountState = signedOut();
  mount();
  expect(screen.queryByText('Remote access needs you signed in to Ginu')).toBeNull();
  expect(screen.getByRole('button', { name: 'Open connection' })).toBeEnabled();
});
test('an open pairing window shows its code even when signed out', () => {
  accountState = signedOut();
  statusServed();
  useLive.setState({ pairing: { url: 'https://pair.example.invalid/one', passcode: '123456' } });
  mount();
  expect(screen.getByText('123456')).toBeVisible();
  expect(screen.queryByText('Remote access needs you signed in to Ginu')).toBeNull();
});
test('a refused sign-in itself is shown in the gate, not swallowed', () => {
  accountState = signedOut({ error: 'Could not start sign-in. Try again.' });
  statusServed();
  mount();
  expect(remoteRegion().getByRole('alert')).toHaveTextContent('Could not start sign-in. Try again.');
});
test('unreachable (signed in, doors unreadable) is treated as signed in for remote access', () => {
  accountState = signedIn({ view: { kind: 'unreachable' } });
  mount();
  expect(screen.getByRole('button', { name: 'Open connection' })).toBeEnabled();
  expect(screen.queryByText('Remote access needs you signed in to Ginu')).toBeNull();
});

test('validating a saved machine does not contact a server', () => { mount(); fireEvent.click(screen.getByRole('button', { name: 'Add machine' })); expect(screen.getByRole('alert')).toHaveTextContent('Enter a name'); fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Dev' } }); fireEvent.change(screen.getByRole('textbox', { name: 'Server address' }), { target: { value: 'javascript:alert(1)' } }); fireEvent.click(screen.getByRole('button', { name: 'Add machine' })); expect(screen.getByRole('alert')).toHaveTextContent('HTTP or HTTPS'); expect(send).not.toHaveBeenCalled(); expect(useView.getState().machines).toHaveLength(1); });
test('adding a machine keeps the current connection and preserves full labels and addresses', () => { mount(); fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Second Studio' } }); fireEvent.change(screen.getByRole('textbox', { name: 'Server address' }), { target: { value: 'https://second.example.invalid/' } }); fireEvent.click(screen.getByRole('button', { name: 'Add machine' })); expect(screen.getByText('https://second.example.invalid')).toBeVisible(); expect(useView.getState().activeMachine).toBe(''); expect(send).not.toHaveBeenCalled(); });
test('switching and removing distinguish two machines with the same display name', () => { const reload = vi.spyOn(location, 'reload').mockImplementation(() => {}); const other = { ...machine, id: 'machine-b', url: 'https://other.example.invalid' }; useView.setState({ machines: [machine, other] }); mount(); fireEvent.click(screen.getByRole('button', { name: `Switch to Studio at ${other.url}` })); expect(useView.getState().activeMachine).toBe('machine-b'); expect(reload).toHaveBeenCalledOnce(); fireEvent.click(screen.getByRole('button', { name: `Remove Studio at ${machine.url}` })); expect(screen.queryByText(machine.url)).toBeNull(); expect(screen.getByText(other.url)).toBeVisible(); expect(useView.getState().activeMachine).toBe('machine-b'); });
test('removing the selected machine explicitly reconnects to the default', () => { const reload = vi.spyOn(location, 'reload').mockImplementation(() => {}); useView.setState({ activeMachine: machine.id }); mount(); const group = within(screen.getByRole('group', { name: `Studio — ${machine.url}` })); expect(group.getByRole('button')).toHaveTextContent('Remove and use default'); fireEvent.click(group.getByRole('button')); expect(useView.getState().activeMachine).toBe(''); expect(reload).toHaveBeenCalledOnce(); });
test('missing saved bindings are explained and never silently switched', () => { useView.setState({ activeMachine: 'missing-id' }); mount(); expect(screen.getByRole('alert')).toHaveTextContent('will not switch hosts by itself'); expect(useView.getState().activeMachine).toBe('missing-id'); });
test('help describes pairing and desktop-only saved-machine management', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'about Connections' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('Open connection');
  expect(screen.getByRole('dialog')).toHaveTextContent('On a computer, Saved machines');
  expect(panelDetail('connections', 'settings')).toContain('Close pairing window');
  expect(panelDetail('connections', 'settings')).toContain('on a computer only');
});

// The Mac's Disconnect went out as `session_command remote off`,
// which runs the whole teardown on the socket's reader thread, and nothing
// reached the backend. The phone's door is the `remote_disconnect` act.
const confirmDisconnect = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.change(dialog.getByRole('textbox'), { target: { value: 'confirm' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Disconnect' }));
};
test('Disconnect in the dropped state sends the phone\'s remote_disconnect act', () => {
  state({ state: 'dropped', capability: 'display', remaining_s: 800 });
  mount();
  confirmDisconnect();
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.calls[0][0]).toBe('remote_disconnect');
  expect(send.mock.calls[0][1]).toEqual({});
});
test('a backend without remote_disconnect falls back to the remote off command', () => {
  useWiredStore.setState({ acts: new Set(['session_command']) });
  state({ state: 'dropped', capability: 'display', remaining_s: 800 });
  mount();
  confirmDisconnect();
  expect(send.mock.calls[0][0]).toBe('session_command');
  expect(send.mock.calls[0][1]).toEqual({ name: 'remote', arg: 'off' });
});
test('a Disconnect that finds another action in flight says so instead of hanging', async () => {
  state({ state: 'connected', capability: 'display', remaining_s: 800 });
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.submit(screen.getByRole('button', { name: 'Extend' }).closest('form')!); // Extend now awaits its ack
  expect(send).toHaveBeenCalledTimes(1);
  fireEvent.change(dialog.getByRole('textbox'), { target: { value: 'confirm' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Disconnect' }));
  expect(await dialog.findByRole('alert')).toHaveTextContent(/still in progress/);
  expect(dialog.getByRole('button', { name: 'Cancel' })).toBeEnabled();
  expect(send).toHaveBeenCalledTimes(1);
});
test('Enter in the confirm box never extends the session', () => {
  state({ state: 'connected', capability: 'display', remaining_s: 800 });
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.change(dialog.getByRole('textbox'), { target: { value: 'conf' } });
  fireEvent.submit(dialog.getByRole('textbox').closest('form')!);
  expect(send).not.toHaveBeenCalled();
});
test('a refused disconnect keeps the dialog open with the reason', async () => {
  state({ state: 'connected', capability: 'display', remaining_s: 800 });
  mount();
  confirmDisconnect();
  act(() => send.mock.calls[0][2](false, 'no remote session is open'));
  expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent('no remote session is open');
});
test('after an accepted disconnect the panel waits for off, and re-reads state if it never comes', () => {
  vi.useFakeTimers();
  try {
    state({ state: 'connected', capability: 'display', remaining_s: 800 });
    mount();
    confirmDisconnect();
    act(() => send.mock.calls[0][2](true, ''));
    expect(screen.getByText('Ending the connection…')).toBeVisible();
    expect(resync).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(6100); });
    expect(resync).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Ending the connection…')).toHaveAttribute('aria-hidden', 'true');
  } finally { vi.useRealTimers(); }
});
test('the pushed off replaces the panel and no re-read is needed', () => {
  vi.useFakeTimers();
  try {
    state({ state: 'connected', capability: 'display', remaining_s: 800 });
    mount();
    confirmDisconnect();
    act(() => send.mock.calls[0][2](true, ''));
    act(() => state({ state: 'off' }));
    expect(screen.getByText('No phone connected')).toBeVisible();
    act(() => { vi.advanceTimersByTime(10000); });
    expect(resync).not.toHaveBeenCalled();
  } finally { vi.useRealTimers(); }
});
