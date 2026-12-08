/**
 * `workNavView`'s own comment (view.ts:46-49): picking cards widens the nav
 * column too, but that width is NavSplit's own persisted state under a
 * different localStorage key entirely — this slice only ever holds which
 * view is chosen. A `set()` here must never carry a width alongside it, and
 * the persisted value must actually come back on reload, not just save —
 * the standard failure mode for a store that persists through `load()`.
 */
import { afterEach, describe, expect, test, vi } from 'vitest';
import { migrateTheme, useView } from './view';
import { SYSTEM_DARK_THEME, SYSTEM_LIGHT_THEME } from '../themes/catalog';

const KEY = 'vori.view.v1';

const nativeMatchMedia = window.matchMedia;

function stubMatchMedia(prefersDark: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: prefersDark, media: query, onchange: null,
    addListener: () => {}, removeListener: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

afterEach(() => {
  localStorage.clear();
  useView.setState({ workNavView: 'list', streamsRegisterCollapsed: true, theme: 'system:iris', resolvedTheme: SYSTEM_DARK_THEME });
  window.matchMedia = nativeMatchMedia;
});

describe('workNavView — defaults to list', () => {
  test('a fresh store with nothing in storage starts on list', () => {
    expect(useView.getState().workNavView).toBe('list');
  });
});

describe('workNavView — only the view, never a width, goes into this slice', () => {
  test('choosing cards persists workNavView alone', () => {
    useView.getState().set({ workNavView: 'cards' });

    expect(useView.getState().workNavView).toBe('cards');
    const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}');
    expect(saved.workNavView).toBe('cards');
    expect(saved).not.toHaveProperty('width');
    expect(saved).not.toHaveProperty('navWidth');
  });

  test('toggling back to list leaves no trace of a width here either', () => {
    useView.getState().set({ workNavView: 'cards' });
    useView.getState().set({ workNavView: 'list' });

    const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}');
    expect(saved.workNavView).toBe('list');
    expect(saved).not.toHaveProperty('width');
  });
});

describe('workNavView — persistence round trip', () => {
  test('a saved choice actually reloads, not just saves', async () => {
    useView.getState().set({ workNavView: 'cards' });

    // simulate a reload: every module's in-memory state is discarded, only
    // localStorage survives (the same technique remote/resume.test.ts uses)
    vi.resetModules();
    const { useView: reloaded } = await import('./view');

    expect(reloaded.getState().workNavView).toBe('cards');
  });

  test('corrupt storage falls back to the default instead of throwing', async () => {
    localStorage.setItem(KEY, '{not json');

    vi.resetModules();
    const { useView: reloaded } = await import('./view');

    expect(reloaded.getState().workNavView).toBe('list');
  });
});

/** register task: the owned-work register above the orbits collapses by
 *  default (unlike the machine feed, which starts open) — a register that
 *  starts open would take over the overview, which this default exists to
 *  prevent. */
describe('streamsRegisterCollapsed — defaults to collapsed', () => {
  test('a fresh store with nothing in storage starts collapsed', () => {
    expect(useView.getState().streamsRegisterCollapsed).toBe(true);
  });
});

describe('streamsRegisterCollapsed — persistence round trip', () => {
  test('expanding it actually reloads, not just saves', async () => {
    useView.getState().set({ streamsRegisterCollapsed: false });

    vi.resetModules();
    const { useView: reloaded } = await import('./view');

    expect(reloaded.getState().streamsRegisterCollapsed).toBe(false);
  });
});

/** Until the user has chosen a theme, Ginu follows the OS appearance in the default
 *  accent (Iris). `vi.resetModules()` forces a fresh module evaluation per
 *  case: theme resolution runs once, at store creation, from whatever
 *  `matchMedia` and `localStorage` say at that instant, like a real page load. */
describe('theme — no explicit choice resolves against the OS scheme, in Iris', () => {
  test('no stored choice, OS dark: system:iris resolves to dark-iris', async () => {
    stubMatchMedia(true);
    vi.resetModules();
    const { useView: reloaded } = await import('./view');
    expect(reloaded.getState().theme).toBe('system:iris');
    expect(reloaded.getState().resolvedTheme).toBe(SYSTEM_DARK_THEME);
    expect(document.documentElement.dataset.theme).toBe('dark-iris');
  });

  test('no stored choice, OS light: system:iris resolves to light-iris', async () => {
    stubMatchMedia(false);
    vi.resetModules();
    const { useView: reloaded } = await import('./view');
    expect(reloaded.getState().resolvedTheme).toBe(SYSTEM_LIGHT_THEME);
    expect(document.documentElement.dataset.theme).toBe('light-iris');
  });

  test('a stored explicit theme wins over the OS scheme either way', async () => {
    localStorage.setItem(KEY, JSON.stringify({ theme: 'light-sky' }));
    stubMatchMedia(true);
    vi.resetModules();
    const { useView: reloaded } = await import('./view');
    expect(reloaded.getState().theme).toBe('light-sky');
    expect(reloaded.getState().resolvedTheme).toBe('light-sky');
  });

  test('system:<accent> follows the OS in that accent', async () => {
    localStorage.setItem(KEY, JSON.stringify({ theme: 'system:rose' }));
    stubMatchMedia(false);
    vi.resetModules();
    const { useView: reloaded } = await import('./view');
    expect(reloaded.getState().resolvedTheme).toBe('light-rose');
  });
});

/** Design-system §5.4: every palette that ever shipped keeps its mode and
 *  takes the nearest accent by hue. The list is written out here, not derived
 *  from the catalog, so a wrong row in the map cannot hide behind itself. */
