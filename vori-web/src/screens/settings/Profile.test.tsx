import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useProfile } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { ProfileGroup } from './Profile';
import { articleFor } from '../../help/help';
/** The detail an ⓘ panel no longer has room for lives in its guide article's
 *  `panel-<key>` section — what Ask Ginu and `taskctl help surface` read. */
const panelDetail = (key: string, slug: string) =>
  articleFor(slug)?.blocks.find((b) => b.id === `panel-${key}`)?.md ?? '';
const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = useProfile.getState().data;
const fields = [{ key: 'name', value: 'Alex', learned: 'told' }, { key: 'current_work', value: 'Build a voice assistant that remembers the context of each project.', learned: 'learned' }];
const mount = () => render(<MemoryRouter initialEntries={['/settings/profile']}><ProfileGroup /></MemoryRouter>);
const edit = () => { fireEvent.click(screen.getByRole('button', { name: 'Edit Name' })); return screen.getByRole('textbox', { name: 'Name value' }); };
beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(['profile']), acts: new Set(['profile_set', 'profile_delete']) }); useProfile.getState().apply({ fields }, -1); });
afterEach(() => useProfile.getState().apply(base, -1));
test('shows complete values under human labels, never the storage key, with their sources', () => {
  mount(); expect(screen.getByText(fields[1].value)).toBeVisible();
  expect(screen.getByRole('region', { name: 'Current work' })).toHaveTextContent('learned');
  expect(screen.queryByRole('heading', { name: 'current_work' })).toBeNull();
  expect(screen.getByRole('heading', { name: 'Current work' })).toBeVisible();
});
test('opening and blurring an edit sends nothing', () => { mount(); const input = edit(); fireEvent.change(input, { target: { value: 'Draft' } }); fireEvent.blur(input); expect(input).toHaveValue('Draft'); expect(send).not.toHaveBeenCalled(); });
test('Save sends the exact key and draft, stays pending, then closes on acknowledgment', async () => {
  mount(); fireEvent.change(edit(), { target: { value: 'Sam' } }); fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(send).toHaveBeenCalledWith('profile_set', { key: 'name', value: 'Sam' }, expect.any(Function));
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled(); expect(screen.getByRole('textbox')).toBeDisabled();
  act(() => { useProfile.getState().apply({ fields: [{ ...fields[0], value: 'Sam' }, fields[1]] }, -1); send.mock.calls[0][2](true, ''); });
  expect(screen.queryByRole('textbox')).toBeNull(); expect(screen.getByText('Sam')).toBeVisible();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Edit Name' })).toHaveFocus());
});
test('a server rejection preserves the draft and lets the person retry', () => {
  mount(); fireEvent.change(edit(), { target: { value: 'Keep this' } }); fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  act(() => send.mock.calls[0][2](false, 'Vault is read-only'));
  expect(screen.getByRole('alert')).toHaveTextContent('Vault is read-only'); expect(screen.getByRole('textbox')).toHaveValue('Keep this');
  fireEvent.click(screen.getByRole('button', { name: 'Save' })); expect(send).toHaveBeenCalledTimes(2);
});
test('gives a useful fallback if a rejected save has no reason', () => {
  mount(); edit(); fireEvent.click(screen.getByRole('button', { name: 'Save' })); act(() => send.mock.calls[0][2](false, ''));
  expect(screen.getByRole('alert')).toHaveTextContent('Your draft is still here');
});
test.each(['Escape', 'Cancel'])('%s discards the draft without a write', async (action) => {
  mount(); const input = edit(); fireEvent.change(input, { target: { value: 'Discard this' } });
  if (action === 'Escape') fireEvent.keyDown(input, { key: 'Escape' }); else fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(screen.queryByRole('textbox')).toBeNull(); expect(screen.getByText('Alex')).toBeVisible(); expect(send).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Edit Name' })).toHaveFocus());
});
test('broadcasts and field reordering leave the active draft attached to its original key', () => {
  mount(); fireEvent.change(edit(), { target: { value: 'Unfinished' } });
  act(() => useProfile.getState().apply({ fields: [fields[1], { ...fields[0], value: 'Changed elsewhere' }] }, -1));
  expect(screen.getByRole('textbox', { name: 'Name value' })).toHaveValue('Unfinished');
  fireEvent.click(screen.getByRole('button', { name: 'Save' })); expect(send.mock.calls[0][1]).toEqual({ key: 'name', value: 'Unfinished' });
});
test('Delete sends only the chosen field key and waits before removing the field', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Delete Name' }));
  expect(send).toHaveBeenCalledWith('profile_delete', { key: 'name' }, expect.any(Function));
  expect(screen.getByText('Alex')).toBeVisible(); expect(within(screen.getByRole('region', { name: 'Name' })).getByRole('button', { name: 'Edit Name' })).toBeDisabled();
  act(() => { useProfile.getState().apply({ fields: [fields[1]] }, -1); send.mock.calls[0][2](true, ''); });
  expect(screen.queryByText('Alex')).toBeNull(); expect(screen.getByText(fields[1].value)).toBeVisible();
});
test('a refused deletion leaves the field and displays the reason', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Delete Name' })); act(() => send.mock.calls[0][2](false, 'Could not write profile'));
  expect(screen.getByText('Alex')).toBeVisible(); expect(screen.getByRole('alert')).toHaveTextContent('Could not write profile');
  expect(screen.getByRole('button', { name: 'Delete Name' })).toBeEnabled();
});
test.each(['profile_set', 'profile_delete'])('respects missing %s capability independently', (missing) => {
  useWiredStore.setState({ acts: new Set(['profile_set', 'profile_delete'].filter((name) => name !== missing)) }); mount();
  expect(screen.getByRole('button', { name: missing === 'profile_set' ? 'Edit Name' : 'Delete Name' })).toBeDisabled();
  expect(screen.getByRole('button', { name: missing === 'profile_set' ? 'Delete Name' : 'Edit Name' })).toBeEnabled();
  expect(screen.getByText(/unavailable on this server/)).toBeVisible();
});
test('empty and old payloads show an explicit empty profile', () => { const data = { fields: [] }; Reflect.deleteProperty(data, 'fields'); useProfile.getState().apply(data, -1); mount(); expect(screen.getByRole('status')).toHaveTextContent('Nothing learned yet'); });
test('unavailable profile never exposes stale fields', () => { useWiredStore.setState({ slices: new Set() }); mount(); expect(screen.getByText(/profile — not wired/)).toBeVisible(); expect(screen.queryByText('Alex')).toBeNull(); });
test('usage has labelled bars, a text equivalent and session details', () => {
  const started = new Date(); started.setHours(12, 0, 0, 0);
  useProfile.getState().apply({ fields, usage: [{ session: 'today', started_ms: started.getTime(), ended_ms: started.getTime() + 90 * 60_000, turns: 4 }] }, -1);
  mount();
  expect(screen.getByRole('list', { name: 'Daily usage for the last 30 days' })).toBeVisible();
  expect(screen.getAllByRole('listitem')).toHaveLength(30);
  expect(screen.getByRole('listitem', { name: /90 minutes/ })).toBeVisible();
  expect(screen.getByRole('heading', { name: 'Daily minutes' })).toBeVisible();
  expect(screen.getByRole('table', { name: 'Sessions from the last 30 days' })).toHaveTextContent('1 hr 30 min');
  expect(screen.getByRole('table', { name: 'Sessions from the last 30 days' })).toHaveTextContent('4');
});
test.each([undefined, []])('missing or empty usage renders a safe empty state', (usage) => {
  useProfile.getState().apply({ fields, usage }, -1); mount();
  expect(screen.getByText('No usage recorded yet')).toBeVisible();
  expect(document.body).not.toHaveTextContent('NaN');
});
test('opening Profile arms nothing and has no statistics switch of its own', () => {
  useWiredStore.setState({ ready: true, slices: new Set(['profile', 'settings']), acts: new Set(['profile_set', 'profile_delete', 'set_statistics', 'onboarding_reporting']) });
  mount();
  expect(send).not.toHaveBeenCalledWith('set_statistics', expect.anything());
  expect(send).not.toHaveBeenCalledWith('onboarding_reporting', expect.anything());
  expect(screen.queryByRole('switch', { name: 'Usage statistics' })).toBeNull();
});
test('help explains the account row and local usage', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'about Profile' }));
  const help = screen.getByRole('dialog');
  expect(help).toHaveTextContent('from this computer only');
  expect(help).toHaveTextContent('Sign-in');
  expect(panelDetail('profile', 'settings')).toContain('Continue with Google');
});

