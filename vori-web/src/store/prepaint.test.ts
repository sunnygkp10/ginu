/**
 * index.html's pre-paint script repeats the theme migration by hand, because
 * it runs before any module loads. This runs that very script, extracted from
 * the page, against the catalog's own map for every retired id, so the two
 * copies cannot drift (a flash of the wrong theme reads as a bug).
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';
import { describe, expect, test } from 'vitest';
import { RETIRED_FAMILY_ACCENT, RETIRED_THEMES, THEME_NAMES } from '../themes/catalog';
import { migrateTheme, resolveTheme } from './view';

const HTML = readFileSync(join(__dirname, '..', '..', 'index.html'), 'utf8');
const SCRIPT = HTML.match(/<script>([\s\S]*?)<\/script>/)![1];

/** What the page paints on first frame for one stored theme and OS scheme. */
function prepaint(theme: unknown, light: boolean, extra: Record<string, unknown> = {}) {
  const dataset: Record<string, string> = {};
  const style: Record<string, string> = {};
  const stored = theme === undefined ? {} : { theme, ...extra };
  vm.runInNewContext(SCRIPT, {
    localStorage: { getItem: () => JSON.stringify(stored) },
    window: { matchMedia: () => ({ matches: light }) },
    document: { documentElement: { dataset, style: { setProperty: (k: string, v: string) => { style[k] = v; } } } },
    JSON, String, Object,
  });
  return { theme: dataset.theme, style };
}

const painted = (stored: unknown, light: boolean) =>
  resolveTheme(migrateTheme(stored), !light);

describe('index.html pre-paint paints exactly what the store will resolve to', () => {
  test.each([...Object.keys(RETIRED_THEMES), ...THEME_NAMES, 'system', 'system:rose', 'follow:tide', 'system:cherry', 'follow:material-lime'])(
    '"%s", on a dark and a light device', (id) => {
      for (const light of [false, true]) {
        expect(prepaint(id, light).theme, `${id} light=${light}`).toBe(painted(id, light));
      }
    });

  test('nothing stored follows the device in Iris', () => {
    expect(prepaint(undefined, false).theme).toBe('dark-iris');
    expect(prepaint(undefined, true).theme).toBe('light-iris');
  });

  test('an unknown id follows the device in Iris rather than painting a made-up theme', () => {
    for (const bad of ['no-such-palette', 'dark-chartreuse', 'system:nope', 'follow:nope']) {
      expect(prepaint(bad, true).theme, bad).toBe('light-iris');
      expect(prepaint(bad, false).theme, bad).toBe('dark-iris');
    }
  });

  test('a pinned theme ignores the device, and zoom still applies', () => {
    expect(prepaint('light-sky', false, { zoom: 1.15 })).toEqual({ theme: 'light-sky', style: { '--type-scale': '1.15' } });
  });

  test('the family table in index.html is the catalog\'s, accent for accent', () => {
    for (const [family, accent] of Object.entries(RETIRED_FAMILY_ACCENT)) {
      expect(prepaint(`system:${family}`, false).theme, family).toBe(`dark-${accent}`);
    }
  });
});
