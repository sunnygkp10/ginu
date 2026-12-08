import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '../testUtils';
import { useSession } from '../store/slices';
import { InfoIcon } from '../infopanel/InfoIcon';
import { FirstRunOffer } from './EntryPoints';
import { useTour } from './store';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));
vi.mock('../scratchpad/MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div>{text}</div>,
}));

function slot(tour: Record<string, unknown> | undefined) {
  act(() => {
    useSession.getState().apply({ ...useSession.getState().data, tour } as never,
      (useSession.getState().version ?? 0) + 1);
  });
}
const tourArgs = () => mockAct.mock.calls.filter((c) => c[0] === 'session_command').map((c) => c[1].arg);

beforeEach(() => {
  mockAct.mockReset();
  // ack every act at once, as the server would
  mockAct.mockImplementation((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => { cb?.(true, ''); return 'r'; });
  useTour.setState({ run: null, ended: [], slot: null });
});

describe('the first-run offer card', () => {
  it('shows only while the server says the offer stands', () => {
    slot({ active: false, offer: false });
    const { rerender } = renderWithProviders(<FirstRunOffer />);
    expect(screen.queryByTestId('tour-offer')).toBeNull();
    slot({ active: false, offer: true });
    rerender(<FirstRunOffer />);
    expect(screen.getByTestId('tour-offer')).toBeTruthy();
  });

  it('Take a tour starts it through /tour; nothing starts without the click', () => {
    slot({ active: false, offer: true });
    renderWithProviders(<FirstRunOffer />);
    expect(tourArgs()).toEqual([]);
    fireEvent.click(screen.getByText('Take a tour'));
    expect(tourArgs()).toEqual(['first-run']);
  });

  it('Not now declines it', () => {
    slot({ active: false, offer: true });
    renderWithProviders(<FirstRunOffer />);
    fireEvent.click(screen.getByText('Not now'));
    expect(tourArgs()).toEqual(['decline']);
  });

  it('is hidden while a tour runs', () => {
    slot({ active: true, id: 'first-run', nonce: 'n', step: 0, seq: 1, offer: true });
    useTour.getState().adopt(useSession.getState().data.tour, { phone: false });
    renderWithProviders(<FirstRunOffer />);
    expect(screen.queryByTestId('tour-offer')).toBeNull();
  });
});

describe('the quiet replay, at the foot of every ⓘ panel', () => {
  it('a panel offers Take the tour, which starts it and closes the panel', async () => {
    slot({ active: false, offer: false });
    renderWithProviders(<InfoIcon surface="memory" />);
    fireEvent.click(screen.getByLabelText(/^about /));
    fireEvent.click(await screen.findByText('Take the tour'));
    expect(tourArgs()).toEqual(['first-run']);
    await waitFor(() => expect(screen.queryByText('Take the tour')).toBeNull());
  });

  it('not on onboarding panels — a first run is not a session yet', () => {
    slot({ active: false });
    renderWithProviders(<InfoIcon surface="onboarding-finish" />);
    fireEvent.click(screen.getByLabelText(/^about /));
    expect(screen.queryByText('Take the tour')).toBeNull();
  });

  it('not on an engine older than tours (no slot, no dead door)', () => {
    slot(undefined);
    renderWithProviders(<InfoIcon surface="memory" />);
    fireEvent.click(screen.getByLabelText(/^about /));
    expect(screen.queryByText('Take the tour')).toBeNull();
  });
});
