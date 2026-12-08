#!/usr/bin/env node
/** Browser-only review. Start this worktree's Vite with --strictPort.
 * Usage: node vori-web/scripts/verify-profile.mjs http://[::1]:5173 [output]
 * No app socket, API, audio, pairing or live settings access is allowed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/profile-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/settings/profile`);
  await page.evaluate(async () => {
    const { useProfile } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.reviewCalls = []; window.reviewReject = false; window.reviewHold = false;
    window.reviewFields = [
      { key: 'name', value: 'Alex Morgan', learned: 'told' },
      { key: 'call_me', value: 'Alex', learned: 'told' },
      { key: 'role', value: 'Independent software developer', learned: 'learned' },
      { key: 'timezone', value: 'America/Denver', learned: 'told' },
      { key: 'current_work', value: 'Building a voice assistant that remembers the context of each project, follows the work and leaves room to think.', learned: 'learned' },
    ];
    useProfile.getState().apply({ fields: window.reviewFields }, -1);
    connection.act = (name, params, cb) => {
      window.reviewCalls.push({ name, params });
      const acknowledge = () => {
        if (window.reviewReject && name.startsWith('profile_')) { cb?.(false, 'Profile is read-only right now. Try again.', {}); return; }
        let fields = useProfile.getState().data.fields;
        if (name === 'profile_set') fields = fields.map((field) => field.key === params.key ? { ...field, value: params.value } : field);
        if (name === 'profile_delete') fields = fields.filter((field) => field.key !== params.key);
        useProfile.getState().apply({ fields }, -1); cb?.(true, '', {});
      };
      if (window.reviewHold && name.startsWith('profile_')) window.reviewAcknowledge = acknowledge; else acknowledge();
    };
    useWiredStore.getState().setFromHello({ profile: 1 }, ['profile_set', 'profile_delete'], [], undefined, []);
    useLive.getState().setConn('live');
  });
  await page.getByRole('heading', { name: 'What Ginu knows about you', exact: true }).waitFor();
  const root = page.locator('.profile-screen');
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
  const review = async (view, prepare = async () => {}) => {
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: 'dark-iris' }); });
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 1100 }); await page.waitForTimeout(250); await prepare(); await check(`${view} ${width}px`);
      if ([390, 1440].includes(width)) await capture(`${view}-${width}`);
    }
    await page.setViewportSize({ width: 390, height: 1100 });
    await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ zoom: 1.5 }); });
    await page.waitForTimeout(250); await prepare(); await check(`${view} 150% text`); await capture(`${view}-390-large-text`);
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--type-scale').trim()), '1.5');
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
  const input = () => page.getByRole('textbox', { name: 'name value' });
  const edit = () => page.getByRole('button', { name: 'Edit name', exact: true });
  await edit().click();
  const columns = await root.locator('.profile-value').evaluateAll((nodes) => nodes.map((node) => node.getBoundingClientRect().left));
  assert.ok(columns.every((left) => Math.abs(left - columns[0]) < 1), 'Editing preserves the shared value column');
  await input().fill('First draft'); await input().press('Tab');
  assert.equal(await input().inputValue(), 'First draft');
  await page.evaluate(async () => {
    const { useProfile } = await import('/src/store/slices.ts');
    useProfile.getState().apply({ fields: [...useProfile.getState().data.fields].reverse() }, -1);
  });
  assert.equal(await input().inputValue(), 'First draft');
  await input().press('Escape'); assert.equal(await input().count(), 0);
  await edit().click(); await input().fill('Saved from keyboard');
  await page.evaluate(() => { window.reviewHold = true; });
  await input().press('Enter');
  assert.equal(await page.getByRole('button', { name: 'Saving…' }).isDisabled(), true);
  assert.equal(await input().isDisabled(), true);
  await page.evaluate(() => { window.reviewHold = false; window.reviewAcknowledge(); });
  await edit().waitFor(); assert.match(await root.innerText(), /Saved from keyboard/);
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'profile_set').at(-1)), { name: 'profile_set', params: { key: 'name', value: 'Saved from keyboard' } });
  await edit().click(); await input().fill('Keep this draft');
  await page.evaluate(() => { window.reviewReject = true; });
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  assert.equal(await input().inputValue(), 'Keep this draft');
  assert.match(await root.getByRole('alert').innerText(), /read-only/);
  await page.evaluate(() => { window.reviewReject = false; });
  await page.getByRole('button', { name: 'Save', exact: true }).click(); await edit().waitFor();
  await page.evaluate(() => { window.reviewReject = true; });
  await page.getByRole('button', { name: 'Delete name' }).click();
  assert.match(await root.getByRole('alert').innerText(), /read-only/);
  await page.evaluate(() => { window.reviewReject = false; });
  await page.getByRole('button', { name: 'Delete name' }).click();
  await page.getByRole('region', { name: 'name', exact: true }).waitFor({ state: 'detached' });
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'profile_delete').at(-1)), { name: 'profile_delete', params: { key: 'name' } });
  await page.evaluate(async () => {
    const { useProfile } = await import('/src/store/slices.ts'); useProfile.getState().apply({ fields: window.reviewFields }, -1);
  });
  await edit().waitFor();
  await page.getByRole('button', { name: 'about Profile' }).click();
  assert.match(await page.getByRole('dialog').innerText(), /failed save keeps it ready to retry/); await page.keyboard.press('Escape');
  results.push('Save by Enter/button, pending acknowledgment, cancel/Escape, blur without saving, broadcasts/reordering, rejected save/retry, rejected deletion/retry and exact field keys passed with simulated acknowledgments.');
  await review('details');
  const prepareEdit = async () => { if (!await input().count()) await edit().click(); await input().fill('An unfinished profile correction'); };
  await review('editing', prepareEdit);
  await review('save-error', async () => {
    await prepareEdit(); await page.evaluate(() => { window.reviewReject = true; });
    await page.getByRole('button', { name: 'Save', exact: true }).click();
  });
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await page.evaluate(async () => {
    window.reviewReject = false;
    const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ acts: new Set() });
  });
  await review('read-only');
  await page.evaluate(async () => {
    const { useProfile } = await import('/src/store/slices.ts'); useProfile.getState().apply({ fields: [] }, -1);
    const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ acts: new Set(['profile_set', 'profile_delete']) });
  });
  await review('empty');
  await page.evaluate(async () => {
    const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set() });
  });
  await review('unavailable');
  assert.deepEqual(errors, []);
  results.push('Zero browser JavaScript errors. All backend activity was simulated inside this browser.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2));
  console.log(results.join('\n'));
} finally { await browser.close(); }
