#!/usr/bin/env node
/** Browser-only review. Start this worktree's Vite with --strictPort.
 * Usage: node vori-web/scripts/verify-connections.mjs http://[::1]:5173 [output]
 * No app socket, API, audio, pairing or live settings access is allowed. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/connections-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch();
const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => errors.push(String(e)));
  const socketAttempts = [];
  await page.routeWebSocket('**/*', (ws) => { socketAttempts.push(ws.url()); ws.onMessage(() => {}); });
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.addInitScript(() => {
    if (sessionStorage.getItem('connections-review-seeded')) return;
    sessionStorage.setItem('connections-review-seeded', 'yes');
    localStorage.setItem('vori.view.v1', JSON.stringify({ machines: [
      { name: 'Studio Mac', url: 'https://studio.example.invalid' },
      { name: 'Build Mac', url: 'https://build.example.invalid' },
    ], activeMachine: 'Studio Mac' }));
  });
  const inject = async () => page.evaluate(async () => {
    const { useSession } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.reviewCalls = []; window.reviewReject = false; window.reviewHold = false;
    useSession.getState().apply({ ...useSession.getState().data, remote: { state: 'off', capability: '', remaining_s: 0 } }, -1);
    useLive.setState({ pairing: null });
    connection.act = (name, params, cb) => {
      window.reviewCalls.push({ name, params });
      const acknowledge = () => {
        if (window.reviewReject && name === 'session_command') { cb?.(false, 'Simulated remote failure. Try again.', {}); return; }
        if (name === 'session_command' && params.name === 'remote') {
          if (params.arg === 'off') { useLive.setState({ pairing: null }); useSession.getState().apply({ ...useSession.getState().data, remote: { state: 'off', capability: '', remaining_s: 0 } }, -1); }
          else if (params.arg.startsWith('extend ')) { const current = useSession.getState().data; useSession.getState().apply({ ...current, remote: { ...current.remote, remaining_s: current.remote.remaining_s + parseInt(params.arg.slice(7)) * 60 } }, -1); }
          else useLive.setState({ pairing: { url: 'https://pair.example.invalid/review-only', passcode: '246810' } });
        }
        cb?.(true, '', {});
      };
      if (window.reviewHold && name === 'session_command') window.reviewAcknowledge = acknowledge; else acknowledge();
    };
    useWiredStore.getState().setFromHello({ session: 1 }, ['session_command'], [], undefined, []);
    useLive.getState().setConn('live');
  });
  await page.goto(`${origin}/settings/connections`); await inject();
  await page.getByRole('heading', { name: 'Remote connections', exact: true }).waitFor();
  const root = page.locator('.connections-screen');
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
      await page.setViewportSize({ width, height: 1100 }); await page.waitForTimeout(250); await prepare(); await check(`${view} ${width}px`); assert.equal(await page.getByRole('region', { name: 'Saved machines', exact: true }).count(), width < 768 ? 0 : 1, 'Structural machine management is hidden on phones');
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
  const reloadAfter = async (click) => { await Promise.all([page.waitForEvent('load'), click()]); await inject(); await page.getByRole('heading', { name: 'Remote connections', exact: true }).waitFor(); };
  const migrated = await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); return { machines: useView.getState().machines, active: useView.getState().activeMachine }; });
  assert.equal(migrated.machines.find((machine) => machine.id === migrated.active)?.url, 'https://studio.example.invalid');
  assert.notEqual(migrated.active, 'Studio Mac');
  await page.getByRole('button', { name: 'Add machine', exact: true }).click(); assert.match(await root.getByRole('alert').innerText(), /Enter a name/);
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill('Studio Mac');
  await page.getByRole('textbox', { name: 'Server address' }).fill('javascript:alert(1)');
  await page.getByRole('button', { name: 'Add machine', exact: true }).click(); assert.match(await root.getByRole('alert').innerText(), /HTTP or HTTPS/);
  await page.getByRole('textbox', { name: 'Server address' }).fill('https://third.example.invalid/Ginu');
  await page.getByRole('button', { name: 'Add machine', exact: true }).click();
  assert.equal(await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); return useView.getState().activeMachine; }), migrated.active);
  await reloadAfter(() => page.getByRole('button', { name: 'Switch to Studio Mac at https://third.example.invalid/Ginu', exact: true }).click());
  assert.equal(await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); const s = useView.getState(); return s.machines.find((row) => row.id === s.activeMachine)?.url; }), 'https://third.example.invalid/Ginu');
  await page.getByRole('button', { name: 'Remove Studio Mac at https://studio.example.invalid', exact: true }).click();
  assert.equal(await page.getByText('https://studio.example.invalid', { exact: true }).count(), 0);
  await reloadAfter(() => page.getByRole('button', { name: 'Remove Studio Mac at https://third.example.invalid/Ginu', exact: true }).click());
  assert.equal(await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); return useView.getState().activeMachine; }), '');
  await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ activeMachine: 'missing-review-id' }); });
  const attemptsBefore = socketAttempts.length; await page.reload();
  await page.getByText('Saved machine unreachable', { exact: true }).waitFor();
  assert.equal(socketAttempts.slice(attemptsBefore).filter((url) => /\/ws(?:[?#]|$)/.test(url)).length, 0, 'An unresolved ID opens no app socket');
  await reloadAfter(() => page.getByRole('button', { name: 'Stay on this machine', exact: true }).click());
  results.push('Legacy selection migration, name/address validation, save without switching, same-name machine switch/remove by ID, explicit active removal, and refused-ID recovery passed in browser-local storage. No unresolved binding opened a socket.');
  const remote = async (state, capability = '', extras = {}) => page.evaluate(async ({ state, capability, extras }) => {
    const { useSession } = await import('/src/store/slices.ts'); const { useLive } = await import('/src/store/live.ts');
    useLive.setState({ pairing: null }); useSession.getState().apply({ ...useSession.getState().data, remote: { state, capability, remaining_s: state === 'connected' || state === 'dropped' ? 3600 : 0, ...extras } }, -1);
  }, { state, capability, extras });
  const open = () => page.getByRole('button', { name: 'Open connection', exact: true });
  const custom = () => page.getByRole('textbox', { name: 'Open custom duration', exact: true });
  await custom().fill('15m'); assert.equal(await open().isDisabled(), true); assert.match(await root.getByRole('alert').innerText(), /30 minutes to 12 hours/);
  await custom().fill('1h30'); await page.evaluate(() => { window.reviewReject = true; }); await open().click(); assert.match(await root.getByRole('alert').innerText(), /Simulated remote failure/); assert.equal(await custom().inputValue(), '1h30');
  await page.evaluate(() => { window.reviewReject = false; window.reviewHold = true; }); await open().click(); assert.equal(await page.getByRole('button', { name: 'Opening…' }).isDisabled(), true);
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'session_command').at(-1)), { name: 'session_command', params: { name: 'remote', arg: '90m' } });
  await page.evaluate(() => { window.reviewHold = false; window.reviewAcknowledge(); }); await page.getByText('246810', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Close pairing window' }).click(); await open().waitFor();
  await review('ready');
  await review('invalid-duration', async () => { await custom().fill('15m'); });
  await page.getByRole('combobox', { name: 'Open duration' }).selectOption('60'); assert.equal(await custom().inputValue(), '');
  await open().click(); await page.getByText('246810', { exact: true }).waitFor();
  await review('pairing');
  await remote('connected', 'display');
  await page.evaluate(async () => { const { useLive } = await import('/src/store/live.ts'); useLive.setState({ pairing: { url: 'https://pair.example.invalid/stale', passcode: '000000' } }); });
  assert.equal(await page.getByText('000000', { exact: true }).count(), 0);
  await page.getByRole('textbox', { name: 'Extend custom duration' }).fill('1h30'); await page.getByRole('button', { name: 'Extend', exact: true }).click();
  assert.deepEqual(await page.evaluate(() => window.reviewCalls.filter((call) => call.name === 'session_command').at(-1)), { name: 'session_command', params: { name: 'remote', arg: 'extend 90m' } });
  await review('connected');
  await remote('dropped', 'audio_only'); await review('reconnecting');
  await page.evaluate(() => { window.reviewReject = true; });
  await review('disconnect-error', async () => { await page.getByRole('button', { name: 'Disconnect', exact: true }).click(); });
  await page.evaluate(() => { window.reviewReject = false; }); await page.getByRole('button', { name: 'Disconnect', exact: true }).click(); await open().waitFor();
  await remote('burned'); await review('closed-window');
  await remote('off', '', { relay_health: { state: 'degraded', reason: 'The relay is temporarily unreachable.' } }); await review('relay-degraded');
  await page.evaluate(async () => { const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ acts: new Set() }); });
  await remote('connected', 'display'); await review('read-only');
  await page.evaluate(async () => { const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set() }); });
  await review('unavailable');
  await page.getByRole('button', { name: 'about Connections' }).click(); assert.match(await page.getByRole('dialog').innerText(), /Close pairing window/); await page.keyboard.press('Escape');
  assert.deepEqual(errors, []);
  results.push('Open/custom duration/rejection/retry/pending ack, pairing close, stale-code removal, extend, reconnect, disconnect rejection/retry, burned and degraded states, missing capabilities and help passed. Zero JavaScript errors. All sockets and backend HTTP were blocked.');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, results, errors }, null, 2)); console.log(results.join('\n'));
} finally { await browser.close(); }
