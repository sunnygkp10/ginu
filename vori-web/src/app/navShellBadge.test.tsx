/** The Shell entry in the rail carries a faint count of running shells, drawn
 *  as the Agents running-count badge is. Stopped and lost shells are not counted. */
import { act, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { ShellRow } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { useShells } from '../store/slices';
import { NavRail } from './nav';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));

const base = useShells.getState().data;
const row = (id: string, rest: Partial<ShellRow> = {}): ShellRow => ({
  id, name: id, group: '', cwd: '/w', cmd: 'zsh', status: 'running', attached_by: [], activity_at: 1, last_input_at: 0, sort_key: 0, ...rest,
} as ShellRow);
const seed = (shells: ShellRow[], v = 1) => useShells.getState().apply({ shells, groups: [], tmux: { present: true, version: '3.5', hint: '' } }, v);
const shellItem = () => screen.getAllByRole('link').find((a) => a.getAttribute('href') === '/shell')!;

beforeEach(() => {
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null, addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});
afterEach(() => { useShells.getState().apply(base, -1); });

const show = () => render(<MemoryRouter initialEntries={['/']}><NavRail /></MemoryRouter>);

test('counts only running shells on the Shell rail entry', () => {
  seed([row('a'), row('b'), row('c', { status: 'dead', state: 'stopped' }), row('d', { status: 'dead', state: 'lost' })], 1);
  show();
  expect(within(shellItem()).getByText('2')).toBeVisible();
});

test('shows no badge with no running shells, and follows the list as it changes', () => {
  seed([row('c', { status: 'dead', state: 'stopped' })], 1);
  show();
  expect(within(shellItem()).queryByText(/^\d+$/)).toBeNull();
  act(() => seed([row('c', { status: 'dead', state: 'stopped' }), row('e')], 2));
  expect(within(shellItem()).getByText('1')).toBeVisible();
});
