#!/usr/bin/env node
/**
 * The two bases (Light, Dark) and their six accents each — twelve palettes,
 * ids `light-<accent>` and `dark-<accent>` (design-system redesign §3, §5).
 *
 *   node scripts/gen-base-themes.mjs     # write src/themes/light.css and dark.css
 *
 * Values are contrast-checked; the
 * contrast and chroma checks live in src/themes/palettes.test.ts. Each block
 * carries the new vocabulary (--bg-bar, --bg-sheet, --bg-overlay, --line,
 * --edge, --hover, --control-edge, --band, --scrim, --elev-*) and nothing
 * else: the phase 1 bridge (--border, --border-strong, --shadow-float,
 * --shadow-sheet) was deleted in phase 14, and nothing may bring it back.
 *
 * Generated, then committed. Edit the table here and re-run; never
 * hand-edit the CSS.
 */
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';

const OUT = new URL('../src/themes/', import.meta.url).pathname;

const BASES = {
  dark: {
    bg: '#0b0c0e', bar: '#111215', sheet: '#131417', raised: '#1b1c20', overlay: '#222429', well: '#0e0f12',
    fg: '#e8eaee', muted: '#b4bac4', faint: '#868b95',
    line: 'rgba(255, 255, 255, 0.12)', edge: 'rgba(255, 255, 255, 0.06)', hover: 'rgba(255, 255, 255, 0.06)',
    control: '#6e727c',
    band: 'rgba(255, 255, 255, 0.04)', scrim: 'rgba(0, 0, 0, 0.45)',
    listening: '#7fcfae', thinking: '#8fb0d6', speaking: '#e2c07a', ok: '#8fc79f', error: '#ee8f86',
    elevBar: '0 1px 0 rgba(255, 255, 255, 0.05), 0 8px 20px -10px rgba(0, 0, 0, 0.9)',
    elevSheet: 'none', elevRaised: 'none', elevOverlay: 'none',
    // frosted glass (design §4.5): fills, hairlines and the lit top edge
    glassFill: 'rgba(24, 25, 32, 0.55)', glassBorder: 'rgba(255, 255, 255, 0.09)',
    elevGlass: 'inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 18px 40px -16px rgba(0, 0, 0, 0.55)',
    glassCardFill: 'linear-gradient(180deg, rgba(255, 255, 255, 0.075), rgba(255, 255, 255, 0.035))',
    glassCardBorder: 'rgba(255, 255, 255, 0.10)',
    elevGlassCard: 'inset 0 1px 0 rgba(255, 255, 255, 0.06)',
    // the sphere (§4.4): the ground it sits on, lifted into a ball and lit from
    // the top left. Every stop starts from --home-glow (index.css: the centre
    // of Home's glow, the sheet with 6% of the accent), made lighter or darker
    // with the palette's own ink — so the body carries the ground's colour
    // and no more, and agrees with whichever state colour the face and its
    // halo are wearing. Its ring is neutral ink too (Orbital.tsx). It used
    // to be 16 to 34% of the accent over --bg, --bg-raised and --bg-overlay,
    // none of which is under it: a coloured coin on the pane, clashing with
    // every state colour that was not the accent's own.
    sphere: ['color-mix(in srgb, var(--fg) 17%, var(--home-glow))', 'color-mix(in srgb, var(--fg) 5%, var(--home-glow))', 'color-mix(in srgb, var(--bg) 45%, var(--home-glow))'],
    scheme: 'dark',
  },
  light: {
    bg: '#f3f4f7', bar: '#ffffff', sheet: '#ffffff', raised: '#ffffff', overlay: '#ffffff', well: '#f6f7f9',
    fg: '#14161a', muted: '#454a55', faint: '#666c79',
    line: 'rgba(20, 25, 40, 0.1)', edge: 'rgba(20, 25, 40, 0.06)', hover: 'rgba(20, 25, 40, 0.05)',
    control: '#888d98',
    band: 'rgba(20, 25, 40, 0.035)', scrim: 'rgba(20, 25, 40, 0.28)',
    listening: '#1c7556', thinking: '#3a668f', speaking: '#85600f', ok: '#2a6e41', error: '#b3322e',
    elevBar: 'none',
    elevSheet: '0 4px 14px rgba(20, 25, 40, 0.07), 0 1px 3px rgba(20, 25, 40, 0.04)',
    elevRaised: '0 1px 2px rgba(20, 25, 40, 0.05)',
    elevOverlay: '0 12px 32px rgba(20, 25, 40, 0.14), 0 2px 6px rgba(20, 25, 40, 0.06)',
    glassFill: 'rgba(255, 255, 255, 0.72)', glassBorder: 'rgba(20, 25, 40, 0.08)',
    elevGlass: 'inset 0 1px 0 rgba(255, 255, 255, 0.8), 0 12px 32px rgba(20, 25, 40, 0.14), 0 2px 6px rgba(20, 25, 40, 0.06)',
    glassCardFill: 'linear-gradient(180deg, rgba(255, 255, 255, 0.70), rgba(255, 255, 255, 0.45))',
    glassCardBorder: 'rgba(20, 25, 40, 0.08)',
    elevGlassCard: 'inset 0 1px 0 rgba(255, 255, 255, 0.9)',
    sphere: ['var(--bg-raised)', 'color-mix(in srgb, var(--fg) 2%, var(--home-glow))', 'color-mix(in srgb, var(--fg) 9%, var(--home-glow))'],
    scheme: 'light',
  },
};

