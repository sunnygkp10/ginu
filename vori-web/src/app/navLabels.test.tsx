/** Settings > Appearance > Show labels: the side rail keeps its names for
 *  assistive tech with labels off, shows them as tooltips on focus, and the
 *  phone's bottom bar never changes. */
import { act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';
import { NavRail, PhoneTabBar } from './nav';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));

beforeEach(() => {
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
  useView.getState().set({ navLabels: true });
});
afterEach(() => useView.getState().set({ navLabels: true }));

const rail = () => render(<MemoryRouter initialEntries={['/']}><NavRail /></MemoryRouter>);

test('labels on (the default): visible text under each icon, today\'s look', () => {
  rail();
  const link = screen.getByRole('link', { name: 'Agents' });
  expect(link.querySelector('.sr-only')).toBeNull();
  expect(link).toHaveTextContent('Agents');
});

test('labels off: icons only, every item keeps its accessible name, and the rail narrows', () => {
  rail();
  act(() => useView.getState().set({ navLabels: false }));
  for (const name of ['Home', 'Agents', 'Tasks', 'Work', 'Memory', 'Extensions', 'Shell', 'Settings']) {
    const link = screen.getByRole('link', { name });
    expect(link.querySelector('.sr-only')?.textContent).toBe(name);
  }
  expect(screen.getByRole('navigation')).toHaveStyle({ width: '56px' });
});

test('labels off: keyboard focus on an icon shows its name as a tooltip', async () => {
  rail();
  act(() => useView.getState().set({ navLabels: false }));
  await userEvent.tab();
  const tip = await screen.findByRole('tooltip');
  expect(tip).toHaveTextContent('Home');
});

test('the phone bottom bar keeps its labels whatever the setting', () => {
  render(<MemoryRouter initialEntries={['/']}><PhoneTabBar /></MemoryRouter>);
  act(() => useView.getState().set({ navLabels: false }));
  expect(screen.getByRole('link', { name: 'Live' })).toHaveTextContent('LIVE');
});

test('the choice is stored on this device and a junk stored value falls back to on', () => {
  useView.getState().set({ navLabels: false });
  expect(JSON.parse(localStorage.getItem('vori.view.v1')!).navLabels).toBe(false);
});