/** §2.8's enforcement clause, verbatim: "the iOS bundle is the same web
 *  bundle, so the sign-in row, the email-sign-in form and the delete-account
 *  control are all gated on the same platform predicate, and a test asserts
 *  that the iOS build's rendered Settings tree contains none of them."
 *
 *  So this renders the real tree, not the row in isolation: a row that gates
 *  itself correctly while something else mounts it anyway is exactly the
 *  failure the design is guarding against. */
const ALL_ACCOUNT_ACTS = [
  'profile_set', 'profile_delete', 'account.sign_in', 'account.sign_out',
  'account.delete', 'account.email_start', 'account.email_verify',
];

afterEach(() => { delete (window as unknown as Record<string, unknown>).__voriNative; });

test('§2.8: the iOS shell renders no sign-in row, no email field and no deletion control', () => {
  (window as unknown as Record<string, unknown>).__voriNative = {};
  useWiredStore.setState({ acts: new Set(ALL_ACCOUNT_ACTS) });
  mount();

  expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Delete account' })).toBeNull();
  expect(screen.queryByRole('heading', { name: 'Sign-in' })).toBeNull();
  expect(document.querySelector('input[type="email"]')).toBeNull();
  expect(document.querySelector('input[autocomplete="one-time-code"]')).toBeNull();
  // The gate is the sign-in section, not the screen: everything else is
  // still there, which is what keeps this from passing on a blank page.
  expect(screen.getByText(fields[1].value)).toBeVisible();
  expect(screen.getByRole('button', { name: 'about Profile' })).toBeVisible();
});

