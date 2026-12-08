#!/usr/bin/env node
/**
 * Route screenshots at 1440px and 390px into docs/screens/ (pass-one prompt,
 * phase 3; re-run in design-system phase 14).
 *
 *   node scripts/screenshot.mjs --port <P> [--theme dark-iris] [--out <dir>] [route ...]
 *
 * --port is required: point it at YOUR OWN dev server (`pnpm exec vite --port
 * <P> --strictPort` from this worktree's vori-web). 5173 is the user's checkout
 * and shows another tree's code; 8765 serves a stale bundle. Both are refused.
 *
 * --theme paints one palette by setting `data-theme` on <html> after load,
 * the same attribute the app swaps. It never touches the view store, so
 * themeSync sends nothing to the backend and the stored theme is left alone.
 * Without it the page shows whatever the install has stored.
 *
 * No backend, ever: every socket and backend path is blocked and the app
 * boots on the `voice-idle` dev fixture (frontend-arch §7), the same as
 * verify-serve.mjs. The backend's origin allowlist admits only 5173, so a
 * worktree's own server could not reach it anyway; this way a run never
 * competes with the owner's live session.
 */

import { chromium } from 'playwright';
import { mkdirSync } from 'node:fs';

const args = process.argv.slice(2);
const opt = (name) => {
  const i = args.indexOf(name);
  if (i < 0) return undefined;
  const v = args[i + 1];
  args.splice(i, 2);
  return v;
};
const port = Number(opt('--port'));
const theme = opt('--theme');
const OUT = opt('--out') ?? new URL('../../docs/screens/', import.meta.url).pathname;
if (!Number.isInteger(port) || port <= 0) {
  console.error('screenshot: --port <P> is required (your own vite server)');
  process.exit(2);
}
if (port === 5173 || port === 8765) {
  console.error(`screenshot: refusing :${port} — it does not serve this worktree's code`);
  process.exit(2);
}
mkdirSync(OUT, { recursive: true });

const routes = args.length ? args : ['/', '/agents', '/tasks', '/projects', '/memory',
  '/extensions/agents', '/extensions/workflows', '/shell', '/settings'];

const browser = await chromium.launch();
try {
  for (const route of routes) {
    const slug = (route === '/' ? 'home' : route.replace(/^\//, '').replace(/\//g, '-')) + (theme ? `-${theme}` : '');
    for (const [w, h, tag] of [[1440, 900, 'desktop'], [390, 844, 'phone']]) {
      const phone = w < 768;
      const page = await browser.newPage({ viewport: { width: w, height: h }, isMobile: phone, hasTouch: phone });
      await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
      await page.route(/\/(api\/|lease-check|attach|scratch-img|page\/)/, (r) => r.abort());
      await page.goto(`http://localhost:${port}${route}${route.includes('?') ? '&' : '?'}fixture=voice-idle`, { waitUntil: 'load' });
      if (theme) await page.evaluate((t) => { document.documentElement.dataset.theme = t; }, theme);
      await page.waitForTimeout(1200);
      await page.screenshot({ path: `${OUT}${slug}-${tag}.png` });
      await page.close();
      console.log(`${slug}-${tag}.png`);
    }
  }
} finally {
  await browser.close();
}
