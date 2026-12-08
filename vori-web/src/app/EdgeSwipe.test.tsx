import { fireEvent, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { EdgeSwipe } from './EdgeSwipe';
import { goBack } from './phoneNav';

vi.mock('./phoneNav', () => ({ goBack: vi.fn(() => true) }));
const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

beforeEach(() => { mode.desktop = false; vi.mocked(goBack).mockClear(); });

const strip = (path = '/agents') => {
  const { container } = render(<MemoryRouter initialEntries={[path]}><EdgeSwipe /></MemoryRouter>);
  return container.querySelector('[data-edge-swipe]') as HTMLElement | null;
};
const drag = (el: HTMLElement, from: [number, number], to: [number, number]) => {
  fireEvent.pointerDown(el, { clientX: from[0], clientY: from[1], pointerId: 1 });
  fireEvent.pointerMove(el, { clientX: to[0], clientY: to[1], pointerId: 1 });
  fireEvent.pointerUp(el, { clientX: to[0], clientY: to[1], pointerId: 1 });
};

test('a drag from x=8 to x=90 calls goBack once', () => {
  const el = strip()!;
  drag(el, [8, 300], [90, 305]);
  expect(goBack).toHaveBeenCalledTimes(1);
});

test('more moves after it fired do not fire it again', () => {
  const el = strip()!;
  fireEvent.pointerDown(el, { clientX: 8, clientY: 300, pointerId: 1 });
  fireEvent.pointerMove(el, { clientX: 90, clientY: 300, pointerId: 1 });
  fireEvent.pointerMove(el, { clientX: 150, clientY: 300, pointerId: 1 });
  expect(goBack).toHaveBeenCalledTimes(1);
});

test('a drag starting at x=40 never fires — that belongs to what is under the finger', () => {
  const el = strip()!;
  drag(el, [40, 300], [200, 300]);
  expect(goBack).not.toHaveBeenCalled();
});

test('a short drag, or one that wanders vertically, does not fire', () => {
  const el = strip()!;
  drag(el, [8, 300], [50, 300]);
  drag(el, [8, 300], [120, 360]);
  expect(goBack).not.toHaveBeenCalled();
});

test('it is not rendered on Home, nor on desktop', () => {
  expect(strip('/')).toBeNull();
  mode.desktop = true;
  expect(strip('/agents')).toBeNull();
});

test('a tab root other than Home still has it (the swipe goes Home)', () => {
  expect(strip('/live')).not.toBeNull();
});
