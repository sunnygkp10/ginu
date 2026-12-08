#!/usr/bin/env node
/**
 * The face sphere under every state colour, and where the face sits in it.
 * No backend (verify-serve.mjs).
 *
 *   node scripts/verify-sphere-states.mjs <out-dir> <name>
 *
 * For Rose and Iris on both bases, and each voice state that has its own
 * colour (listening, thinking, speaking, paused, reconnecting), writes
 * <out-dir>/<name>-<base>-<accent>-<state>.png (the nucleus and dial) and
 * one contact sheet, <out-dir>/<name>-states-sheet.png: a row per palette,
 * a column per state.
 *
 * It also MEASURES the face. The glyph's ink is found by shooting the
 * nucleus twice, with the face and with it hidden, and differencing the two
 * images; the ink's bounding box is then compared with the centre of the
 * circle on both axes. A text box says nothing about where the ink is, and
 * these glyphs come from a fallback font, so pixels are the only honest
 * measure. Printed per state: the offset of the whole face and of the eye
 * row from the circle's centre, in CSS pixels (+x right, +y down).
 */
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withVerifyApp, injectState } from './verify-serve.mjs';

const [out, name] = process.argv.slice(2);
if (!out || !name) throw new Error('usage: verify-sphere-states.mjs <out-dir> <name>');
mkdirSync(out, { recursive: true });
const worktree = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const THEMES = ['light-rose', 'light-iris', 'dark-rose', 'dark-iris'];
const STATES = ['listening', 'thinking', 'speaking', 'paused', 'reconnecting'];
const SCALE = 3;   // device pixels per CSS pixel, so the measure resolves a third of a pixel

await withVerifyApp({
  worktree, route: '/', fixture: 'voice-idle',
}, async ({ browser, origin }) => {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: SCALE });
  await context.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await context.route(/\/(api\/|lease-check|attach|scratch-img|page\/)/, (r) => r.abort());
  const page = await context.newPage();
  await page.goto(`${origin}/?fixture=voice-idle`);
  await page.waitForSelector('[data-nucleus]', { state: 'attached', timeout: 20000 });
  await injectState(page, { slices: {} }).catch(() => {});
  const differ = await context.newPage();

  const setState = (theme, state) => page.evaluate(async ({ theme, state }) => {
    const { useView } = await import('/src/store/view.ts');
    const { sliceStores } = await import('/src/store/slices.ts');
    const { useLive } = await import('/src/store/live.ts');
    useView.getState().set({ theme, livingMark: 'orbital' });
    const session = sliceStores.session.getState();
    window.__v = (window.__v ?? 1) + 1;
    session.apply({ ...session.data, activity: state === 'reconnecting' ? 'listening' : state }, window.__v);
    useLive.setState({ conn: state === 'reconnecting' ? 'reconnecting' : 'open' });
    await document.fonts.ready;
  }, { theme, state });
  const face = () => page.locator('svg[aria-label="the living mark"]').locator('xpath=..').locator('[aria-label^="Ginu is"]');
  const circle = () => page.evaluate(() => {
    const r = document.querySelector('[data-nucleus]').getBoundingClientRect();
    return { cx: r.x + r.width / 2, cy: r.y + r.height / 2, r: r.width / 2 };
  });

  const rows = [];
  for (const theme of THEMES) {
    for (const state of STATES) {
      await setState(theme, state);
      await page.waitForTimeout(300);
      const c = await circle();
      const pad = c.r * 0.9;
      const clip = { x: Math.round(c.cx - c.r - pad), y: Math.round(c.cy - c.r - pad), width: Math.round(2 * (c.r + pad)), height: Math.round(2 * (c.r + pad)) };
      // the face blinks for 140ms every 3s: shoot only while the resting glyph is up
      let glyph, withFace;
      for (let i = 0; i < 6; i++) {
        glyph = await face().textContent();
        withFace = await page.screenshot({ clip, animations: 'disabled' });
        if ((await face().textContent()) === glyph && (state === 'paused' || !glyph.includes('−'))) break;
        await page.waitForTimeout(400);
      }
      await face().evaluate((el) => { el.style.visibility = 'hidden'; });
      const without = await page.screenshot({ clip, animations: 'disabled' });
      await face().evaluate((el) => { el.style.visibility = ''; });
      const file = `${out}/${name}-${theme}-${state}.png`;
      await page.screenshot({ path: file, clip, animations: 'disabled' });

      const ink = await differ.evaluate(async ({ a, b }) => {
        const load = (src) => new Promise((ok) => { const im = new Image(); im.onload = () => ok(im); im.src = src; });
        const [ia, ib] = await Promise.all([load(a), load(b)]);
        const cv = document.createElement('canvas');
        cv.width = ia.width; cv.height = ia.height;
        const g = cv.getContext('2d', { willReadFrequently: true });
        g.drawImage(ia, 0, 0); const da = g.getImageData(0, 0, cv.width, cv.height).data;
        g.drawImage(ib, 0, 0); const db = g.getImageData(0, 0, cv.width, cv.height).data;
        const hit = (x, y) => { const i = (y * cv.width + x) * 4; return Math.abs(da[i] - db[i]) + Math.abs(da[i + 1] - db[i + 1]) + Math.abs(da[i + 2] - db[i + 2]) > 40; };
        const box = (x0, x1) => {
          let l = Infinity, r = -1, t = Infinity, bt = -1;
          for (let y = 0; y < cv.height; y++) for (let x = x0; x < x1; x++) if (hit(x, y)) { l = Math.min(l, x); r = Math.max(r, x); t = Math.min(t, y); bt = Math.max(bt, y); }
          return r < 0 ? null : { l, r: r + 1, t, b: bt + 1 };
        };
        const all = box(0, cv.width);
        if (!all) return null;
        // the eyes are the outer glyphs: the left third of the ink is one eye
        const eye = box(all.l, Math.round(all.l + (all.r - all.l) * 0.3));
        return { all, eye };
      }, { a: `data:image/png;base64,${withFace.toString('base64')}`, b: `data:image/png;base64,${without.toString('base64')}` });
      if (!ink) { console.log(`${theme} ${state}: no ink found`); continue; }
      const css = (v, origin0) => origin0 + v / SCALE;
      const fx = css((ink.all.l + ink.all.r) / 2, clip.x) - c.cx;
      const fy = css((ink.all.t + ink.all.b) / 2, clip.y) - c.cy;
      const ey = css((ink.eye.t + ink.eye.b) / 2, clip.y) - c.cy;
      const fmt = (v) => (v >= 0 ? '+' : '') + v.toFixed(2);
      console.log(`${theme} ${state.padEnd(12)} ${glyph}  r=${c.r.toFixed(1)}  ink ${((ink.all.r - ink.all.l) / SCALE).toFixed(1)}x${((ink.all.b - ink.all.t) / SCALE).toFixed(1)}  face dx ${fmt(fx)} dy ${fmt(fy)}  eyes dy ${fmt(ey)}`);
      rows.push({ theme, state, file });
    }
  }

  const sheet = await context.newPage();
  await sheet.setViewportSize({ width: STATES.length * 220, height: THEMES.length * 220 });
  await sheet.setContent(`<body style="margin:0;display:grid;grid-template-columns:repeat(${STATES.length},220px)">${
    rows.map((r) => `<img src="data:image/png;base64,${readFileSync(r.file).toString('base64')}">`).join('')
  }<style>img{width:220px;height:220px;display:block}</style></body>`);
  await sheet.screenshot({ path: `${out}/${name}-states-sheet.png` });
  await context.close();
});
