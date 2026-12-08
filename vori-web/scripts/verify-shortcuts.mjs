#!/usr/bin/env node
/** Browser-only review. Start this worktree's Vite with --strictPort.
 * Usage: node vori-web/scripts/verify-shortcuts.mjs http://[::1]:5173 [output]
 * No app socket, API, audio, pairing or live settings access is allowed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/shortcuts-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/settings/shortcuts`);
  await page.evaluate(async () => {
    const { useSettings } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.reviewCalls = [];
    connection.act = (name, params, cb) => { window.reviewCalls.push({ name, params }); cb?.(true, '', {}); };
    // the list comes from the local key registry; the server only stores overrides
    useSettings.getState().apply({ ...useSettings.getState().data, keybindings: { version: 1, overrides: {}, dropped: [] } }, -1);
    useWiredStore.getState().setFromHello({ settings: 1 }, ['set_keybinding', 'reset_keybinding', 'reset_all_keybindings'], [], undefined, []);
    useLive.getState().setConn('live');
  });
  await page.getByRole('heading', { name: 'Keyboard shortcuts', exact: true }).waitFor();
  const root = page.locator('.shortcuts-screen');
  assert.ok(await root.locator('kbd').count() >= 8, 'the registry rows render');
  await page.getByRole('button', { name: 'about Shortcuts' }).click();
  assert.match(await page.getByRole('dialog').innerText(), /where to change them/);
  await page.keyboard.press('Escape');
  const check = async (label) => {
    await page.waitForTimeout(250); // allow the existing 220ms responsive chrome transition to settle
    const overflow = await root.evaluate((el) => {
      const box = el.getBoundingClientRect();
      return [...el.querySelectorAll('*')].filter((node) => node.getClientRects().length && getComputedStyle(node).position !== 'absolute').filter((node) => {
        const b = node.getBoundingClientRect(); return b.left < box.left - 1 || b.right > box.right + 1;
      }).map((node) => `${node.tagName}.${node.className}`);
    });
    assert.deepEqual(overflow, [], `horizontal overflow: ${label}`);
    const targets = root.locator('button:not(:disabled), input:not(:disabled), select:not(:disabled), a, kbd');
    for (let i = 0; i < await targets.count(); i++) {
      await targets.nth(i).scrollIntoViewIfNeeded();
      const box = await targets.nth(i).boundingBox();
      assert.ok(box && box.y >= 0 && box.y + box.height <= page.viewportSize().height + 1, `unreachable item ${i}: ${label}`);
    }
  };
  const capture = async (name) => {
    const { width } = page.viewportSize();
    const height = await root.evaluate((el) => Math.ceil(el.scrollHeight) + 200);
    await page.setViewportSize({ width, height: Math.max(height, 1100) });
    await page.waitForTimeout(250);
    await root.screenshot({ path: `${out}/${name}.png` });
    await page.setViewportSize({ width, height: 1100 });
  };
  const review = async (view, prepare = async () => {}) => {
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: 'dark-iris' }); });
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 1100 }); await page.waitForTimeout(250); await prepare(); await check(`${view} ${width}px`);
      if ([390, 1440].includes(width)) await capture(`${view}-${width}`);
    }
    await page.setViewportSize({ width: 390, height: 1100 });
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ zoom: 1.5 }); });
    await page.waitForTimeout(250); await prepare(); await check(`${view} 150% text`); assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--type-scale').trim()), '1.5'); await capture(`${view}-390-large-text`);
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ zoom: 1 }); });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    assert.equal(await root.evaluate((el) => [...el.querySelectorAll('*')].some((node) => getComputedStyle(node).transitionDuration.split(',').some((duration) => parseFloat(duration) > 0))), false);
    await page.setViewportSize({ width: 1440, height: 1100 });
    for (const theme of ['light-iris', 'dark-teal', 'light-sky']) {
      await page.evaluate(async (name) => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: name }); }, theme);
      await page.waitForTimeout(250); await prepare(); await check(`${view} ${theme}`); assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme); await capture(`${view}-${theme}`);
    }
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    results.push(`${view}: no horizontal overflow; all controls/reference items reachable at 320, 390, 768, 1024, 1440px; 150% type at390; reduced motion; four theme captures.`);
  };

  await review('reference');
  await root.getByRole('searchbox').fill('zzzz');
  assert.match(await root.getByRole('status').innerText(), /No shortcuts match/);
  await review('empty');
  await page.evaluate(async () => {
    const { useWiredStore } = await import('/src/store/wired.ts');
    useWiredStore.setState({ acts: new Set() });
  });
  assert.match(await root.innerText(), /not wired to a backend/);
  await review('unavailable');
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name !== 'navigate_report')), []);
  assert.deepEqual(errors, []);
  results.push('Empty and unavailable views passed; zero settings acts (navigation reports acknowledged locally) and zero browser JavaScript errors. Four theme captures produced.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2));
  console.log(results.join('\n'));
} finally { await browser.close(); }
