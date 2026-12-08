import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { useView } from '../store/view';
import {
  PROBE_KEY, brightBehindOpened, glassState, overlayOpened, p95, refreshGlass, startGlass, storedProbe,
  type GlassInputs,
} from './glass';

const BASE: GlassInputs = {
  supported: true, desktop: true, reducedTransparency: false, moreContrast: false,
  forcedColors: false, brightBehind: false, hardwareConcurrency: 8, deviceMemory: 8, saveData: false,
  probeFailed: false,
};

describe('glassState', () => {
  test('a capable desktop with nothing against it is on', () => {
    expect(glassState(BASE)).toBe('on');
  });

  const off: Array<[string, Partial<GlassInputs>]> = [
    ['backdrop-filter unsupported', { supported: false }],
    ['a phone layout', { desktop: false }],
    ['reduced transparency', { reducedTransparency: true }],
    ['more contrast', { moreContrast: true }],
    ['forced colours', { forcedColors: true }],
    ['a light pad or full-screen image behind', { brightBehind: true }],
    ['4 cores', { hardwareConcurrency: 4 }],
    ['2 cores', { hardwareConcurrency: 2 }],
    ['4 GB of memory', { deviceMemory: 4 }],
    ['Save-Data', { saveData: true }],
    ['a stored failed frame probe', { probeFailed: true }],
  ];
  test.each(off)('%s gives off', (_name, patch) => {
    expect(glassState({ ...BASE, ...patch })).toBe('off');
  });

  test('a browser that does not report cores or memory is not penalised for it', () => {
    expect(glassState({ ...BASE, hardwareConcurrency: undefined, deviceMemory: undefined })).toBe('on');
  });
});

describe('p95', () => {
  test('the slowest 5% decides', () => {
    const frames = [...Array(95).fill(16), ...Array(5).fill(40)];
    expect(p95(frames)).toBe(16);
    expect(p95([...Array(90).fill(16), ...Array(10).fill(40)])).toBe(40);
    expect(p95([])).toBe(0);
  });
});

describe('the remembered probe', () => {
  beforeEach(() => localStorage.clear());
  test('is kept per app version, so an update re-tests', () => {
    localStorage.setItem(PROBE_KEY, JSON.stringify({ version: 'v1', failed: true }));
    expect(storedProbe('v1')).toBe('failed');
    expect(storedProbe('v2')).toBeNull();
  });
  test('garbage in storage is no result', () => {
    localStorage.setItem(PROBE_KEY, '{nope');
    expect(storedProbe('v1')).toBeNull();
  });
});

describe('the running controller', () => {
  let stop: () => void;
  let frameAt = 0;
  let pending: FrameRequestCallback[] = [];
  const flush = (ms: number) => {
    // advance the fake clock one frame at a time, as a browser would
    const step = ms;
    frameAt += step;
    const run = pending; pending = [];
    run.forEach((cb) => cb(frameAt));
  };

  beforeEach(() => {
    localStorage.clear();
    delete document.documentElement.dataset.glass;
    vi.stubGlobal('matchMedia', (q: string) => ({
      matches: q.includes('min-width'), addEventListener: () => {}, removeEventListener: () => {},
    }));
    vi.stubGlobal('CSS', { supports: () => true });
    Object.defineProperty(navigator, 'hardwareConcurrency', { value: 8, configurable: true });
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { pending.push(cb); return pending.length; });
    vi.stubGlobal('cancelAnimationFrame', () => { pending = []; });
    frameAt = 0; pending = [];
    useView.getState().set({ padLight: false });
    stop = startGlass();
  });
  afterEach(() => { stop(); vi.unstubAllGlobals(); });

  const glass = () => document.documentElement.dataset.glass;

  test('starts on for a capable desktop, with no switch to change it', () => {
    expect(glass()).toBe('on');
    expect('frostedOverlays' in useView.getState()).toBe(false);
  });

  test('the light reading preference alone does not turn glass off: no pad is behind the overlay', () => {
    useView.getState().set({ padLight: true });
    expect(glass()).toBe('on');
    useView.getState().set({ padLight: false });
    expect(glass()).toBe('on');
  });

  test('a visible light-scoped pad behind forces off, and glass returns when it goes', () => {
    useView.getState().set({ padLight: true });
    const gone = brightBehindOpened();
    expect(glass()).toBe('off');
    gone();
    expect(glass()).toBe('on');
  });

  test('a full-screen view forces off while it shows', () => {
    const close = brightBehindOpened();
    expect(glass()).toBe('off');
    close();
    expect(glass()).toBe('on');
  });

  test('never flips while an overlay is open; the change lands when the last one closes', () => {
    const close = overlayOpened();
    const pad = brightBehindOpened();
    refreshGlass();
    expect(glass()).toBe('on');
    close();
    expect(glass()).toBe('off');
    pad();
  });

  test('a slow first-open probe is remembered and applies only after the overlay closes', () => {
    const close = overlayOpened();
    for (let t = 0; t < 20; t++) flush(60); // ~60 ms frames: far past 24 ms
    expect(storedProbe()).toBe('failed');
    expect(glass()).toBe('on'); // still open: nothing flickers
    close();
    refreshGlass();
    expect(glass()).toBe('off');
  });

  test('a smooth probe keeps glass on', () => {
    const close = overlayOpened();
    for (let t = 0; t < 80; t++) flush(16);
    expect(storedProbe()).toBe('passed');
    close();
    expect(glass()).toBe('on');
  });

  test('a probe cut short by the overlay closing stores nothing', () => {
    const close = overlayOpened();
    flush(60); flush(60);
    close();
    expect(storedProbe()).toBeNull();
  });
});
