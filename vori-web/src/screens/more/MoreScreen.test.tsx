/** Mobile nav v2 C6: the More tab. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { ACCOUNT_STATUS } from '../../account/account';
import { queryClient } from '../../connection/query';
import { RemoteEndContext } from '../../remote/endContext';
import { useLive } from '../../store/live';
import { useProfile, useUpdates } from '../../store/slices';
import { useWiredStore } from '../../store/wired';

const query = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: { query: (...a: unknown[]) => query(...a), act: vi.fn(), command: vi.fn() },
}));
const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

const { MoreScreen } = await import('./MoreScreen');

type Settable = { setState: (p: Record<string, unknown>) => void };
const set = (s: unknown, patch: Record<string, unknown>) => (s as Settable).setState(patch);

beforeEach(() => {
  mode.desktop = false;
  queryClient.clear();
  query.mockReset().mockResolvedValue({ signed_in: true, reachable: true, doors: [{ door: 'google', email: 'a@b.co' }] });
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, ['feedback_excerpt', 'feedback_submit'], [], undefined, [ACCOUNT_STATUS]);
  set(useProfile, { version: 1, data: { fields: [{ key: 'name', value: 'Robin', learned: '' }], usage: [] } });
  set(useUpdates, { version: -1 });
});
afterEach(() => {
  set(useProfile, { version: -1 });
  set(useUpdates, { version: -1 });
  delete (window as unknown as Record<string, unknown>).__voriNative;
});

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }
function tab(end: (() => void) | null = null) {
  return render(
    <RemoteEndContext.Provider value={end}>
      <MemoryRouter initialEntries={['/more']}>
        <Routes>
          <Route path="/more" element={<MoreScreen />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </RemoteEndContext.Provider>,
  );
}

test('the rows, in order, with their hrefs', async () => {
  tab();
  await screen.findByText(/signed in · google/);
  const links = screen.getAllByRole('link').map((a) => a.getAttribute('href'));
  expect(links).toEqual(['/settings/profile', '/help', '/settings']);
  expect(screen.getByText('Robin')).toBeTruthy();
  expect(screen.getByRole('button', { name: /Send feedback/ })).toBeTruthy();
  expect(screen.getByRole('button', { name: /Report a bug/ })).toBeTruthy();
  expect(screen.getByText(/switch or resync/)).toBeTruthy();
  const order = [...document.querySelectorAll('[data-more-tab] h2')].map((h) => h.textContent);
  expect(order).toEqual(['This session', 'Help']);
});

test('signed out says so', async () => {
  query.mockResolvedValue({ signed_in: false, reachable: true, doors: [] });
  tab();
  await screen.findByText('not signed in');
});

test('name and sub-line are placeholders until they have arrived, never a guess', async () => {
  set(useProfile, { version: -1 });
  query.mockReturnValue(new Promise(() => {}));
  tab();
  expect(screen.getByRole('status', { name: 'Loading name' })).toBeTruthy();
  expect(await screen.findByRole('status', { name: 'Loading account' })).toBeTruthy();
  expect(screen.queryByText('not signed in')).toBeNull();
});

test('Remote session is absent without a remote end', async () => {
  tab(null);
  await screen.findByText(/signed in/);
  expect(screen.queryByText('Remote session')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Disconnect' })).toBeNull();
});

test('with a remote end: the row shows, and Disconnect needs `confirm` typed before it ends anything', async () => {
  const end = vi.fn();
  tab(end);
  expect(screen.getByText('Remote session')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
  expect(end).not.toHaveBeenCalled();
  expect(screen.getByRole('dialog', { name: 'disconnect the remote session' })).toBeTruthy();
  const buttons = screen.getAllByRole('button', { name: 'Disconnect' });
  const go = buttons[buttons.length - 1];
  expect(go).toBeDisabled();
  fireEvent.click(go);
  expect(end).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'confirm' } });
  expect(go).not.toBeDisabled();
  fireEvent.click(go);
  expect(end).toHaveBeenCalledTimes(1);
});

test('the iOS shell: name and avatar only, no sign-in sub-line, and the row still links', async () => {
  (window as unknown as Record<string, unknown>).__voriNative = {};
  tab();
  expect(screen.getByText('Robin')).toBeTruthy();
  await act(async () => {});   // let the account answer land, so its absence is real
  expect(screen.queryByText(/signed in/)).toBeNull();
  expect(screen.queryByText('not signed in')).toBeNull();
  expect(screen.getAllByRole('link')[0]).toHaveAttribute('href', '/settings/profile');
});

test('the Settings row carries an update pill only when one is waiting', async () => {
  tab();
  await screen.findByText(/signed in/);
  expect(screen.queryByText('update')).toBeNull();
  set(useUpdates, { version: 1, data: { available: true, latest: '0.9.0', dismissed: '' } });
  await screen.findByText('update');
});

test('desktop: /profile redirects to /settings/profile', () => {
  mode.desktop = true;
  render(
    <MemoryRouter initialEntries={['/more']}>
      <Routes>
        <Route path="/more" element={<MoreScreen />} />
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );
  expect(screen.getByTestId('at')).toHaveTextContent('/settings/profile');
});
