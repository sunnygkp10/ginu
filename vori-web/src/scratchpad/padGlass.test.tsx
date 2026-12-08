/**
 * Glass goes solid for a light pad only when that pad is open AND showing
 * content behind the overlay. The stored light preference alone, a closed
 * pad, and an open but empty pad all leave the frosting on (app/glass.ts).
 */
import { render, cleanup, act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { startGlass } from '../app/glass';
import { useView } from '../store/view';
import { PadScope } from './padEngage';

let fire: (seen: boolean) => void = () => {};
let stop: () => void = () => {};
const glass = () => document.documentElement.dataset.glass;

class FakeIO {
  constructor(cb: (e: Array<Partial<IntersectionObserverEntry>>) => void) {
    fire = (seen) => cb([{ isIntersecting: seen }]);
  }
  observe() {}
  disconnect() {}
}

beforeEach(() => {
  localStorage.clear();
  delete document.documentElement.dataset.glass;
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: q.includes('min-width'), addEventListener: () => {}, removeEventListener: () => {},
  }));
  vi.stubGlobal('CSS', { supports: () => true });
  vi.stubGlobal('IntersectionObserver', FakeIO);
  Object.defineProperty(navigator, 'hardwareConcurrency', { value: 8, configurable: true });
  useView.getState().set({ padLight: true });
  stop = startGlass();
});
afterEach(() => { cleanup(); stop(); useView.getState().set({ padLight: false }); vi.unstubAllGlobals(); });

describe('a light pad and the glass', () => {
  test('pad closed (not mounted): the preference alone leaves glass on', () => {
    expect(glass()).toBe('on');
  });

  test('pad mounted but not on screen: glass on', () => {
    render(<PadScope>some text</PadScope>);
    act(() => fire(false));
    expect(glass()).toBe('on');
  });

  test('pad open but empty: glass on', () => {
    render(<PadScope>{null}</PadScope>);
    act(() => fire(true));
    expect(glass()).toBe('on');
  });

  test('pad open and showing content: glass off, and back on when it closes', () => {
    const { unmount } = render(<PadScope>some text</PadScope>);
    act(() => fire(true));
    expect(glass()).toBe('off');
    unmount();
    expect(glass()).toBe('on');
  });
});
