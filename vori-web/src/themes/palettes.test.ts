/**
 * The two bases × six accents (design-system redesign §3, §5): every check in
 * the contrast check, for all 12 pairs, plus the catalog's
 * own shape. These are the app's only palettes; retired ids are migrated
 * (store/view.test.ts) and never reach the CSS.
 *
 * Thresholds follow WCAG 2.x AA: body text and accent text 4.5:1 (1.4.3),
 * controls, the accent fill and the input outline 3:1 (1.4.11); the divider
 * is held *faint*, between 1.15 and 1.6.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, test } from 'vitest';
import { ALL_THEME_NAMES, BASE_ACCENTS, RETIRED_THEMES, THEMES, THEME_NAMES, type ThemeName } from './catalog';
import { contrastRatio, oklch, parseColor, parseThemeBlocks, relativeLuminance, type Rgb } from './contrast';

// vscode.css is not a palette: it maps tokens onto the editor's own theme
// (ide/vscodeTheme.ts), so there is no fixed colour here to hold to a floor.
const DIR = join(__dirname);
const files = readdirSync(DIR).filter((f) => f.endsWith('.css') && f !== 'vscode.css');
const blocks: Record<string, Record<string, string>> = {};
for (const f of files) Object.assign(blocks, parseThemeBlocks(readFileSync(join(DIR, f), 'utf8')));

function color(theme: ThemeName, token: string, over?: Rgb): Rgb {
  const parsed = parseColor(blocks[theme][token], over);
  if (!parsed) throw new Error(`${theme} --${token} (${blocks[theme][token]}) is not a colour`);
  return parsed;
}

const AA_TEXT = 4.5;
const AA_UI = 3;

describe('the catalog', () => {
  test('is exactly the twelve light-<accent> and dark-<accent> ids, and the CSS names the same twelve', () => {
    expect(THEME_NAMES).toHaveLength(12);
    for (const mode of ['light', 'dark']) {
      for (const accent of BASE_ACCENTS) expect(THEMES[`${mode}-${accent}` as ThemeName].mode).toBe(mode);
    }
    expect(Object.keys(blocks).sort()).toEqual([...ALL_THEME_NAMES].sort());
  });

  test('the accents are exactly the six decided, with no yellow, green or red', () => {
    expect([...BASE_ACCENTS]).toEqual(['iris', 'sky', 'teal', 'ember', 'rose', 'graphite']);
  });

  test('every retired id maps to a live palette of the same mode and is never itself a live id', () => {
    for (const [old, survivor] of Object.entries(RETIRED_THEMES)) {
      expect(THEME_NAMES).toContain(survivor);
      expect(THEME_NAMES).not.toContain(old);
      expect(THEMES[survivor].mode).toBe(old.endsWith('-light') || ['paper', 'porcelain', 'ink'].includes(old) ? 'light' : 'dark');
    }
    expect(Object.keys(RETIRED_THEMES)).toHaveLength(59);
  });

  test('the :root default is Dark Iris, so an unstyled root paints the same as system-dark', () => {
    expect(readFileSync(join(DIR, 'dark.css'), 'utf8')).toMatch(/:root,\s*\[data-theme='dark-iris'\]/);
  });
});

const SURFACES = ['bg', 'bg-bar', 'bg-sheet', 'bg-raised', 'bg-overlay', 'bg-sunken'] as const;
const NEW_REQUIRED = [...SURFACES, 'fg', 'fg-muted', 'fg-faint', 'line', 'edge', 'hover', 'control-edge',
  'elev-bar', 'elev-sheet', 'elev-raised', 'elev-overlay',
  'glass-fill', 'glass-border', 'elev-glass', 'glass-card-fill', 'glass-card-border', 'elev-glass-card', 'accent', 'accent-fill', 'on-accent', 'accent-text', 'accent-bg',
  'listening', 'thinking', 'speaking', 'ok', 'error', 'you', 'muted', 'find', 'find-current'];
/** The phase 1 bridge, deleted in phase 14: no palette may declare them again. */
const RETIRED = ['border', 'border-strong', 'shadow-float', 'shadow-sheet', 'shadow-dialog', 'shadow-panel',
  'frame-from', 'frame-to'];
