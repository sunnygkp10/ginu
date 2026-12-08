/**
 * The outage banner, desktop variant (the phone variant is
 * NoticeBanner.phone.test.tsx — `useIsDesktop` reads its query once at
 * import, so the two need separate files). Outage severity only; one
 * banner at a time; closing it closes the Attention card too, because both
 * send the same `notice_dismiss`.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { renderWithProviders as render } from '../testUtils';
import { connection } from '../connection/connection';
import { useNotices } from '../store/slices';
import { useStage } from './stage';
import { AttentionPanel } from './AttentionPanel';
import { NoticeBanner } from './NoticeBanner';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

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

const renderIt = () => render(<MemoryRouter><NoticeBanner /><AttentionPanel /></MemoryRouter>);

test('an outage notice shows as a one-line banner with its title', () => {
  set([live()]);
  renderIt();
  const banner = document.querySelector('[data-notice-banner]')!;
  expect(banner).toBeInTheDocument();
  expect(banner).toHaveTextContent('Phone connections are down');
  expect(banner.textContent).not.toContain('Desktop use is unaffected');
});

test('info and warning never make a banner', () => {
  set([live({ id: 'i', severity: 'info' }), live({ id: 'w', severity: 'warning' })]);
  renderIt();
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
});

test('no slice data (an old backend) renders nothing', () => {
  renderIt();
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
});

test('expired and dismissed outages are not shown', () => {
  set([live({ ends: '2020-06-01T00:00:00Z' })]);
  const { unmount } = renderIt();
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
  unmount();
  set([live()], ['relay']);
  renderIt();
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
});

test('with several live outages, one banner: the one ending last', () => {
  set([live({ id: 'a', title: 'Ends first', ends: '2098-01-01T00:00:00Z' }),
       live({ id: 'b', title: 'Ends last', ends: '2099-01-01T00:00:00Z' })]);
  renderIt();
  expect(document.querySelectorAll('[data-notice-banner]')).toHaveLength(1);
  expect(screen.getByText('Ends last', { selector: '[data-notice-banner] *' })).toBeInTheDocument();
});

test('details opens the Attention panel', () => {
  set([live()]);
  renderIt();
  expect(useStage.getState().panelOpen).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'details' }));
  expect(useStage.getState().panelOpen).toBe(true);
});

test('close sends notice_dismiss for that id', () => {
  set([live()]);
  renderIt();
  fireEvent.click(screen.getByRole('button', { name: 'close outage notice' }));
  expect(connection.act).toHaveBeenCalledWith('notice_dismiss', { id: 'relay' }, expect.any(Function));
});

test('dismissing from the panel card removes the banner, and the other way round', () => {
  set([live()]);
  useStage.getState().openPanel(false);
  renderIt();
  expect(document.querySelector('[data-notice-banner]')).toBeInTheDocument();
  expect(document.querySelector('[data-notice]')).toBeInTheDocument();
  // the engine answers a dismiss by republishing the slice with the id closed
  act(() => set([live()], ['relay']));
  expect(document.querySelector('[data-notice-banner]')).toBeNull();
  expect(document.querySelector('[data-notice]')).toBeNull();
});
