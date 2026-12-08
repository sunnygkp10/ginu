import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '../testUtils';
import { useSession } from '../store/slices';
import { infoContent } from '../infopanel/content';
import { leadOf } from './resolve';
import { useTour } from './store';
import { TourOverlay } from './TourOverlay';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));

function Where() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  return <>
    <span data-testid="where">{pathname}</span>
    <button onClick={() => navigate('/tasks')}>wander</button>
  </>;
}

/** Every route renders a stand-in screen whose ⓘ the tour can find. */
function Screen({ surface }: { surface: string }) {
  return <main><div data-tour-region><button data-tour-icon={surface}>i</button></div></main>;
}

function mount(start = '/') {
  return renderWithProviders(
    <MemoryRouter initialEntries={[start]}>
      <Where />
      <Routes>
        <Route path="/" element={<Screen surface="home" />} />
        <Route path="/agents" element={<Screen surface="agents" />} />
        <Route path="/tasks" element={<Screen surface="tasks" />} />
        <Route path="*" element={<span />} />
      </Routes>
      <TourOverlay />
    </MemoryRouter>,
  );
}

function setSlot(tour: Record<string, unknown>, text = false) {
  act(() => {
    useSession.getState().apply({
      ...useSession.getState().data, mic_attention: text ? 'text' : 'voice', tour,
    } as never, (useSession.getState().version ?? 0) + 1);
  });
}

const rects = HTMLElement.prototype.getClientRects;
const bcr = HTMLElement.prototype.getBoundingClientRect;

beforeEach(() => {
  mockAct.mockReset();
  useTour.setState({ run: null, ended: [], slot: null });
  // happy-dom lays nothing out; give every element a box
  HTMLElement.prototype.getClientRects = function () { return [{}] as unknown as DOMRectList; };
  HTMLElement.prototype.getBoundingClientRect = function () {
    return { top: 10, left: 20, width: 300, height: 200, right: 320, bottom: 210, x: 20, y: 10, toJSON() {} } as DOMRect;
  };
  HTMLElement.prototype.scrollIntoView = function () {};
});
afterEach(() => {
  HTMLElement.prototype.getClientRects = rects;
  HTMLElement.prototype.getBoundingClientRect = bcr;
  setSlot({ active: false });
});

const commands = () => mockAct.mock.calls.filter((c) => c[0] === 'session_command').map((c) => c[1].arg);
const reports = () => mockAct.mock.calls.filter((c) => c[0] === 'tour_step').map((c) => c[1]);

describe('the overlay', () => {
  it('shows nothing until the server starts a tour', () => {
    mount();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a started tour shows the card, rings the target and reports the step once', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    expect(await screen.findByRole('dialog')).toBeTruthy();
    expect(screen.getByText(infoContent().home.title)).toBeTruthy();
    expect(screen.getByText(/^1 of /)).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId('tour-ring')).toBeTruthy(), { timeout: 4000 });
    await waitFor(() => expect(reports().length).toBe(1), { timeout: 4000 });
    expect(reports()[0].lead).toBe(leadOf(infoContent().home.markdown));
  });

  it('moves the page only through the tour: Next navigates to the step route', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    await screen.findByRole('dialog');
    await waitFor(() => expect(reports().length).toBe(1), { timeout: 4000 });
    fireEvent.click(screen.getByText('Next'));
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/agents'));
    expect(commands()).toContain('goto 1');
    await waitFor(() => expect(reports().map((r) => r.step)).toEqual([0, 1]), { timeout: 4000 });
  });

  it('reports a step only once its page is showing, so the turn marker names it', async () => {
    const shownAt: Array<[number, string | null]> = [];
    mockAct.mockImplementation((name: string, p: { step?: number }) => {
      if (name === 'tour_step') {
        shownAt.push([p.step as number, document.querySelector('[data-testid=where]')!.textContent]);
      }
    });
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    await screen.findByRole('dialog');
    await waitFor(() => expect(reports().length).toBe(1), { timeout: 4000 });
    fireEvent.click(screen.getByText('Next'));
    await waitFor(() => expect(reports().map((r) => r.step)).toEqual([0, 1]), { timeout: 4000 });
    expect(shownAt[1]).toEqual([1, '/agents']);
  });

  it('sends the whole step list so the server can name any step', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    await waitFor(() => expect(reports().length).toBe(1), { timeout: 4000 });
    const titles = reports()[0].titles as string[];
    expect(titles.length).toBe(reports()[0].total);
    expect(titles[1]).toBe(reports()[0].next_title);
  });

  it('Finish removes the card at once and sends end', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByText('Finish'));
    expect(useTour.getState().run).toBeNull();
    expect(commands()).toEqual(['end']);
    await waitFor(() => expect(screen.queryByTestId('tour-ring')).toBeNull());
  });

  it('Skip sends skip with the step it moved to', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 });
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByText('Skip'));
    expect(commands()).toEqual(['skip 1']);
  });

  it('text mode shows the lead on the card; voice mode does not (it is being said)', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 }, true);
    await screen.findByRole('dialog');
    expect(screen.getByText(leadOf(infoContent().home.markdown))).toBeTruthy();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 0, seq: 1 }, false);
    await waitFor(() => expect(screen.queryByText(leadOf(infoContent().home.markdown))).toBeNull());
  });

  it('does not drag the user back if the user wanders off mid-step', async () => {
    mount();
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 1, seq: 1 });
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/agents'));
    fireEvent.click(screen.getByText('wander'));
    await waitFor(() => expect(screen.getByTestId('where').textContent).toBe('/tasks'));
    // the same step re-pushed (a reload, a resync) must not navigate again
    setSlot({ active: true, id: 'first-run', nonce: 'n1', step: 1, seq: 1 });
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByTestId('where').textContent).toBe('/tasks');
    // and the ring is gone while the user is elsewhere; the card stays
    expect(screen.queryByTestId('tour-ring')).toBeNull();
    expect(screen.getByRole('dialog')).toBeTruthy();
  });
});
