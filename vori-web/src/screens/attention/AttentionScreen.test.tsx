/** Mobile nav v2 C5: the bell's panel is a page on a phone. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { AttentionPanel } from '../../attention/AttentionPanel';
import { Bell } from '../../attention/Bell';
import { useStage } from '../../attention/stage';
import { connection } from '../../connection/connection';
import { useAttention, usePermissions } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { AttentionScreen } from './AttentionScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

beforeEach(() => {
  vi.clearAllMocks();
  mode.desktop = false;
  usePermissions.getState().apply({ pending: [], standing_grants: [], server_grants: [], tool_grants: [], mode: '' }, 1);
  useAttention.getState().apply({
    queue: [], awaiting_answer: false, pending_consent: {},
    pacing: { gap_s: 0, nudge_gap_s: 0, unanswered: 0, muted: false, silent_until: 0 },
    items: [{ id: 'att_aaaaaaaaaaaa', action: 'Review the Ship the thing result', kind: 'review', why: '',
      ref: '', goal_kind: '', goal_id: '', source_kind: 'lane', source_id: 'r', parts: [], n_parts: 0,
      done_when: 'manual', due_at: 0, not_before: 0, facts: {}, state: 'open', raised_at: 100, seen_at: 0,
      closed_at: 0, closed_by: '', closed_note: '' }],
  } as never, 1);
  useWiredStore.getState().setFromHello({});
  useStage.setState({ panelOpen: false });
});
afterEach(() => window.history.replaceState(null, ''));

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }
function app(initial: string[] = ['/agents'], index = initial.length - 1) {
  return render(
    <MemoryRouter initialEntries={initial} initialIndex={index}>
      <Bell />
      <AttentionPanel />
      <Where />
      <Routes>
        <Route path="/attention" element={<AttentionScreen />} />
        <Route path="*" element={<span>elsewhere</span>} />
      </Routes>
    </MemoryRouter>,
  );
}
const bell = () => screen.getByRole('button', { name: /^attention/ });

test('phone: the bell lands on /attention with the panel body, and no overlay is left open', () => {
  app();
  fireEvent.click(bell());
  expect(screen.getByTestId('at')).toHaveTextContent('/attention');
  expect(screen.getByText('Review the Ship the thing result')).toBeTruthy();
  expect(useStage.getState().panelOpen).toBe(false);
  expect(document.querySelector('[data-attention-page]')).not.toBeNull();
});

test('phone: any other opener works too — it only has to set panelOpen', () => {
  app();
  act(() => { useStage.getState().openPanel(true); });
  expect(screen.getByTestId('at')).toHaveTextContent('/attention');
  expect(useStage.getState().panelOpen).toBe(false);
});

test('phone: on the page the bell is lit and a tap goes back to where it was', () => {
  window.history.replaceState({ idx: 1 }, '');
  app(['/agents', '/attention']);
  expect(bell()).toHaveAttribute('aria-expanded', 'true');
  fireEvent.click(bell());
  expect(screen.getByTestId('at')).toHaveTextContent('/agents');
});

test('phone: an item card acts through the wire, same as the overlay', () => {
  app(['/attention']);
  fireEvent.click(screen.getByRole('button', { name: 'Mark handled' }));
  expect(connection.act).toHaveBeenCalledWith('attention_resolve', { id: 'att_aaaaaaaaaaaa' }, expect.any(Function));
});

test('desktop: the bell still toggles the overlay and the path does not move', () => {
  mode.desktop = true;
  app();
  fireEvent.click(bell());
  expect(useStage.getState().panelOpen).toBe(true);
  expect(screen.getByTestId('at')).toHaveTextContent('/agents');
  fireEvent.click(bell());
  expect(useStage.getState().panelOpen).toBe(false);
});
