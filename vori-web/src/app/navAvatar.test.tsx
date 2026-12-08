/** Profile brief P4: the avatar in the rail's footer is a real link to the
 *  profile — keyboard reachable and announced — and the live/offline dot
 *  rides on it rather than becoming a control of its own. */
import { screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { NavRail } from './nav';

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
});

test('the footer avatar is a link to /settings/profile that keeps the status dot', () => {
  render(<MemoryRouter initialEntries={['/home']}><NavRail /></MemoryRouter>);
  const link = screen.getByRole('link', { name: 'Open your profile' });
  expect(link).toHaveAttribute('href', '/settings/profile');
  expect(link).not.toHaveAttribute('tabindex', '-1');
  expect(within(link).getByRole('presentation', { hidden: true })).toBeTruthy();   // the avatar image
  expect(link.querySelectorAll('span').length).toBeGreaterThan(0);                  // the status dot rides on it
  expect(screen.queryByRole('button', { name: /profile/i })).toBeNull();            // the dot is not a second control
});
