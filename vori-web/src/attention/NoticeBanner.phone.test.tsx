/**
 * The outage banner, phone variant: title only on one truncated line, the
 * whole line a tap target that opens the Attention panel, ✕ dismisses. No
 * "details" button, no severity word.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { useNotices } from '../store/slices';
import { useStage } from './stage';

// below md: `useIsDesktop` reads this once at import, so stub it first
window.matchMedia = ((query: string) => ({
  matches: false, media: query, onchange: null,
  addEventListener: () => {}, removeEventListener: () => {},
  addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const { renderWithProviders: render } = await import('../testUtils');
const { connection } = await import('../connection/connection');
const { NoticeBanner } = await import('./NoticeBanner');

const live = (over: Record<string, unknown> = {}) => ({
  id: 'relay', severity: 'outage', title: 'Phone connections are down',
  body: 'Desktop use is unaffected.', starts: '2020-01-01T00:00:00Z',
  ends: '2099-01-01T00:00:00Z', ...over,
});
const set = (items: unknown[], dismissed: string[] = []) =>
  useNotices.getState().apply({ items: items as never, dismissed, checked_at: null }, 2);

beforeEach(() => {
  vi.clearAllMocks();
  set([]);
  useStage.getState().closePanel(false);
});

test('title only, on one truncated line, no details button', () => {
  set([live()]);
  render(<MemoryRouter><NoticeBanner /></MemoryRouter>);
  const banner = document.querySelector('[data-notice-banner]')!;
  expect(banner).toHaveTextContent('Phone connections are down');
  expect(screen.queryByRole('button', { name: 'details' })).toBeNull();
  expect(banner.querySelector('.truncate')).not.toBeNull();
});

test('tapping the title opens the Attention panel', () => {
  set([live()]);
  render(<MemoryRouter><NoticeBanner /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: /Phone connections are down/ }));
  expect(useStage.getState().panelOpen).toBe(true);
});

test('✕ dismisses, and is a real 44px phone target', () => {
  set([live()]);
  render(<MemoryRouter><NoticeBanner /></MemoryRouter>);
  const close = screen.getByRole('button', { name: 'close outage notice' });
  expect(close.className).toContain('h-11');
  fireEvent.click(close);
  expect(connection.act).toHaveBeenCalledWith('notice_dismiss', { id: 'relay' }, expect.any(Function));
});

test('warning and info never show a banner on a phone either', () => {
  set([live({ severity: 'warning' }), live({ id: 'i', severity: 'info' })]);
  render(<MemoryRouter><NoticeBanner /></MemoryRouter>);
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
});