const FAMILIES: Array<[string, string]> = [
  ['vori', 'ember'], ['grove', 'teal'], ['tide', 'teal'], ['cherry', 'rose'], ['tangerine', 'ember'],
  ['saffron', 'ember'], ['cobalt', 'sky'], ['orchid', 'iris'],
  ['material-red', 'rose'], ['material-pink', 'rose'], ['material-purple', 'iris'], ['material-deep-purple', 'iris'],
  ['material-indigo', 'iris'], ['material-blue', 'sky'], ['material-light-blue', 'sky'], ['material-cyan', 'teal'],
  ['material-teal', 'teal'], ['material-green', 'teal'], ['material-light-green', 'teal'], ['material-lime', 'ember'],
  ['material-yellow', 'ember'], ['material-amber', 'ember'], ['material-orange', 'ember'],
  ['material-deep-orange', 'ember'], ['material-brown', 'graphite'], ['material-grey', 'graphite'],
  ['material-blue-grey', 'graphite'],
];
const OLD_IDS: Array<[string, string]> = [
  ...FAMILIES.flatMap(([f, a]) => [[f, `dark-${a}`], [`${f}-light`, `light-${a}`]] as Array<[string, string]>),
  ['paper', 'light-ember'], ['porcelain', 'light-iris'], ['phosphor', 'dark-teal'],
];

describe('migrateTheme — every retired id lands where §5.4 says', () => {
  test('the table covers exactly the 57 palettes that shipped', () => {
    expect(OLD_IDS).toHaveLength(57);
    expect(new Set(OLD_IDS.map(([id]) => id)).size).toBe(57);
  });

  test.each(OLD_IDS)('"%s" becomes "%s"', (old, next) => {
    expect(migrateTheme(old)).toBe(next);
  });

  test.each([['void', 'dark-ember'], ['ink', 'light-ember']])('"%s" becomes "%s"', (old, next) => {
    expect(migrateTheme(old)).toBe(next);
  });

  test('the spec\'s own examples', () => {
    expect(migrateTheme('cherry')).toBe('dark-rose');
    expect(migrateTheme('cherry-light')).toBe('light-rose');
    expect(migrateTheme('paper')).toBe('light-ember');
    expect(migrateTheme('phosphor')).toBe('dark-teal');
  });

  test('system, and nothing stored, become system:iris', () => {
    expect(migrateTheme('system')).toBe('system:iris');
    expect(migrateTheme(undefined)).toBe('system:iris');
  });

  test.each(FAMILIES.map(([f, a]) => [f, a]))('system:%s and follow:%s follow in the family\'s accent, %s', (family, accent) => {
    expect(migrateTheme(`system:${family}`)).toBe(`system:${accent}`);
    expect(migrateTheme(`follow:${family}`)).toBe(`system:${accent}`);
  });

  test('a new id passes through untouched', () => {
    for (const id of ['light-iris', 'dark-graphite', 'system:teal']) expect(migrateTheme(id)).toBe(id);
  });

  test('an unknown id falls back to System with a warning, never silently as though it were the choice', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    for (const bad of ['no-such-palette', 'dark-chartreuse', 'system:nope', 'follow:nope', 42, null]) {
      warn.mockClear();
      expect(migrateTheme(bad)).toBe('system:iris');
      expect(warn, String(bad)).toHaveBeenCalledWith(expect.stringContaining(String(bad)));
    }
    warn.mockRestore();
  });
});

describe('theme — a retired id in storage is rewritten on load', () => {
  test.each([['cherry', 'dark-rose'], ['material-lime', 'dark-ember'], ['follow:tide', 'system:teal'], ['paper', 'light-ember']])(
    'a stored "%s" becomes "%s", in the store and on disk, other prefs kept', async (old, next) => {
      localStorage.setItem(KEY, JSON.stringify({ theme: old, zoom: 1.15, frameGradient: true }));
      stubMatchMedia(false);
      vi.resetModules();
      const { useView: reloaded } = await import('./view');
      expect(reloaded.getState().theme).toBe(next);
      const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}');
      expect(saved.theme).toBe(next);
      expect(saved.zoom).toBe(1.15);
      expect(saved, 'the Gradient switch is gone').not.toHaveProperty('frameGradient');
    });

  test('a stored unknown id is refused with a warning and follows the OS', async () => {
    localStorage.setItem(KEY, JSON.stringify({ theme: 'no-such-palette' }));
    stubMatchMedia(false);
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    vi.resetModules();
    const { useView: reloaded } = await import('./view');
    expect(reloaded.getState().theme).toBe('system:iris');
    expect(reloaded.getState().resolvedTheme).toBe(SYSTEM_LIGHT_THEME);
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('no-such-palette'));
    warn.mockRestore();
  });
});

describe('text size and motion migrate on the way in', () => {
  test('zoom snaps to 1% inside 85%..130%; junk is 100%', async () => {
    const { migrateZoom, migrateMotion } = await import('./view');
    expect([0.85, 1, 1.15, 1.3].map(migrateZoom)).toEqual([0.85, 1, 1.15, 1.3]);
    expect(migrateZoom(1.5)).toBe(1.3);
    expect(migrateZoom(0.5)).toBe(0.85);
    expect(migrateZoom(1.07)).toBe(1.07);
    expect(migrateZoom(1.074)).toBe(1.07);
    expect(migrateZoom('big')).toBe(1);
    expect(migrateMotion('reduce')).toBe('reduce');
    expect(migrateMotion('whatever')).toBe('system');
  });
});
