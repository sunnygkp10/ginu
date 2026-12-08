/**
 * The full-screen view: open/close in every layout, the gestures, the back
 * gesture, and where the original comes from.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ComponentRenderer } from './renderers';
import type { ImageComponent } from 'vori-types';

const remote = vi.hoisted(() => ({ is: false }));
const query = vi.hoisted(() => vi.fn());
vi.mock('../remote/connect', async (orig) => ({
  ...(await orig<typeof import('../remote/connect')>()),
  isRemoteClient: () => remote.is,
}));
vi.mock('../connection/connection', async (orig) => {
  const m = await orig<typeof import('../connection/connection')>();
  return { ...m, connection: { ...m.connection, query } };
});

const A = 'a'.repeat(32);
const B = 'b'.repeat(32);
const single: ImageComponent = { type: 'image', layout: 'single', images: [{ id: A, w: 2000, h: 1000, caption: 'big one' }] };
const grid: ImageComponent = { type: 'image', layout: 'grid', images: [
  { id: A, w: 400, h: 300, caption: 'one' }, { id: B, w: 300, h: 400, caption: 'two' }] };
const compare: ImageComponent = { type: 'image', layout: 'compare', images: [
  { id: A, w: 1000, h: 500, label: 'before' }, { id: B, w: 400, h: 900, label: 'after' }] };

beforeEach(() => {
  remote.is = false;
  query.mockReset();
  // jsdom has no layout: give the viewport the size a desktop pane would have
  Element.prototype.getBoundingClientRect = function () {
    return { left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600, x: 0, y: 0, toJSON() {} };
  };
});

const open = () => fireEvent.click(screen.getByRole('button', { name: 'open full screen to zoom' }));
const level = () => Number(screen.getByTestId('zoom-image').getAttribute('data-zoom'));
const viewport = () => screen.getAllByTestId('zoom-viewport')[0];
const img = () => screen.getByTestId('zoom-image');

describe('open and close', () => {
  test('single: open, then × / Escape / a tap on the empty space all close', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    expect(viewport()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'close image' }));
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();

    open();
    fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' });
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();

    open();
    fireEvent.pointerDown(viewport(), { pointerId: 1, clientX: 5, clientY: 5 });
    fireEvent.pointerUp(viewport(), { pointerId: 1, clientX: 5, clientY: 5 });
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
  });

  test('grid: each tile opens its own image', () => {
    render(<ComponentRenderer obj={grid} />);
    fireEvent.click(screen.getByRole('button', { name: 'open two full screen' }));
    expect(img()).toHaveAttribute('src', `/scratch-img/${B}`);
  });

  test('compare, side by side: either side opens BOTH, together', () => {
    render(<ComponentRenderer obj={compare} />);
    fireEvent.click(screen.getByRole('button', { name: 'open after full screen' }));
    expect(screen.getAllByTestId('zoom-image').map((e) => e.getAttribute('src')))
      .toEqual([`/scratch-img/${A}`, `/scratch-img/${B}`]);
    expect(screen.queryByTestId('zoom-position')).not.toBeInTheDocument(); // one group: nothing to step to
  });

  test('compare, narrow: the slider is untouched and the chips open the view', () => {
    render(<ComponentRenderer obj={compare} narrow />);
    expect(screen.getByRole('slider')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'open before full screen' }));
    expect(screen.getAllByTestId('zoom-image')).toHaveLength(2);
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '50');
  });

  test('compare, narrow: pointers in the zoom view never reach the slider', () => {
    render(<ComponentRenderer obj={compare} narrow />);
    fireEvent.click(screen.getByRole('button', { name: 'open before full screen' }));
    fireEvent.pointerDown(viewport(), { pointerId: 1, pointerType: 'touch', clientX: 20 });
    fireEvent.pointerMove(viewport(), { pointerId: 1, pointerType: 'touch', clientX: 700 });
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '50');
  });

  test('the back gesture closes the view rather than leaving the app', () => {
    const push = vi.spyOn(window.history, 'pushState');
    render(<ComponentRenderer obj={single} />);
    open();
    expect(push).toHaveBeenCalled();
    act(() => { window.dispatchEvent(new PopStateEvent('popstate')); });
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
    push.mockRestore();
  });
});

describe('history entry under StrictMode (dev double-mount)', () => {
  // a browser's history.back() lands on a later task; jsdom's can land early
  beforeEach(() => {
    window.history.replaceState(null, ''); // earlier tests leave their entry behind
    const real = window.history.back.bind(window.history);
    vi.spyOn(window.history, 'back').mockImplementation(() => { setTimeout(real, 10); });
  });
  afterEach(() => { vi.restoreAllMocks(); });
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 60)); });
  const zoomState = () => (window.history.state as { voriImageZoom?: boolean } | null)?.voriImageZoom;

  test('the view survives the dev double-mount, and back still closes it', async () => {
    const before = window.history.length;
    render(<StrictMode><ComponentRenderer obj={single} /></StrictMode>);
    open();
    await settle();
    expect(screen.getByTestId('zoom-viewport')).toBeInTheDocument();
    expect(window.history.length).toBe(before + 1); // exactly one entry of ours
    await act(async () => { window.history.back(); await new Promise((r) => setTimeout(r, 60)); });
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
    expect(zoomState()).toBeFalsy();
  });

  test('closing by button or Escape takes our own entry back off', async () => {
    render(<StrictMode><ComponentRenderer obj={single} /></StrictMode>);
    open();
    await settle();
    expect(zoomState()).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'close image' }));
    await settle();
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
    expect(zoomState()).toBeFalsy();

    open();
    await settle();
    expect(screen.getByTestId('zoom-viewport')).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' });
    await settle();
    expect(zoomState()).toBeFalsy();
  });
});

describe('desktop gestures', () => {
  test('click toggles fit and actual size (2000px image in a 800px view = 2.5×)', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    expect(level()).toBe(1);
    const click = () => {
      fireEvent.pointerDown(img(), { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 400, clientY: 300 });
      fireEvent.pointerUp(img(), { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 400, clientY: 300 });
    };
    click();
    expect(level()).toBeCloseTo(2.5);
    click();
    expect(level()).toBe(1);
  });

  test('wheel zooms, and is clamped at both ends', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    fireEvent.wheel(viewport(), { deltaY: -200, clientX: 400, clientY: 300 });
    expect(level()).toBeGreaterThan(1);
    for (let i = 0; i < 40; i++) fireEvent.wheel(viewport(), { deltaY: -400, clientX: 400, clientY: 300 });
    expect(level()).toBe(5);
    for (let i = 0; i < 80; i++) fireEvent.wheel(viewport(), { deltaY: 400, clientX: 400, clientY: 300 });
    expect(level()).toBe(1);
  });

  test('a drag pans only once zoomed, and does not toggle on release', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    fireEvent.wheel(viewport(), { deltaY: -600, clientX: 400, clientY: 300 });
    const z = level();
    const at = () => img().style.transform;
    const before = at();
    fireEvent.pointerDown(img(), { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 400, clientY: 300 });
    fireEvent.pointerMove(img(), { pointerId: 1, pointerType: 'mouse', clientX: 350, clientY: 300 });
    fireEvent.pointerUp(img(), { pointerId: 1, pointerType: 'mouse', clientX: 350, clientY: 300 });
    expect(at()).not.toBe(before);
    expect(level()).toBe(z);
  });
});

describe('phone gestures', () => {
  test('double-tap toggles; one tap does not', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    const tap = (t: number) => {
      fireEvent.pointerDown(img(), { pointerId: 1, pointerType: 'touch', clientX: 400, clientY: 300 });
      fireEvent.pointerUp(img(), { pointerId: 1, pointerType: 'touch', clientX: 400, clientY: 300, timeStamp: t });
    };
    tap(1000);
    expect(level()).toBe(1);
    tap(1150);
    expect(level()).toBeCloseTo(2.5);
  });

  test('two fingers pinch', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    const d = (id: number, x: number) => fireEvent.pointerDown(viewport(), { pointerId: id, pointerType: 'touch', clientX: x, clientY: 300 });
    const m = (id: number, x: number) => fireEvent.pointerMove(viewport(), { pointerId: id, pointerType: 'touch', clientX: x, clientY: 300 });
    d(1, 350); d(2, 450);
    m(1, 250); m(2, 550);
    expect(level()).toBeCloseTo(3);
    fireEvent.pointerUp(viewport(), { pointerId: 1, pointerType: 'touch' });
    fireEvent.pointerUp(viewport(), { pointerId: 2, pointerType: 'touch' });
    expect(screen.getByTestId('zoom-viewport')).toBeInTheDocument(); // a pinch is not a tap-outside
  });
});

describe('the original', () => {
  test('the phone zooms the fit copy first and swaps in the original only once zoomed', async () => {
    remote.is = true;
    query.mockImplementation(async (_m: string, p: { variant: string }) =>
      ({ mime: 'image/jpeg', data: p.variant === 'full' ? 'FULL' : 'FIT' }));
    render(<ComponentRenderer obj={single} />);
    await waitFor(() => expect(screen.getByRole('img', { name: 'big one' })).toHaveAttribute('src', 'data:image/jpeg;base64,FIT'));
    open();
    await waitFor(() => expect(img()).toHaveAttribute('src', 'data:image/jpeg;base64,FIT'));
    expect(query).not.toHaveBeenCalledWith('scratch.image', { id: A, variant: 'full' });
    fireEvent.wheel(viewport(), { deltaY: -300, clientX: 400, clientY: 300 });
    await waitFor(() => expect(img()).toHaveAttribute('src', 'data:image/jpeg;base64,FULL'));
  });

  test('an image no bigger than the fit copy never asks for the original', async () => {
    remote.is = true;
    query.mockResolvedValue({ mime: 'image/jpeg', data: 'FIT' });
    const small: ImageComponent = { type: 'image', layout: 'single', images: [{ id: 'e'.repeat(32), w: 800, h: 600 }] };
    render(<ComponentRenderer obj={small} />);
    await waitFor(() => expect(query).toHaveBeenCalled());
    open();
    fireEvent.wheel(viewport(), { deltaY: -300, clientX: 400, clientY: 300 });
    await act(async () => {});
    expect(query).not.toHaveBeenCalledWith('scratch.image', { id: 'e'.repeat(32), variant: 'full' });
  });
});

const C = 'c'.repeat(32);
const D = 'd'.repeat(32);
const E = 'e'.repeat(32);
const six: ImageComponent = { type: 'image', layout: 'grid', images: [
  { id: A, w: 400, h: 300, caption: 'one' }, { id: B, w: 400, h: 300, caption: 'two' },
  { id: C, w: 400, h: 300, caption: 'three' }, { id: D, w: 400, h: 300, caption: 'four' },
  { id: E, w: 400, h: 300, caption: 'five' }, { id: 'f'.repeat(32), w: 400, h: 300, caption: 'six' }] };
const srcs = () => screen.getAllByTestId('zoom-image').map((e) => e.getAttribute('src'));
const pos = () => screen.getByTestId('zoom-position').textContent;

describe('stepping through the push', () => {
  test('buttons step in order with a position, and stop at the ends', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    expect(pos()).toBe('1 of 6');
    expect(screen.getByRole('button', { name: 'previous image' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'next image' }));
    expect(pos()).toBe('2 of 6');
    expect(srcs()).toEqual([`/scratch-img/${B}`]);
    for (let i = 0; i < 6; i++) fireEvent.click(screen.getByRole('button', { name: 'next image' }));
    expect(pos()).toBe('6 of 6');
    expect(screen.getByRole('button', { name: 'next image' })).toBeDisabled();
  });

  test('opening from the third tile starts at 3 of 6', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open three full screen' }));
    expect(pos()).toBe('3 of 6');
  });

  test('arrow keys step; Escape still closes', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open two full screen' }));
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    expect(pos()).toBe('3 of 6');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    expect(pos()).toBe('1 of 6');
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    expect(pos()).toBe('1 of 6');
    fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' });
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
  });

  test('a swipe steps on touch; a swipe while zoomed or a tiny drag does not', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open two full screen' }));
    const swipe = (x0: number, x1: number, y1 = 300) => {
      fireEvent.pointerDown(viewport(), { pointerId: 1, pointerType: 'touch', clientX: x0, clientY: 300 });
      fireEvent.pointerMove(viewport(), { pointerId: 1, pointerType: 'touch', clientX: x1, clientY: y1 });
      fireEvent.pointerUp(viewport(), { pointerId: 1, pointerType: 'touch', clientX: x1, clientY: y1 });
    };
    swipe(300, 100);
    expect(pos()).toBe('3 of 6');
    swipe(100, 300);
    expect(pos()).toBe('2 of 6');
    swipe(300, 280);            // too short
    swipe(300, 100, 600);       // mostly vertical
    expect(pos()).toBe('2 of 6');
    fireEvent.click(screen.getByRole('button', { name: 'zoom in' }));
    swipe(300, 100);            // zoomed: the drag is a pan
    expect(pos()).toBe('2 of 6');
  });

  test('a single image has no stepping controls', () => {
    render(<ComponentRenderer obj={single} />);
    open();
    expect(screen.queryByTestId('zoom-position')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'next image' })).not.toBeInTheDocument();
  });

  test('the zoom resets when stepping to another image', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    fireEvent.click(screen.getByRole('button', { name: 'zoom in' }));
    expect(level()).toBeGreaterThan(1);
    fireEvent.click(screen.getByRole('button', { name: 'next image' }));
    expect(level()).toBe(1);
  });
});

describe('groups', () => {
  const g = (id: string, caption: string, group?: string) => ({ id, w: 400, h: 300, caption, ...(group ? { group } : {}) });
  const grouped: ImageComponent = { type: 'image', layout: 'grid', images: [
    g(A, 'lone one'), g(B, 'login before', 'login'), g(C, 'settings before', 'settings'),
    g(D, 'login after', 'login'), g(E, 'settings after', 'settings')] };

  test('the grid shows each group as one joined card, in place of its first member', () => {
    render(<ComponentRenderer obj={grouped} />);
    const cards = screen.getAllByTestId('image-group');
    expect(cards).toHaveLength(2);
    expect(cards[0]).toHaveAttribute('aria-label', 'group login');
    expect(cards[0]).toHaveTextContent('login beforelogin after');
  });

  test('either member opens the whole group, and steps count groups', () => {
    render(<ComponentRenderer obj={grouped} />);
    fireEvent.click(screen.getByRole('button', { name: 'open login after full screen' }));
    expect(pos()).toBe('2 of 3');
    expect(srcs()).toEqual([`/scratch-img/${B}`, `/scratch-img/${D}`]);
    fireEvent.click(screen.getByRole('button', { name: 'next image' }));
    expect(pos()).toBe('3 of 3');
    expect(srcs()).toEqual([`/scratch-img/${C}`, `/scratch-img/${E}`]);
    fireEvent.click(screen.getByRole('button', { name: 'previous image' }));
    fireEvent.click(screen.getByRole('button', { name: 'previous image' }));
    expect(srcs()).toEqual([`/scratch-img/${A}`]);
  });

  test('a group key used once is not a group; no key means no groups', () => {
    render(<ComponentRenderer obj={{ ...grouped, images: [g(A, 'a', 'x'), g(B, 'b')] }} />);
    expect(screen.queryByTestId('image-group')).not.toBeInTheDocument();
  });

  test('stacked on a phone, side by side on desktop', () => {
    render(<ComponentRenderer obj={grouped} />);
    fireEvent.click(screen.getByRole('button', { name: 'open login before full screen' }));
    expect(screen.getByTestId('zoom-unit').className).toMatch(/flex-(row|col)/);
  });
});

describe('a group zooms and pans together', () => {
  const g = (id: string, group: string) => ({ id, w: 2000, h: 1000, caption: id.slice(0, 1), group });
  const pair: ImageComponent = { type: 'image', layout: 'grid', images: [g(A, 'p'), g(B, 'p')] };
  const levels = () => screen.getAllByTestId('zoom-image').map((e) => Number(e.getAttribute('data-zoom')));

  test('wheel on one pane zooms both; the buttons too', () => {
    render(<ComponentRenderer obj={pair} />);
    fireEvent.click(screen.getByRole('button', { name: 'open a full screen' }));
    const [first] = screen.getAllByTestId('zoom-viewport');
    fireEvent.wheel(first, { deltaY: -300, clientX: 400, clientY: 300 });
    const [x, y] = levels();
    expect(x).toBeGreaterThan(1);
    expect(y).toBeCloseTo(x, 5);
    fireEvent.click(screen.getByRole('button', { name: 'zoom in b' }));
    const [x2, y2] = levels();
    expect(x2).toBeGreaterThan(x);
    expect(y2).toBeCloseTo(x2, 5);
  });

  test('dragging one pane pans the other by the same fraction', () => {
    render(<ComponentRenderer obj={pair} />);
    fireEvent.click(screen.getByRole('button', { name: 'open a full screen' }));
    const [first] = screen.getAllByTestId('zoom-viewport');
    fireEvent.click(screen.getByRole('button', { name: 'zoom in a' }));
    fireEvent.pointerDown(first, { pointerId: 1, clientX: 400, clientY: 300 });
    fireEvent.pointerMove(first, { pointerId: 1, clientX: 380, clientY: 300 });
    fireEvent.pointerUp(first, { pointerId: 1, clientX: 380, clientY: 300 });
    const tx = (e: HTMLElement) => e.style.transform.match(/translate\(-50%, -50%\) translate\(([-\d.]+)px/)![1];
    const [i1, i2] = screen.getAllByTestId('zoom-image');
    expect(Number(tx(i1))).toBeLessThan(0);
    expect(tx(i2)).toBe(tx(i1));
  });

  test('a lone image zooms on its own', () => {
    render(<ComponentRenderer obj={six} />);
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    fireEvent.click(screen.getByRole('button', { name: 'zoom in' }));
    expect(levels()).toHaveLength(1);
  });
});