const CHROMA_CAP: Record<'dark' | 'light', number> = { dark: 0.135, light: 0.17 };
const BASE_STATES = ['listening', 'thinking', 'speaking', 'error', 'ok'];

describe.each(THEME_NAMES)('%s', (theme) => {
  const mode = THEMES[theme].mode;
  const t = blocks[theme];
  const surface = (s: string) => color(theme, s);
  /** --line / --edge composited on a surface */
  const onSurface = (token: string, s: string) => color(theme, token, surface(s));

  test('declares the new vocabulary', () => {
    for (const token of NEW_REQUIRED) expect(t, `--${token}`).toHaveProperty(token);
  });

  test('never declares a retired bridge name', () => {
    for (const token of RETIRED) expect(t, `--${token}`).not.toHaveProperty(token);
  });

  test('the base is the mode the catalog claims', () => {
    const lum = relativeLuminance(surface('bg'));
    if (mode === 'light') expect(lum).toBeGreaterThan(0.6);
    else expect(lum).toBeLessThan(0.05);
  });

  test('the three text levels hold 4.5:1 on base, bar, sheet, raised, overlay and well', () => {
    for (const s of SURFACES) {
      for (const token of ['fg', 'fg-muted', 'fg-faint']) {
        expect(contrastRatio(surface(token), surface(s)), `--${token} on --${s}`).toBeGreaterThanOrEqual(AA_TEXT);
      }
    }
  });

  test('the five state colours hold 4.5:1 as text on sheet and raised', () => {
    for (const s of ['bg-sheet', 'bg-raised']) {
      for (const token of BASE_STATES) {
        expect(contrastRatio(surface(token), surface(s)), `--${token} on --${s}`).toBeGreaterThanOrEqual(AA_TEXT);
      }
    }
  });

  test('accent text holds 4.5:1 on base, bar, sheet, raised and overlay', () => {
    for (const s of ['bg', 'bg-bar', 'bg-sheet', 'bg-raised', 'bg-overlay']) {
      expect(contrastRatio(surface('accent-text'), surface(s)), `--accent-text on --${s}`).toBeGreaterThanOrEqual(AA_TEXT);
    }
  });

  test('primary text and accent text hold 4.5:1 on the selection tint', () => {
    const tint = color(theme, 'accent-bg', surface('bg-sheet'));
    expect(contrastRatio(surface('fg'), tint), '--fg on the tint').toBeGreaterThanOrEqual(AA_TEXT);
    expect(contrastRatio(surface('accent-text'), tint), '--accent-text on the tint').toBeGreaterThanOrEqual(AA_TEXT);
  });

  test('the selection tint is the accent fill at 14%', () => {
    const m = t['accent-bg'].match(/^rgba\((\d+),\s*(\d+),\s*(\d+),\s*0\.14\)$/);
    expect(m, '--accent-bg must be rgba(r, g, b, 0.14)').not.toBeNull();
    expect(m!.slice(1, 4).map(Number)).toEqual([...surface('accent-fill')]);
  });

  test('the label on an accent-filled button holds 4.5:1', () => {
    expect(contrastRatio(surface('on-accent'), surface('accent-fill'))).toBeGreaterThanOrEqual(AA_TEXT);
  });

  test('the accent fill holds 3:1 against base, sheet and raised (a control, the focus ring)', () => {
    for (const s of ['bg', 'bg-sheet', 'bg-raised']) {
      expect(contrastRatio(surface('accent-fill'), surface(s)), `--accent-fill on --${s}`).toBeGreaterThanOrEqual(AA_UI);
    }
  });

  test('the input outline holds 3:1 against the well and every surface an input sits on', () => {
    for (const s of ['bg-sunken', 'bg', 'bg-sheet', 'bg-raised', 'bg-overlay']) {
      expect(contrastRatio(surface('control-edge'), surface(s)), `--control-edge on --${s}`).toBeGreaterThanOrEqual(AA_UI);
    }
  });

  test('the field fill is the surface it sits on, so the outline and the ink hold on every level', () => {
    for (const s of ['bg', 'bg-sheet', 'bg-raised', 'bg-overlay', 'bg-sunken']) {
      expect(contrastRatio(surface('control-edge'), surface(s)), `--control-edge on a field over --${s}`).toBeGreaterThanOrEqual(AA_UI);
      expect(contrastRatio(surface('fg'), surface(s)), `--fg on a field over --${s}`).toBeGreaterThanOrEqual(AA_TEXT);
    }
  });

  test('the divider stays deliberately faint: 1.15 to 1.6 on bar, sheet and raised', () => {
    for (const s of ['bg-bar', 'bg-sheet', 'bg-raised']) {
      const ratio = contrastRatio(onSurface('line', s), surface(s));
      expect(ratio, `--line on --${s}`).toBeGreaterThanOrEqual(1.15);
      expect(ratio, `--line on --${s}`).toBeLessThanOrEqual(1.6);
    }
  });

  test('chroma is capped so no accent turns loud', () => {
    expect(oklch(surface('accent-text')).C, 'accent text').toBeLessThanOrEqual(CHROMA_CAP[mode]);
    expect(oklch(surface('accent-fill')).C, 'accent fill').toBeLessThanOrEqual(CHROMA_CAP[mode]);
  });

  test('surface levels step up calmly (about 0.03 lightness each) and dark never reaches pure black', () => {
    if (mode === 'dark') {
      const L = ['bg', 'bg-bar', 'bg-sheet', 'bg-raised', 'bg-overlay'].map((s) => oklch(surface(s)).L);
      expect(L[0]).toBeGreaterThan(0.1);
      for (let i = 1; i < L.length; i++) {
        expect(L[i], `level ${i} above level ${i - 1}`).toBeGreaterThan(L[i - 1]);
        expect(L[i] - L[i - 1], `step ${i}`).toBeLessThanOrEqual(0.045);
      }
    } else {
      // light: sheet, raised and overlay are all white, told apart by edge and shadow
      for (const s of ['bg-sheet', 'bg-raised', 'bg-overlay']) expect(blocks[theme][s]).toBe('#ffffff');
    }
  });

  test('find highlights leave --fg readable', () => {
    for (const token of ['find', 'find-current']) {
      expect(contrastRatio(surface('fg'), surface(token)), `--fg on --${token}`).toBeGreaterThanOrEqual(AA_TEXT);
    }
  });
});

