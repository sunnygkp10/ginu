/**
 * WCAG 2.x contrast arithmetic for the theme files. Pure functions over the
 * literal colour formats the palettes use (`#rgb`, `#rrggbb`, `rgb()`,
 * `rgba()`); nothing here reads the DOM, so the palette test can run the
 * same maths against every CSS file without a browser.
 */

export type Rgb = readonly [number, number, number];

export function parseColor(value: string, over?: Rgb): Rgb | null {
  const v = value.trim();
  if (v.startsWith('#')) {
    let hex = v.slice(1);
    if (hex.length === 3) hex = hex.split('').map((c) => c + c).join('');
    if (!/^[0-9a-fA-F]{6}$/.test(hex)) return null;
    return [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16)) as unknown as Rgb;
  }
  const m = v.match(/^rgba?\(([^)]+)\)$/);
  if (!m) return null;
  const parts = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
  if (parts.length < 3 || parts.some(Number.isNaN)) return null;
  const [r, g, b] = parts;
  const a = parts[3] ?? 1;
  // translucent tokens only mean something once composited on a surface
  if (a < 1 && !over) return null;
  const base = over ?? [0, 0, 0];
  return [r, g, b].map((c, i) => Math.round(c * a + base[i] * (1 - a))) as unknown as Rgb;
}

export function relativeLuminance([r, g, b]: Rgb): number {
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

export function contrastRatio(a: Rgb, b: Rgb): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  const [hi, lo] = la >= lb ? [la, lb] : [lb, la];
  return (hi + 0.05) / (lo + 0.05);
}

/** Every `--token: value;` pair inside `[data-theme='<id>'] { … }`, keyed
 *  by theme id. Only the literal declarations — `var()` references (the
 *  shadows) are kept verbatim and simply won't parse as colours. */
export function parseThemeBlocks(css: string): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {};
  const block = /\[data-theme='([\w-]+)'\]\s*\{([^}]*)\}/g;
  for (const m of css.matchAll(block)) {
    const tokens: Record<string, string> = {};
    for (const d of m[2].matchAll(/--([\w-]+):\s*([^;]+);/g)) tokens[d[1]] = d[2].trim();
    out[m[1]] = tokens;
  }
  return out;
}

/** Evaluate `color-mix(in srgb, var(--a) N%, var(--b))` — the one shape the
 *  frame-gradient stops take — against a theme's own tokens. sRGB mixing is
 *  a straight per-channel blend, which is what the browser does for
 *  `in srgb`; anything else returns null rather than guessing. */
export function resolveMix(value: string, tokens: Record<string, string>): Rgb | null {
  const m = value.match(/^color-mix\(in srgb,\s*var\(--([\w-]+)\)\s+(\d+(?:\.\d+)?)%,\s*var\(--([\w-]+)\)\)$/);
  if (!m || !tokens[m[1]] || !tokens[m[3]]) return null;
  const a = parseColor(tokens[m[1]]);
  const b = parseColor(tokens[m[3]]);
  if (!a || !b) return null;
  const t = Number(m[2]) / 100;
  return [0, 1, 2].map((i) => Math.round(a[i] * t + b[i] * (1 - t))) as unknown as Rgb;
}

/** Perceptual distance between two colours in OKLab (Björn Ottosson's
 *  matrices). About 0.02 is a just-noticeable step; the palette test uses
 *  it to keep a colour that must read as *different* — the user's transcript
 *  lines against vori's — from landing on top of another token. */
export function deltaE(a: Rgb, b: Rgb): number {
  const lab = ([r, g, b]: Rgb) => {
    const lin = (c: number) => {
      const s = c / 255;
      return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    };
    const [lr, lg, lb] = [lin(r), lin(g), lin(b)];
    const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
    const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
    const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
    return [
      0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
      1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
      0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
    ];
  };
  const p = lab(a);
  const q = lab(b);
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
}

/** OKLCH lightness and chroma of a colour (same matrices as deltaE). The two
 *  new bases are held to a chroma cap so no accent ever turns loud, and to a
 *  lightness step between surface levels so the levels stay calm. */
export function oklch([r, g, b]: Rgb): { L: number; C: number } {
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const [lr, lg, lb] = [lin(r), lin(g), lin(b)];
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  return { L: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, C: Math.hypot(a, bb) };
}