// accent: [text, fill, on-fill]
const ACCENTS = {
  dark: {
    iris: ['#a3b0f2', '#8792e6', '#0b0c0e'],
    sky: ['#8dbbe8', '#6fa6dc', '#0b0c0e'],
    teal: ['#7ecbbb', '#5fb5a4', '#0b0c0e'],
    ember: ['#ec9c74', '#e2844f', '#0b0c0e'],
    rose: ['#ee9bab', '#e07c91', '#0b0c0e'],
    graphite: ['#c8cdd7', '#d3d7df', '#0b0c0e'],
  },
  light: {
    iris: ['#4452b5', '#4f5cc4', '#ffffff'],
    sky: ['#1f62a6', '#2a6db5', '#ffffff'],
    teal: ['#0e6b60', '#14776b', '#ffffff'],
    ember: ['#a8440a', '#b44d14', '#ffffff'],
    rose: ['#ad2c50', '#b6365a', '#ffffff'],
    graphite: ['#383d47', '#2d3139', '#ffffff'],
  },
};

const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const hex = (c) => '#' + c.map((x) => Math.round(x).toString(16).padStart(2, '0')).join('');
const mix = (fg, a, bg) => { const f = rgb(fg), b = rgb(bg); return hex(f.map((x, i) => x * a + b[i] * (1 - a))); };
const lin = (c) => { const s = c / 255; return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
const lum = (h) => { const [r, g, b] = rgb(h).map(lin); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const cr = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

/** Find highlights: the fill laid over the sheet, as strong as it can be while
 *  --fg still reads on it at 4.6:1 (the test asks 4.5). */
function findColours(B, fill) {
  let a = 0.4;
  while (a > 0.02 && cr(B.fg, mix(fill, a, B.sheet)) < 4.6) a -= 0.01;
  return [mix(fill, a * 0.55, B.sheet), mix(fill, a, B.sheet)];
}

function block(mode, name, B, [text, fill, on]) {
  const [fr, fg, fb] = rgb(fill);
  const [find, current] = findColours(B, fill);
  const rootDefault = mode === 'dark' && name === 'iris' ? `/* Dark Iris is also the :root default: what an element with no data-theme in
 * scope paints, and what index.html's pre-paint falls back to. */\n:root,\n` : '';
  return `${rootDefault}[data-theme='${mode}-${name}'] {
  color-scheme: ${B.scheme};
  /* surfaces */
  --bg: ${B.bg};
  --bg-bar: ${B.bar};
  --bg-sheet: ${B.sheet};
  --bg-raised: ${B.raised};
  --bg-overlay: ${B.overlay};
  --bg-sunken: ${B.well};
  /* text, three levels */
  --fg: ${B.fg};
  --fg-muted: ${B.muted};
  --fg-faint: ${B.faint};
  /* divider, edge, hover, input outline */
  --line: ${B.line};
  --edge: ${B.edge};
  --hover: ${B.hover};
  --control-edge: ${B.control};
  /* modal: header and footer band tint, and the dim behind it (design §4.6) */
  --band: ${B.band};
  --scrim: ${B.scrim};
  /* elevation */
  --elev-bar: ${B.elevBar};
  --elev-sheet: ${B.elevSheet};
  --elev-raised: ${B.elevRaised};
  --elev-overlay: ${B.elevOverlay};
  /* frosted glass on overlays and the cards inside them (design §4.5); painted only by glass.css */
  --glass-fill: ${B.glassFill};
  --glass-border: ${B.glassBorder};
  --elev-glass: ${B.elevGlass};
  --glass-card-fill: ${B.glassCardFill};
  --glass-card-border: ${B.glassCardBorder};
  --elev-glass-card: ${B.elevGlassCard};
  /* the face sphere: top, middle and bottom stop (design §4.4) */
  --sphere-top: ${B.sphere[0]};
  --sphere-mid: ${B.sphere[1]};
  --sphere-bottom: ${B.sphere[2]};
  /* accent: ${name} */
  --accent: ${fill};
  --accent-fill: ${fill};
  --on-accent: ${on};
  --accent-text: ${text};
  --accent-bg: rgba(${fr}, ${fg}, ${fb}, 0.14);
  --you: ${text};
  /* state colours: fixed per base, never the accent */
  --listening: ${B.listening};
  --thinking: ${B.thinking};
  --speaking: ${B.speaking};
  --ok: ${B.ok};
  --error: ${B.error};
  --muted: ${B.error};
  --find: ${find};
  --find-current: ${current};
}
`;
}

for (const mode of ['dark', 'light']) {
  const B = BASES[mode];
  const head = `/* ${mode === 'dark' ? 'Dark' : 'Light'} base, six accents (design-system redesign §3, §5): ${mode}-iris, ${mode}-sky,
 * ${mode}-teal, ${mode}-ember, ${mode}-rose, ${mode}-graphite. GENERATED by
 * scripts/gen-base-themes.mjs — edit the table there, never this file.
 * These are the app's only palettes (retired ids migrate; see themes/catalog.ts). */
`;
  const body = Object.entries(ACCENTS[mode]).map(([n, a]) => block(mode, n, B, a)).join('\n');
  writeFileSync(join(OUT, `${mode}.css`), head + '\n' + body);
}
console.log('gen-base-themes: wrote dark.css and light.css');
