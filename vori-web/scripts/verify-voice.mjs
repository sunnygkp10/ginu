#!/usr/bin/env node
/** Browser-only review. Start this worktree's Vite with --strictPort.
 * Usage: node vori-web/scripts/verify-voice.mjs http://[::1]:5173 [output]
 * No app socket, API, audio, pairing or live settings access is allowed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/voice-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/settings/voice`);
  await page.evaluate(async () => {
    const { useSettings, useMachine } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.reviewCalls = []; window.reviewReject = false; window.reviewHold = false;
    window.voiceFixture = { ...useSettings.getState().data, voice: 'bm_lewis', tone: 'warm', verbosity: 'normal', speed: { current: 1.2, min: 0.8, max: 2, step: 0.1, default: 1.2 }, adaptive: { eagerness: 0.8, pause_floor_ms: 245, pause_floor_prior_ms: 300 } };
    useSettings.getState().apply(window.voiceFixture, -1);
    useMachine.getState().apply({ ...useMachine.getState().data, input_device: 'Studio microphone — USB audio interface' }, -1);
    connection.act = (name, params, cb) => {
      window.reviewCalls.push({ name, params });
      const acknowledge = () => {
        if (window.reviewReject && name !== 'navigate_report') { cb?.(false, 'Simulated voice setting failure. Try again.', {}); return; }
        const next = structuredClone(useSettings.getState().data);
        if (name === 'set_voice') next.voice = params.voice;
        if (name === 'set_speed') next.speed.current = Math.round((next.speed.current + params.delta * next.speed.step) * 10) / 10;
        if (name === 'set_tone') next.tone = params.tone;
        if (name === 'set_eagerness') next.adaptive.eagerness = params.value;
        useSettings.getState().apply(next, -1); cb?.(true, '', {});
      };
      if (window.reviewHold && name !== 'navigate_report') window.reviewAcknowledge = acknowledge; else acknowledge();
    };
    window.voiceActs = ['set_voice', 'play_sample', 'set_speed', 'set_tone', 'set_eagerness'];
    useWiredStore.getState().setFromHello({ settings: 1, machine: 1 }, window.voiceActs, [], undefined, []);
    useLive.getState().setConn('live');
  });
  await page.getByRole('heading', { name: 'Choose a voice', exact: true }).waitFor();
  const root = page.locator('.voice-screen');
  const check = async (label) => {
    await page.waitForTimeout(250); // allow the existing 220ms responsive chrome transition to settle
    const overflow = await root.evaluate((el) => {
      const box = el.getBoundingClientRect();
      return [...el.querySelectorAll('*')].filter((node) => node.getClientRects().length && getComputedStyle(node).position !== 'absolute').filter((node) => {
        const b = node.getBoundingClientRect(); return b.left < box.left - 1 || b.right > box.right + 1;
      }).map((node) => `${node.tagName}.${node.className}`);
    });
    assert.deepEqual(overflow, [], `horizontal overflow: ${label}`);
    const targets = root.locator(':is(button:not(:disabled), input:not(:disabled):not([type=hidden]), select:not(:disabled), textarea:not(:disabled), a, li, dd):visible');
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
  const tab = (name) => page.getByRole('tab', { name, exact: true });
  const patience = () => page.getByRole('slider', { name: 'Patience', exact: true });
  assert.equal(await page.getByRole('radio', { name: 'Lewis', exact: true }).isChecked(), true);
  assert.equal(await page.getByRole('group', { name: 'Voice', exact: true }).getByRole('radio').count(), 11);
  await page.getByRole('button', { name: 'Play sample of Bella', exact: true }).click();
  assert.equal(await page.getByRole('radio', { name: 'Lewis', exact: true }).isChecked(), true);
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'play_sample').at(-1)), { name: 'play_sample', params: { voice: 'af_bella' } });
  await page.evaluate(() => { window.reviewHold = true; });
  await page.getByRole('radio', { name: 'Heart', exact: true }).click();
  assert.equal(await page.getByRole('radio', { name: 'Lewis', exact: true }).isChecked(), true);
  assert.equal(await page.getByRole('radio', { name: 'Heart', exact: true }).isDisabled(), true);
  await page.evaluate(() => { window.reviewHold = false; window.reviewAcknowledge(); });
  assert.equal(await page.getByRole('radio', { name: 'Heart', exact: true }).isChecked(), true);
  await page.getByRole('button', { name: 'Increase speaking speed' }).click();
  assert.match(await page.getByRole('status', { name: 'Speaking speed' }).innerText(), /1.3/);
  await page.getByRole('button', { name: 'Decrease speaking speed' }).click();
  await page.getByRole('radio', { name: 'Professional', exact: true }).check();
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'set_tone').at(-1)), { name: 'set_tone', params: { tone: 'professional' } });
  await tab('Speaking').focus(); await page.keyboard.press('ArrowRight'); assert.equal(await tab('Listening').getAttribute('aria-selected'), 'true');
  await patience().focus(); await page.keyboard.press('ArrowRight');
  assert.equal(await patience().inputValue(), '0.85');
  assert.equal(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'set_eagerness').length), 0);
  await tab('Speaking').click(); await tab('Listening').click(); assert.equal(await patience().inputValue(), '0.85');
  await page.evaluate(() => { window.reviewReject = true; });
  await page.getByRole('button', { name: 'Apply patience' }).click();
  assert.match(await root.getByRole('alert').innerText(), /Simulated/); assert.equal(await patience().inputValue(), '0.85');
  await page.evaluate(() => { window.reviewReject = false; });
  await page.getByRole('button', { name: 'Apply patience' }).click();
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'set_eagerness').at(-1)), { name: 'set_eagerness', params: { value: 0.85 } });
  await patience().focus(); await page.keyboard.press('ArrowRight'); await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal(await patience().inputValue(), '0.85');
  await tab('Listening').focus(); await page.keyboard.press('Home'); assert.equal(await tab('Speaking').getAttribute('aria-selected'), 'true');
  await page.keyboard.press('End'); assert.equal(await tab('Listening').getAttribute('aria-selected'), 'true');
  await page.getByRole('button', { name: 'about Voice' }).click(); assert.match(await page.getByRole('dialog').innerText(), /without automatic adaptation/); await page.keyboard.press('Escape');
  results.push('Voice selection and sample independence, delayed ack, speed deltas, tone value, keyboard tabs/range, patience apply/cancel, draft retention and rejected change/retry passed with simulated acknowledgments.');
  await review('speaking', () => tab('Speaking').click());
  await review('listening', () => tab('Listening').click());
  await review('listening-error', async () => {
    await tab('Listening').click(); await patience().focus(); await page.keyboard.press('End');
    await page.evaluate(() => { window.reviewReject = true; }); await page.getByRole('button', { name: 'Apply patience' }).click();
  });
  await page.evaluate(async () => { window.reviewReject = false; const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ acts: new Set() }); });
  await review('speaking-read-only', () => tab('Speaking').click());
  await review('listening-read-only', () => tab('Listening').click());
  await page.evaluate(async () => {
    const { useSettings } = await import('/src/store/slices.ts');
    useSettings.getState().apply({ ...window.voiceFixture, voice: 'server-added-voice', tone: 'server-added-tone', speed: { current: 0 }, adaptive: { eagerness: 0 }, verbosity: '' }, -1);
    const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set(['settings']), acts: new Set(window.voiceActs) });
  });
  await review('speaking-unreported', () => tab('Speaking').click());
  await review('listening-unreported', () => tab('Listening').click());
  await page.evaluate(async () => { const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set() }); });
  await review('unavailable');
  assert.deepEqual(errors, []); results.push('Zero browser JavaScript errors. No real audio playback or backend writes.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2)); console.log(results.join('\n'));
} finally { await browser.close(); }
