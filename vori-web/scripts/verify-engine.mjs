#!/usr/bin/env node
/** Engine review against THIS worktree's Vite bundle, never the live session.
 * Start Vite on a free port with --strictPort, then:
 * node scripts/verify-engine.mjs [http://127.0.0.1:5173] [output-directory]
 * A separate headless browser blocks the app socket before loading. Settings
 * and acknowledgments are simulated in that browser only. No fixtures are
 * added to the production app and no live server is needed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const origin = process.argv[2] ?? 'http://127.0.0.1:5173';
const out = resolve(process.argv[3] ?? '/tmp/engine-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [];
const results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (error) => errors.push(String(error)));
  // No connection to a server is made for this route. Only Vite's separate
  // HMR socket is allowed, and the app connection is mocked below.
  await page.routeWebSocket('**/ws', (ws) => ws.onMessage(() => {}));
  await page.goto(`${origin}/settings/engine`);
  await page.getByRole('heading', { name: 'Engine', exact: true }).waitFor();
  await page.evaluate(async () => {
    const { useSettings } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.engineReviewCalls = [];
    window.engineReviewReject = false;
    let version = 1;
    const data = structuredClone(useSettings.getState().data);
    data.model = '';
    data.worker_model = '';
    data.worker_cap = { current: 4, default: 4, min: 1, max: 8 };
    data.engine = {
      platform: 'codex', platforms: ['claude', 'codex'],
      availability: [
        { id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated', version: '2.1.261', login: 'claude auth login' },
        { id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '0.154.0', login: 'codex login' },
      ],
      platform_models: { codex: { single_model: null, apex: 'gpt-6-astra' }, claude: { single_model: null, apex: 'fable' } },
      effort_choices: { codex: ['low', 'medium', 'high', 'xhigh', 'max'], claude: [] },
      rows: {
        light: { alias: null, pinned: false, source: 'default', default_model: 'gpt-5.6-luna', default_effort: 'low', effort: null },
        standard: { alias: null, pinned: false, source: 'default', default_model: 'gpt-5.6-terra', default_effort: 'medium', effort: null },
        deep: { alias: null, pinned: false, source: 'default', default_model: 'gpt-6-astra', default_effort: 'high', effort: null },
      },
      cli_version: '0.154.0', mapped_at: null, mapping: { state: 'never', note: null, at: null },
    };
    useSettings.getState().apply(data, version);
    connection.act = (name, params, cb) => {
      window.engineReviewCalls.push({ name, params });
      if (window.engineReviewReject) { cb?.(false, 'Simulated save failure', {}); return; }
      const next = structuredClone(useSettings.getState().data);
      if (name === 'set_engine_row') {
        const row = next.engine.rows[params.tier];
        if ('alias' in params) { row.alias = params.alias || null; row.pinned = Boolean(params.alias); row.source = params.alias ? 'user' : 'default'; }
        if ('effort' in params) row.effort = params.effort || null;
      }
      if (name === 'set_engine_platform') next.engine.platform = params.platform;
      if (name === 'set_worker_cap') next.worker_cap.current = params.value;
      useSettings.getState().apply(next, ++version);
      cb?.(true, '', {});
    };
    useWiredStore.getState().setFromHello({ settings: 1 }, ['set_engine_row', 'set_engine_platform', 'set_worker_cap', 'refresh_engine_status', 'engine_remap', 'cli_login'], [], undefined, []);
    useLive.getState().setConn('live');
  });
  const tab = (name) => page.getByRole('tab', { name, exact: true });
  const model = () => page.getByRole('button', { name: 'gpt-5.6-luna', exact: true });
  await model().click();
  await page.getByRole('textbox', { name: 'light model alias' }).fill('review-model');
  await tab('Workers').click();
  await tab('CLI').click();
  assert.equal(await page.getByRole('textbox').inputValue(), 'review-model');
  await page.getByRole('textbox').press('Enter');
  await page.getByRole('button', { name: 'review-model', exact: true }).waitFor();
  assert.equal(await page.getByRole('img', { name: 'pinned' }).count(), 1);
  await page.getByRole('combobox', { name: 'light reasoning effort' }).selectOption('max');
  assert.equal(await page.getByRole('combobox', { name: 'light reasoning effort' }).inputValue(), 'max');
  const calls = await page.evaluate(() => window.engineReviewCalls);
  assert.deepEqual(calls.at(-1), { name: 'set_engine_row', params: { tier: 'light', effort: 'max' } });
  await page.getByRole('combobox', { name: 'light reasoning effort' }).selectOption('');
  await page.getByRole('button', { name: 'review-model', exact: true }).click();
  await page.getByRole('textbox').fill('');
  await page.getByRole('button', { name: 'save', exact: true }).click();
  await model().waitFor();
  await model().click();
  await page.getByRole('textbox').fill('discard-me');
  await page.getByRole('textbox').press('Escape');
  assert.equal(await page.getByRole('textbox').count(), 0);
  await model().focus();
  await model().press('Enter');
  await page.getByRole('textbox').fill('retry-me');
  await page.evaluate(() => { window.engineReviewReject = true; });
  await page.getByRole('button', { name: 'save', exact: true }).click();
  assert.equal(await page.getByRole('textbox').inputValue(), 'retry-me');
  assert.match(await page.getByRole('alert').innerText(), /Simulated save failure/);
  await page.evaluate(() => { window.engineReviewReject = false; });
  await page.getByRole('button', { name: 'cancel', exact: true }).click();
  await page.getByRole('combobox', { name: 'platform', exact: true }).selectOption('claude');
  assert.equal(await page.getByRole('combobox', { name: /reasoning effort/ }).count(), 0);
  await page.getByRole('combobox', { name: 'platform', exact: true }).selectOption('codex');
  await tab('CLI').focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await tab('Workers').getAttribute('aria-selected'), 'true');
  await page.keyboard.press('End');
  assert.equal(await tab('Runtime').getAttribute('aria-selected'), 'true');
  await page.keyboard.press('Home');
  assert.equal(await tab('CLI').getAttribute('aria-selected'), 'true');
  await tab('Workers').click();
  await page.getByRole('button', { name: 'Increase worker limit' }).click();
  assert.equal(await page.getByRole('status', { name: 'Worker limit' }).innerText(), '5');
  await page.getByRole('button', { name: 'Decrease worker limit' }).click();
  await tab('CLI').click();
  await page.getByRole('button', { name: 'refresh status', exact: true }).click();
  await page.getByRole('button', { name: 'refresh', exact: true }).click();
  await page.evaluate(async () => {
    const { useSettings } = await import('/src/store/slices.ts');
    const state = useSettings.getState();
    const data = structuredClone(state.data);
    data.engine.availability[0].auth = 'unauthenticated';
    state.apply(data, -1);
  });
  assert.equal(await page.getByRole('button', { name: 'sign in', exact: true }).count(), 1);
  await page.getByRole('button', { name: 'sign in', exact: true }).click();
  assert.deepEqual(await page.evaluate(() => window.engineReviewCalls.at(-1)), { name: 'cli_login', params: { platform: 'claude' } });
  // Clear the feedback and return to the initial review state by remounting
  // just Engine through another Settings route (in this headless browser).
  await page.evaluate(async () => {
    const { useSettings } = await import('/src/store/slices.ts');
    const state = useSettings.getState();
    const data = structuredClone(state.data);
    data.engine.availability[0].auth = 'authenticated';
    state.apply(data, -1);
  });
  await page.getByRole('link', { name: /appearance/ }).first().click();
  await page.getByRole('link', { name: /engine/ }).first().click();
  await page.getByRole('heading', { name: 'Models by tier' }).waitFor();
  results.push('Alias Enter/save/clear/Escape/cancel/rejection, draft retention, reasoning set/reset, platform switching, keyboard tabs, worker cap, refresh and sign-in controls: passed with simulated acknowledgments.');

  // Match actual content widths: mobile, just below desktop navigation,
  // narrow desktop, and roomy desktop. Every tab must stay inside its column.
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 1100 });
    for (const name of ['CLI', 'Workers', 'Runtime']) {
      await tab(name).click();
      await page.waitForTimeout(250); // existing enter token is 220ms
      const overflow = await page.locator('.engine-screen').evaluate((root) => {
        const box = root.getBoundingClientRect();
        return [...root.querySelectorAll('*')].filter((el) => el.getClientRects().length && getComputedStyle(el).position !== 'absolute')
          .filter((el) => { const b = el.getBoundingClientRect(); return b.right > box.right + 1 || b.left < box.left - 1; }).map((el) => `${el.tagName}.${el.className}`);
      });
      assert.deepEqual(overflow, [], `overflow at ${width}px on ${name}`);
      // Check the bottom can actually be reached in the scrolling column.
      const panel = page.getByRole('tabpanel', { name });
      await panel.locator('button, dd').last().scrollIntoViewIfNeeded();
      const bottom = await panel.locator('button, dd').last().boundingBox();
      assert.ok(bottom && bottom.y >= 0 && bottom.y + bottom.height <= 1100, `unreachable bottom: ${width} / ${name}`);
      if ([390, 1440].includes(width)) {
        // Expand only the capture height so the scroll container cannot clip
        // the exported image. Responsive checks above use the real viewport.
        const height = await page.locator('.engine-screen').evaluate((el) => Math.ceil(el.getBoundingClientRect().height) + 200);
        await page.setViewportSize({ width, height });
        await page.waitForTimeout(250);
        await page.locator('.engine-screen').screenshot({ path: `${out}/${name.toLowerCase()}-${width}.png` });
        await page.setViewportSize({ width, height: 1100 });
      }
    }
  }
  results.push('CLI, Workers and Runtime at 320, 390, 768, 1024 and 1440 pixels: no horizontal content overflow.');
  await page.setViewportSize({ width: 390, height: 1100 });
  await page.evaluate(() => document.documentElement.style.setProperty('--type-scale', '1.5'));
  for (const name of ['CLI', 'Workers', 'Runtime']) {
    await tab(name).click();
    assert.equal(await page.locator('.engine-screen').evaluate((el) => el.scrollWidth <= el.clientWidth + 1), true, `large text overflow: ${name}`);
  }
  await page.evaluate(() => document.documentElement.style.removeProperty('--type-scale'));
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await tab('CLI').click();
  assert.equal(await tab('CLI').evaluate((el) => getComputedStyle(el).transitionDuration), '0s');
  assert.equal(await model().evaluate((el) => getComputedStyle(el).transitionDuration), '0s');
  results.push('150% semantic type scale at 390 pixels and system reduced motion: passed.');
  await page.setViewportSize({ width: 1440, height: 1400 });
  await page.waitForTimeout(250);
  for (const theme of ['light-iris', 'dark-teal', 'light-sky']) {
    await page.evaluate((theme) => { document.documentElement.dataset.theme = theme; }, theme);
    await page.waitForTimeout(250);
    await page.locator('.engine-screen').screenshot({ path: `${out}/cli-${theme}.png` });
  }
  assert.deepEqual(errors, []);
  results.push('No browser JavaScript errors. Theme screenshots captured for light-iris, dark-teal and light-sky.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2));
  console.log(results.join('\n'));
} finally {
  await browser.close();
}