test('§2.8: the same tree without the shell marker keeps the row — the gate is the marker', () => {
  useWiredStore.setState({ acts: new Set(ALL_ACCOUNT_ACTS) });
  mount();
  expect(screen.getByRole('heading', { name: 'Sign-in' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Continue with Google' })).toBeVisible();
});

/** Profile brief P1: the session table pages ten rows at a time, newest
 *  page first, and states the true total rather than rendering it. */
function manySessions(count: number) {
  const base = new Date(); base.setHours(9, 0, 0, 0);
  return Array.from({ length: count }, (_, i) => ({
    session: `s${i}`, started_ms: base.getTime() - i * 3_600_000, ended_ms: base.getTime() - i * 3_600_000 + (i + 1) * 60_000, turns: i,
  }));
}

test('sessions render ten at a time, newest first, and page with Newer / Older', () => {
  useProfile.getState().apply({ fields, usage: manySessions(23) }, -1);
  mount();
  const table = () => within(screen.getByRole('table', { name: 'Sessions from the last 30 days' }));
  expect(table().getAllByRole('row')).toHaveLength(11);          // header + 10
  expect(screen.getByText('23 sessions in the last 30 days')).toBeVisible();
  expect(screen.getByText('1–10 of 23')).toBeVisible();
  expect(table().getAllByRole('row')[1]).toHaveTextContent('1 min');   // the newest session
  expect(screen.getByRole('button', { name: 'Newer' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Older' }));
  expect(screen.getByText('11–20 of 23')).toBeVisible();
  expect(table().getAllByRole('row')[1]).toHaveTextContent('11 min');
  fireEvent.click(screen.getByRole('button', { name: 'Older' }));
  expect(screen.getByText('21–23 of 23')).toBeVisible();
  expect(table().getAllByRole('row')).toHaveLength(4);
  expect(screen.getByRole('button', { name: 'Older' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Newer' }));
  expect(screen.getByText('11–20 of 23')).toBeVisible();
});

test('ten or fewer sessions show no paging controls', () => {
  useProfile.getState().apply({ fields, usage: manySessions(4) }, -1);
  mount();
  expect(screen.queryByRole('navigation', { name: 'Session pages' })).toBeNull();
  expect(screen.getByText('4 sessions in the last 30 days')).toBeVisible();
});

test('sessions older than the window leave a deliberate empty state, not a bare table', () => {
  const old = Date.now() - 40 * 86_400_000;
  useProfile.getState().apply({ fields, usage: [{ session: 'old', started_ms: old, ended_ms: old + 60_000, turns: 2 }] }, -1);
  mount();
  expect(screen.getByText('No sessions in the last 30 days')).toBeVisible();
  expect(screen.queryByRole('table')).toBeNull();
});

test('an unknown storage key is humanised rather than shown raw', () => {
  useProfile.getState().apply({ fields: [{ key: 'preferred_editor', value: 'Warp', learned: 'told' }] }, -1);
  mount();
  expect(screen.getByRole('heading', { name: 'Preferred editor' })).toBeVisible();
  expect(document.body).not.toHaveTextContent('preferred_editor');
});
test('Ask me by voice sends the chosen mode and shows the current one pressed', () => {
  useWiredStore.setState({ acts: new Set(['profile_set', 'profile_delete', 'profile_ask_set']) });
  act(() => { useProfile.getState().apply({ fields, ask: { mode: 'later', deferred_until: 1 } }, -1); });
  mount();
  expect(screen.getByRole('button', { name: 'Not now' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'Never' }));
  expect(send).toHaveBeenCalledWith('profile_ask_set', { mode: 'never' }, expect.any(Function));
});
test('Ask me by voice is absent when the server cannot take it', () => {
  mount();
  expect(screen.queryByRole('button', { name: 'On' })).toBeNull();
});
