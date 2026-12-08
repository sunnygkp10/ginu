#!/usr/bin/env node
/**
 * C1 — the Ginu logo as film assets, exported from the REAL app lockup
 * (components/GinuLockup.tsx as the Home header renders it, Light Iris theme),
 * not redrawn: the DOM is screenshotted with every background made transparent.
 *
 *   ginu-lockup@3x.png     face + GINU (Syncopate) + beta tag, transparent
 *   ginu-face@3x.png       the face alone, transparent
 *   (and the same at @12x, for scaling in an edit)
 *
 * Refuses to export unless the face, name and beta tag are all present, the
 * theme is Light Iris, and the beta tag sits 1px (±0.25) clear of the U's
 * right edge — the locked spacing.
 *
 * Usage: node scripts/film-logo-assets.mjs [--base http://localhost:5173]
 * (needs a dev server, like film-captures.mjs). The SVGs are built separately
 * by scripts/film-logo-svg.py from the same measurements.
 */
import { chromium } from 'playwright';
import { mkdirSync, writeFileSync } from 'node:fs';

const OUT = new URL('../out/film-assets/', import.meta.url).pathname;
const args = process.argv.slice(2);
const BASE = args.includes('--base') ? args[args.indexOf('--base') + 1] : 'http://localhost:5173';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();
const PAD = 2;
let measures;
for (const scale of [3, 12]) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: scale, colorScheme: 'light' });
  await context.addInitScript(() => localStorage.setItem('vori.view.v1', JSON.stringify({ theme: 'light-iris' })));
  const page = await context.newPage();
  await page.goto(`${BASE}/?fixture=film-home-listening`, { waitUntil: 'networkidle' });
  await page.waitForSelector('[data-ginu-beta]');
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(500);
  const m = await page.evaluate(() => {
    const box = (k) => { const e = document.querySelector(`[data-ginu-${k}]`); const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; };
    const name = document.querySelector('[data-ginu-name]');
    const ls = parseFloat(getComputedStyle(name).letterSpacing) || 0;
    return { face: box('face'), name: box('name'), beta: box('beta'), ls, theme: document.documentElement.dataset.theme };
  });
  const uRight = m.name.x + m.name.w - m.ls;
  const clear = m.beta.x - uRight;
  if (m.theme !== 'light-iris') throw new Error(`theme is ${m.theme}, not light-iris`);
  if (Math.abs(clear - 1) > 0.25) throw new Error(`beta tag is ${clear.toFixed(2)}px clear of the U, expected 1px`);
  measures = { ...m, uRight, clear };
  // transparent everywhere: only the lockup's own ink is left
  await page.addStyleTag({ content: '*{background:transparent !important;box-shadow:none !important;}[data-ginu-beta]{background:rgba(194,68,10,0.08) !important;}' });
  const clipOf = (...bs) => {
    const x0 = Math.min(...bs.map((b) => b.x)) - PAD, y0 = Math.min(...bs.map((b) => b.y)) - PAD;
    const x1 = Math.max(...bs.map((b) => b.x + b.w)) + PAD, y1 = Math.max(...bs.map((b) => b.y + b.h)) + PAD;
    return { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
  };
  await page.screenshot({ path: `${OUT}ginu-lockup@${scale}x.png`, omitBackground: true, clip: clipOf(m.face, m.name, m.beta) });
  await page.evaluate(() => document.querySelectorAll('[data-ginu-name],[data-ginu-beta]').forEach((e) => (e.style.visibility = 'hidden')));
  await page.screenshot({ path: `${OUT}ginu-face@${scale}x.png`, omitBackground: true, clip: clipOf(m.face) });
  await context.close();
}
await browser.close();
writeFileSync(`${OUT}measurements.json`, JSON.stringify(measures, null, 2));
console.log('exported', JSON.stringify({ clear: measures.clear }));
