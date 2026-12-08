#!/usr/bin/env node
/** Theme screenshots against the built-in fixtures — no backend, ever.
 *
 *   vite --host 127.0.0.1 --port 5181 --strictPort      (this worktree's dev server)
 *   node scripts/verify-themes.mjs <out-dir> <shot> [theme ...]
 *
 * <shot> is one of: home, home-phone, appearance, appearance-phone.
 * FIXTURE=voice-listening (or any dev fixture) picks the state; idle by default.
 * Every context blocks WebSockets and the backend paths, exactly like
 * verify-appearance.mjs, so a run never reaches (or competes with) the
 * owner's live app. The view store is seeded through localStorage, the same
 * door a real saved choice uses.
 */
import { mkdirSync } from 'node:fs';
import { chromium } from 'playwright';

const origin = process.env.THEMES_PREVIEW_URL || 'http://127.0.0.1:5181';
const [out, kind, ...themes] = process.argv.slice(2);
if (!out || !kind || !themes.length) throw new Error('usage: verify-themes.mjs <out-dir> <shot> <theme ...>');
mkdirSync(out, { recursive: true });
const phone = kind.endsWith('-phone');
const route = kind.startsWith('home') ? '/' : '/settings/appearance';
const errors = [];
const browser = await chromium.launch();
try {
  for (const theme of themes) {
    const context = await browser.newContext({
      viewport: phone ? { width: 390, height: 844 } : { width: 1500, height: 940 },
      isMobile: phone, hasTouch: phone, deviceScaleFactor: phone ? 2 : 1,
    });
    await context.routeWebSocket('**/*', () => {});
    await context.route('**/*', (r) => {
      const url = new URL(r.request().url());
      if (url.origin !== origin || /^\/(api|ws|audio|attach|lease-check)(\/|$)/.test(url.pathname)) return r.abort();
      return r.continue();
    });
    // any id works, new or retired (cherry, paper, material-lime, follow:tide):
    // the stored value goes through the same migration a real saved choice does
    await context.addInitScript(({ theme }) => {
      localStorage.setItem('vori.view.v1', JSON.stringify({ theme, zoom: 1, livingMark: 'orbital' }));
    }, { theme });
    const page = await context.newPage();
    page.on('pageerror', (e) => errors.push(`${theme}: ${e.message}`));
    await page.goto(`${origin}${route}?fixture=${process.env.FIXTURE || 'voice-idle'}`);
    await page.waitForTimeout(1500);
    await page.evaluate(() => document.fonts.ready);
    // on a phone the face lives on Home's second pane
    if (route === '/' && phone) {
      await page.getByLabel(/^pane 2 of 2/).click();
      await page.waitForTimeout(800);
    }
    const painted = await page.evaluate(() => document.documentElement.dataset.theme);
    const file = `${out}/${kind}-${theme.replace(/[^a-z0-9-]/g, '_')}.png`;
    await page.screenshot({ path: file, animations: 'disabled' });
    console.log(`${theme} -> ${painted}  ${file}`);
    await context.close();
  }
} finally {
  await browser.close();
}
if (errors.length) console.log('page errors:\n' + errors.join('\n'));
