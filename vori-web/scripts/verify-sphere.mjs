#!/usr/bin/env node
/**
 * The face sphere on Home's overview, per palette, no backend
 * (verify-serve.mjs).
 *
 *   node scripts/verify-sphere.mjs <out-dir> <name> [--width 390] [--themes light-rose,dark-iris]
 *
 * Writes <out-dir>/<name>-<base>-<accent>.png (the whole screen) and
 * <out-dir>/<name>-<base>-<accent>-close.png (the nucleus and dial), then
 * <out-dir>/<name>-sheet.png, every close-up on one page, and prints the
 * painted colours of the sphere and of the ground under it. All twelve
 * palettes at 1440 by default. --width below 768 is a phone (touch, 2x): the
 * overview is Home's second pane there, reached by scrolling the pane track,
 * never by pressing anything. FIXTURE=voice-thinking (or any dev fixture)
 * picks the voice state; idle (listening) by default.
 */
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withVerifyApp, injectState } from './verify-serve.mjs';

const args = process.argv.slice(2);
const flag = (n, d) => { const i = args.indexOf(`--${n}`); return i >= 0 ? args.splice(i, 2)[1] : d; };
const width = Number(flag('width', 1440));
const only = flag('themes', '');
const [out, name] = args;
if (!out || !name) throw new Error('usage: verify-sphere.mjs <out-dir> <name> [--width 390] [--themes a,b]');
mkdirSync(out, { recursive: true });
const worktree = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const phone = width < 768;
const ALL = ['light', 'dark'].flatMap((b) => ['iris', 'sky', 'teal', 'ember', 'rose', 'graphite'].map((a) => `${b}-${a}`));
const themes = only ? only.split(',') : ALL;

const rec = (label, status, role, extra = {}) => ({
  label, status, role, model: 'sonnet', task: `Work on ${label}.`, result: '', summary: '',
  harvest_note: '', tail: [], session_id: '', pid: 1, base_branch: 'main', base_commit: 'abc1234',
  branch: `task/${label}`, head_commit: '', dirty_files: 0, commits: 0, transcript_path: '',
  worktree_path: '', spawned_at: Math.floor(Date.now() / 1000) - 240, updated_at: Math.floor(Date.now() / 1000) - 30,
  blocked_since: 0, question: '', dependents: 0, irreversible_pending: false, tool_uses: 4,
  narrate: false, schema_version: 1, ...extra,
});
const agents = Object.fromEntries([
  rec('scoring', 'running', 'specialist'),
  rec('refunds', 'running', 'specialist'),
  rec('review', 'running', 'reviewer'),
  rec('report', 'blocked', 'lead', { question: 'Which week?', blocked_since: Math.floor(Date.now() / 1000) - 90 }),
].map((r) => [r.label, r]));

await withVerifyApp({ worktree, route: '/', fixture: process.env.FIXTURE || 'voice-idle' }, async ({ browser, origin }) => {
  const errors = [];
  const context = await browser.newContext({
    viewport: { width, height: phone ? 844 : 900 }, isMobile: phone, hasTouch: phone, deviceScaleFactor: phone ? 2 : 1,
  });
  await context.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await context.route(/\/(api\/|lease-check|attach|scratch-img|page\/)/, (r) => r.abort());
  const page = await context.newPage();
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(`${origin}/?fixture=${encodeURIComponent(process.env.FIXTURE || 'voice-idle')}`);
  await page.waitForTimeout(1200);
  await injectState(page, { slices: { agents: { agents, scratchpad: {} }, agents_live: { agents } } }).catch(async (e) => {
    console.log(`inject: ${e.message.split('\n')[0]}`);
  });
  await page.waitForSelector('[data-nucleus]', { state: 'attached', timeout: 15000 }).catch(async (e) => {
    await page.screenshot({ path: `${out}/${name}-debug.png` });
    throw e;
  });
  // a phone shows one pane at a time: bring the overview's into view by
  // scrolling the track it sits in
  const toOverview = () => page.evaluate(() => {
    for (let el = document.querySelector('[data-nucleus]')?.parentElement; el; el = el.parentElement) {
      if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible') {
        el.scrollTo({ left: el.scrollWidth, behavior: 'instant' });
        return true;
      }
    }
    return false;
  });
  for (const theme of themes) {
      await page.evaluate(async ({ theme }) => {
        const { useView } = await import('/src/store/view.ts');
        useView.getState().set({ theme, livingMark: 'orbital' });
        await document.fonts.ready;
      }, { theme });
      if (phone) await toOverview();
      await page.waitForTimeout(phone ? 700 : 350);
      const info = await page.evaluate(() => {
        const n = document.querySelector('[data-nucleus]');
        if (!n) return null;
        const r = n.getBoundingClientRect();
        const probe = document.createElement('div');
        document.body.appendChild(probe);
        const read = (v) => { probe.style.color = `var(${v})`; return getComputedStyle(probe).color; };
        const vals = Object.fromEntries(['--sphere-top', '--sphere-mid', '--sphere-bottom', '--home-glow', '--bg-sheet', '--accent', '--listening']
          .map((v) => [v, read(v)]));
        probe.remove();
        return { painted: document.documentElement.dataset.theme, box: { x: r.x, y: r.y, w: r.width, h: r.height }, vals };
      });
      if (!info) { console.log(`${theme}: no nucleus on the page`); continue; }
      await page.screenshot({ path: `${out}/${name}-${theme}.png`, animations: 'disabled' });
      const { x, y, w, h } = info.box;
      const pad = w * 1.1;
      await page.screenshot({
        path: `${out}/${name}-${theme}-close.png`, animations: 'disabled',
        clip: { x: Math.max(0, x - pad), y: Math.max(0, y - pad), width: Math.min(w + 2 * pad, width - Math.max(0, x - pad)), height: h + 2 * pad },
      });
      console.log(`${theme} -> ${info.painted} ${JSON.stringify(info.vals)}`);
  }
  // the contact sheet: every close-up on one page
  const cols = Math.min(6, themes.length);
  const sheet = await context.newPage();
  await sheet.setViewportSize({ width: cols * 260, height: Math.ceil(themes.length / cols) * 260 });
  await sheet.setContent(`<body style="margin:0;display:grid;grid-template-columns:repeat(${cols},260px)">${
    themes.map((t) => `<img src="data:image/png;base64,${readFileSync(`${out}/${name}-${t}-close.png`).toString('base64')}">`).join('')
  }<style>img{width:260px;height:260px;display:block;object-fit:cover}</style></body>`);
  await sheet.screenshot({ path: `${out}/${name}-sheet.png` });
  await context.close();
  if (errors.length) console.log('page errors:\n' + [...new Set(errors)].join('\n'));
});
