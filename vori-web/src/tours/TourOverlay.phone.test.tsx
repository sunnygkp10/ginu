import { act, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '../testUtils';
import { useSession } from '../store/slices';
import { useTour } from './store';
import { TourOverlay, ringStyle, scrollTargetIntoView } from './TourOverlay';

vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => false }));
const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));

function Screen({ surface }: { surface: string }) {
  return <main><div data-tour-region><button data-tour-icon={surface}>i</button></div></main>;
}

const rects = HTMLElement.prototype.getClientRects;
const bcr = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
  mockAct.mockReset();
  useTour.setState({ run: null, ended: [], slot: null });
  HTMLElement.prototype.getClientRects = function () { return [{}] as unknown as DOMRectList; };
  HTMLElement.prototype.getBoundingClientRect = function () {
    return { top: 0, left: 0, width: 390, height: 120, right: 390, bottom: 120, x: 0, y: 0, toJSON() {} } as DOMRect;
  };
});
afterEach(() => {
  HTMLElement.prototype.getClientRects = rects;
  HTMLElement.prototype.getBoundingClientRect = bcr;
  act(() => useSession.getState().apply({ ...useSession.getState().data, tour: { active: false } } as never, 99));
});

describe('the tour on a phone (design §4)', () => {
  it('docks as a compact strip, not the 70% sheet, with finger-sized controls', async () => {
    HTMLElement.prototype.scrollIntoView = function () {};
    renderWithProviders(
      <MemoryRouter initialEntries={['/']}>
        <Routes><Route path="/" element={<Screen surface="home" />} /><Route path="*" element={<span />} /></Routes>
        <TourOverlay />
      </MemoryRouter>,
    );
    act(() => useSession.getState().apply({
      ...useSession.getState().data, tour: { active: true, id: 'first-run', nonce: 'p1', step: 0, seq: 1 },
    } as never, 50));
    const card = await screen.findByRole('dialog');
    expect(card.className).toContain('vori-tour-strip');
    for (const label of ['Next', 'Skip', 'Finish', 'Back']) {
      expect(screen.getByText(label).className).toContain('vori-tap-min');
    }
  });

  it('a phone tour keeps the memory and extensions stops', () => {
    useTour.getState().adopt({ active: true, id: 'first-run', nonce: 'p2', step: 0, seq: 1 }, { phone: true });
    const ids = useTour.getState().run!.tour.steps.map((s) => s.id);
    expect(ids).toContain('memory');
    expect(ids).toContain('extensions');
    expect(ids).toContain('voice');
  });

  it('scrolls the target into the free area above the strip, then puts the margin back', () => {
    const strip = document.createElement('section');
    strip.className = 'vori-tour-strip';
    document.body.appendChild(strip);
    const target = document.createElement('div');
    target.style.scrollMarginBottom = '3px';
    let during = '';
    target.scrollIntoView = function () { during = this.style.scrollMarginBottom; };
    scrollTargetIntoView(target, true, true);
    // the strip measures 120 tall here; the target clears it with the ring's padding
    expect(during).toBe('132px');
    expect(target.style.scrollMarginBottom).toBe('3px');
    strip.remove();
  });

  it('on desktop no margin is added', () => {
    const target = document.createElement('div');
    let during = 'unset';
    target.scrollIntoView = function () { during = this.style.scrollMarginBottom; };
    scrollTargetIntoView(target, false, true);
    expect(during).toBe('');
  });
});

describe('the ring', () => {
  it('stays inside the viewport around a full-height pane', () => {
    const r = ringStyle({ top: 0, left: 0, width: window.innerWidth, height: window.innerHeight + 50 });
    expect(r.top).toBeGreaterThanOrEqual(2);
    expect(r.left).toBeGreaterThanOrEqual(2);
    expect(r.top + r.height).toBeLessThanOrEqual(window.innerHeight - 2);
    expect(r.left + r.width).toBeLessThanOrEqual(window.innerWidth - 2);
  });

  it('pads a target that fits', () => {
    expect(ringStyle({ top: 100, left: 100, width: 50, height: 20 })).toEqual({ top: 94, left: 94, width: 62, height: 32 });
  });
});