// -- text on frosted glass (design §4.5): flat-colour arithmetic over what can sit behind an overlay --
describe.each(BASE_ACCENTS.map((a) => [a] as const))('glass contrast, accent %s', (accent) => {
  for (const base of ['dark', 'light'] as const) {
    const theme = `${base}-${accent}` as ThemeName;
    const fill = (token: string, over: Rgb): Rgb => color(theme, token, over);
    /** the mean of a gradient's stops, composited on the overlay under it */
    const cardOver = (over: Rgb): Rgb => {
      const stops = [...blocks[theme]['glass-card-fill'].matchAll(/rgba\([^)]+\)/g)].map((m) => parseColor(m[0], over)!);
      return stops[0].map((c, i) => Math.round((c + stops[1][i]) / 2)) as unknown as Rgb;
    };
    const fg = (t: string) => color(theme, t);

    test(`${theme}: primary and body text pass AA on glass over the app's own surfaces`, () => {
      for (const behind of ['bg', 'bg-sheet'] as const) {
        const glass = fill('glass-fill', color(theme, behind));
        for (const t of ['fg', 'fg-muted']) {
          expect(contrastRatio(fg(t), glass), `--${t} on glass over --${behind}`).toBeGreaterThanOrEqual(AA_TEXT);
        }
      }
    });

    test(`${theme}: inside a glass card, secondary text steps up to body text and passes AA`, () => {
      for (const behind of ['bg', 'bg-sheet'] as const) {
        const card = cardOver(fill('glass-fill', color(theme, behind)));
        // glass.css maps --fg-faint to --fg-muted inside a card, so the body colour is what is read
        expect(contrastRatio(fg('fg-muted'), card), `--fg-muted on a card over --${behind}`).toBeGreaterThanOrEqual(AA_TEXT);
      }
    });
  }

  test(`${accent}: dark glass over the light scratchpad fails, which is why glass.ts forces it solid`, () => {
    const light = `light-${accent}` as ThemeName;
    const pad = color(light, 'bg-raised');
    const glass = color(`dark-${accent}` as ThemeName, 'glass-fill', pad);
    const body = color(`dark-${accent}` as ThemeName, 'fg-muted');
    expect(contrastRatio(body, glass)).toBeLessThan(AA_TEXT);
  });
});
