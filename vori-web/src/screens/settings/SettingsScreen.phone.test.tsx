/** Mobile nav v2 E1: /settings on a phone is the full list, in three groups. */
import { screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useUpdates } from '../../store/slices';

vi.mock('../../connection/connection', () => ({
  connection: { query: vi.fn(), act: vi.fn(), command: vi.fn() },
}));
const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

const { SettingsScreen } = await import('./SettingsScreen');

type Settable = { setState: (p: Record<string, unknown>) => void };
const set = (s: unknown, patch: Record<string, unknown>) => (s as Settable).setState(patch);

beforeEach(() => { mode.desktop = false; set(useUpdates, { version: -1 }); });
afterEach(() => set(useUpdates, { version: -1 }));

function page() {
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <Routes>
        <Route path="/settings" element={<SettingsScreen />} />
        <Route path="/settings/:group" element={<span data-testid="redirected" />} />
      </Routes>
    </MemoryRouter>,
  );
}
const hrefs = (group: string) => within(screen.getByRole('region', { name: group }))
  .getAllByRole('link').map((a) => a.getAttribute('href'));

test('three groups, every row with its href — and no Profile row, the More tab owns that door', () => {
  page();
  expect(document.querySelector('a[href="/settings/profile"]')).toBeNull();
  expect(hrefs('You')).toEqual(['/settings/appearance', '/settings/voice', '/settings/shortcuts']);
  expect(hrefs('Ginu')).toEqual([
    '/settings/permissions', '/settings/connections', '/settings/engine', '/settings/data', '/settings/updates',
  ]);
  expect(hrefs('Extensions')).toEqual([
    '/extensions', '/extensions/agents', '/extensions/skills', '/extensions/triggers', '/extensions/surfaces',
    '/extensions/integrations', '/extensions/workflows', '/extensions/vocabulary', '/extensions/settings',
  ]);
});

test('the machine, Help and feedback rows are not on this page', () => {
  page();
  expect(screen.queryByText(/^help$/i)).toBeNull();
  expect(screen.queryByText(/feedback/i)).toBeNull();
  expect(screen.queryByRole('button')).toBeNull();
});

test('Updates shows a loading skeleton until the slice arrives, then the ready version', () => {
  page();
  expect(screen.getByRole('status', { name: 'Checking for updates' })).toBeTruthy();
  expect(screen.queryByText(/ready/)).toBeNull();
  set(useUpdates, { version: 1, data: { available: true, latest: '0.4.3', dismissed: '' } });
  // zustand updates outside act are flushed on the next render pass
  page();
  expect(screen.getAllByText('0.4.3 ready').length).toBeGreaterThan(0);
});

test('desktop /settings still redirects to appearance', () => {
  mode.desktop = true;
  page();
  expect(screen.getByTestId('redirected')).toBeTruthy();
  expect(screen.queryByRole('region', { name: 'You' })).toBeNull();
});
