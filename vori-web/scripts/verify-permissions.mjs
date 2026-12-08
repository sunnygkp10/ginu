#!/usr/bin/env node
/** Browser-only review. Start this worktree's Vite with --strictPort.
 * Usage: node vori-web/scripts/verify-permissions.mjs http://[::1]:5173 [output]
 * No app socket, API, audio, pairing or live settings access is allowed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/permissions-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/settings/permissions`);
  await page.evaluate(async () => {
    const { usePermissions } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.reviewCalls = [];
    connection.act = (name, params, cb) => { window.reviewCalls.push({ name, params }); cb?.(true, '', {}); };
    usePermissions.getState().apply({ pending: [], mode: 'bypassPermissions', standing_grants: ['Read(/Users/reviewer/work/voice-assistant/**)', 'Bash(pnpm test:*)'], server_grants: ['local-workspace'], tool_grants: ['mcp__workspace__read_file', 'mcp__workspace__list_directory'] }, -1);
    useWiredStore.getState().setFromHello({ permissions: 1 }, [], [], undefined, []);
    useLive.getState().setConn('live');
  });
  await page.getByRole('heading', { name: 'Permission baselines', exact: true }).waitFor();
  const root = page.locator('.permissions-screen');
  const check = async (label) => {
    await page.waitForTimeout(250); // allow the existing 220ms responsive chrome transition to settle
    const overflow = await root.evaluate((el) => {
      const box = el.getBoundingClientRect();
      return [...el.querySelectorAll('*')].filter((node) => node.getClientRects().length && getComputedStyle(node).position !== 'absolute').filter((node) => {
        const b = node.getBoundingClientRect(); return b.left < box.left - 1 || b.right > box.right + 1;
      }).map((node) => `${node.tagName}.${node.className}`);
    });
    assert.deepEqual(overflow, [], `horizontal overflow: ${label}`);
    const targets = root.locator('button:not(:disabled), input:not(:disabled):not([type=hidden]), select:not(:disabled), textarea:not(:disabled), a, li, dd');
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
  const review = async (view) => {
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: 'dark-iris' }); });
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 1100 }); await check(`${view} ${width}px`);
      if ([390, 1440].includes(width)) await capture(`${view}-${width}`);
    }
    await page.setViewportSize({ width: 390, height: 1100 });
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ zoom: 1.5 }); });
    await check(`${view} 150% text`); await capture(`${view}-390-large-text`);
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--type-scale').trim()), '1.5');
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ zoom: 1 }); });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    assert.equal(await root.evaluate((el) => [...el.querySelectorAll('*')].some((node) => getComputedStyle(node).transitionDuration.split(',').some((duration) => parseFloat(duration) > 0))), false);
    await page.setViewportSize({ width: 1440, height: 1100 });
    for (const theme of ['light-iris', 'dark-teal', 'light-sky']) {
      await page.evaluate(async (name) => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: name }); }, theme);
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme);
      await check(`${view} ${theme}`); await capture(`${view}-${theme}`);
    }
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    results.push(`${view}: no horizontal overflow; all controls/reference items reachable at 320, 390, 768, 1024, 1440px; 150% type at390; reduced motion; four theme captures.`);
  };
  assert.match(await root.innerText(), /Full access/);
  assert.equal(await root.locator('li').count(), 5);
  await page.getByRole('button', { name: 'about Permissions' }).click();
  assert.match(await page.getByRole('dialog').innerText(), /read-only/);
  await page.keyboard.press('Escape');
  await review('grants');
  await page.evaluate(async () => {
    const { usePermissions } = await import('/src/store/slices.ts');
    usePermissions.getState().apply({ ...usePermissions.getState().data, mode: 'acceptEdits' }, -1);
  });
  assert.match(await root.innerText(), /Custom mode/);
  assert.match(await root.innerText(), /acceptEdits/);
  await review('custom');
  await page.evaluate(async () => {
    const { usePermissions } = await import('/src/store/slices.ts');
    usePermissions.getState().apply({ pending: [], mode: '', standing_grants: [] }, -1);
  });
  assert.equal(await root.getByText('None reported', { exact: true }).count(), 3);
  await review('empty');
  await page.evaluate(async () => {
    const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set() });
  });
  assert.match(await root.innerText(), /not wired to a backend/);
  await review('unavailable');
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name !== 'navigate_report')), []);
  assert.deepEqual(errors, []);
  results.push('Exact mode and all grants preserved; help opens/closes; no permission acts; navigation reports acknowledged locally; zero JavaScript errors.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2));
  console.log(results.join('\n'));
} finally { await browser.close(); }
