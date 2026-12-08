#!/usr/bin/env node
/** Shell review: own Chromium, all sockets/API blocked before loading, browser-local bytes and acknowledgments only. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';
const origin = process.argv[2] ?? 'http://[::1]:5173';
const out = resolve(process.argv[3] ?? '/tmp/shell-astra-review');
await mkdir(out, { recursive: true });
const browser = await chromium.launch(); const errors = [], results = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  page.on('pageerror', (e) => { errors.push(e.stack || String(e)); console.error('Browser error:', e.stack || String(e)); });
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/shell`);
  await page.evaluate(async () => {
    const { useShells } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    const stream = await import('/src/connection/shellStream.ts');
    const source = await (await fetch('/src/terminal/LiveTerm.tsx')).text();
    const xtermPath = source.match(/["']([^"']*\/@xterm_xterm\.js[^"']*)["']/)?.[1];
    if (!xtermPath) throw new Error('Vite xterm module URL was not found');
    const xterm = await import(xtermPath); const { Terminal } = xterm.default ?? xterm;
    window.reviewTerminals = []; const open = Terminal.prototype.open;
    Terminal.prototype.open = function (host) { window.reviewTerminals.push(this); return open.call(this, host); };
    window.reviewCalls = []; window.reviewInput = []; window.reviewReject = ''; window.reviewHold = '';
    const row = (id, name, extra = {}) => ({ id, name, group: '', cwd: '/Users/review/work/orbit', cmd: 'zsh', status: 'running', attached_by: [], activity_at: 10, last_input_at: 0, cols: 80, rows: 24, sort_key: 0, ...extra });
    window.reviewBase = { shells: [row('shell-alpha', 'Orbit workspace', { cmd: 'pnpm', sort_key: 1 }), row('shell-beta', 'Build checks', { group: 'group-project', cmd: 'vitest', activity_at: 30 }), row('shell-gamma', 'Release notes', { group: 'group-project', cwd: '/Users/review/work/orbit/documentation/notes', activity_at: 20 }), row('shell-dead', 'Previous session', { status: 'dead', group: 'group-archive' })], groups: [{ id: 'group-project', name: 'Orbit project', kind: 'custom', path: '', sort_key: 0 }, { id: 'group-archive', name: 'Archive', kind: 'custom', path: '', sort_key: 1 }], tmux: { present: true, version: '3.5', hint: '' } };
    // The list the server really advertises (asserted against hello.acts in scripts/test_shell_verbs.py).
    const acts = (await import('/src/screens/shell/advertisedActs.json')).default;
    window.reviewReset = (data = window.reviewBase, allowed = acts) => { useShells.getState().apply(structuredClone(data), -1); useWiredStore.setState({ ready: true, slices: new Set(['shells']), acts: new Set(allowed), queries: new Set(['work.locate']) }); };
    window.reviewFeed = (id, kind = stream.ShellFrameKind.Seed) => stream.dispatchShellFrame(stream.encodeShellFrame(kind, id, new TextEncoder().encode('\x1b[2J\x1b[HOrbit workspace\r\n\r\n$ pnpm test\r\n\x1b[32m✓\x1b[0m 18 checks passed\r\n\r\n$ git status --short\r\n M src/workspace.ts\r\n\r\nReady for your next command.\r\n$ ')));
    let seq = 0;
    connection.query = async (name) => { assertLocal(name === 'work.locate'); return { active_path: '/Users/review/work/orbit' }; };
    function assertLocal(ok) { if (!ok) throw new Error('Unexpected query in isolated review'); }
    connection.sendShellInput = (id, bytes) => window.reviewInput.push({ id, text: new TextDecoder().decode(bytes) });
    connection.sendShellRepaintRequest = (id) => window.reviewFeed(id, stream.ShellFrameKind.Repaint);
    connection.act = (name, params, cb) => cb?.(true, '', {}); // unrelated navigate_report
    connection.command = (name, params, cb) => {
      window.reviewCalls.push({ name, params });
      const ack = () => {
        if (window.reviewReject === name) { cb?.(false, 'Simulated host refusal. Your work has been kept.', {}); return; }
        const data = structuredClone(useShells.getState().data); let answer = {};
        if (name === 'shell.create') { const id = `created-${++seq}`; data.shells.push(row(id, params.name || 'orbit', { cwd: params.cwd, group: params.group })); answer = { id }; }
        if (name === 'shell.close') data.shells = data.shells.filter((s) => s.id !== params.id);
        if (name === 'shell.rename') data.shells.find((s) => s.id === params.id).name = params.name;
        if (name === 'shell.group') data.shells.find((s) => s.id === params.id).group = params.group;
        if (name === 'shell.group_create') { const id = `group-${++seq}`; data.groups.push({ id, name: params.name, kind: 'custom', path: '', sort_key: 2 }); answer = { id }; }
        useShells.getState().apply(data, -1); cb?.(true, '', answer);
        if (name === 'shell.attach') setTimeout(() => window.reviewFeed(params.id), 0);
      };
      if (window.reviewHold === name) window.reviewAcknowledge = ack; else ack();
    };
    window.reviewReset(); useLive.getState().setConn('live');
  });
  const root = page.locator('main');
  const go = async (ids = '') => { await page.evaluate((route) => { history.pushState({}, '', route); dispatchEvent(new PopStateEvent('popstate')); }, ids ? `/shell/${ids}` : '/shell'); await page.waitForTimeout(280); };
  const reset = () => page.evaluate(() => { window.reviewReject = ''; window.reviewHold = ''; window.reviewReset(); });
  const pref = async (patch) => page.evaluate(async (value) => { const { useView } = await import('/src/store/view.ts'); useView.getState().set(value); }, patch);
  const check = async (label) => {
    await page.waitForTimeout(280);
    const overflow = await root.evaluate((el) => {
      const b = el.getBoundingClientRect();
      return [...el.querySelectorAll('*')].filter((n) => {
        if (!n.getClientRects().length || n.closest('.xterm') || n.closest('[aria-hidden=true]')) return false;
        const pane = n.closest('[data-pane]'); if (pane) { const p = pane.getBoundingClientRect(); const track = pane.parentElement.getBoundingClientRect(); if (p.right <= track.left + 1 || p.left >= track.right - 1) return false; }
        const style = getComputedStyle(n); if (style.position === 'absolute') return false;
        const r = n.getBoundingClientRect(); return r.left < b.left - 1 || r.right > b.right + 1;
      }).map((n) => `${n.tagName}.${n.className}`);
    });
    assert.deepEqual(overflow, [], `Horizontal overflow: ${label}`);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), `Document overflow: ${label}`);
    if (page.viewportSize().width < 768) {
      const targets = await page.locator('nav.fixed > :is(a,button)').evaluateAll((nodes) => nodes.map((n) => { const b = n.getBoundingClientRect(); return { x: b.x, right: b.right, width: b.width, height: b.height }; }));
      assert.equal(targets.length, 6); assert.ok(targets.every((b) => b.x >= -1 && b.right <= page.viewportSize().width + 1 && b.width >= 44 && b.height >= 44), `Phone chrome targets: ${label}`);
    }
    const controls = root.locator(':is(button:not(:disabled),input:not(:disabled),select:not(:disabled),a):visible');
    for (let i = 0; i < await controls.count(); i++) {
      const control = controls.nth(i);
      if (await control.evaluate((el) => Boolean(el.closest('.xterm')))) continue;
      await control.scrollIntoViewIfNeeded();
      const box = await control.boundingBox();
      assert.ok(box && box.x >= -1 && box.x + box.width <= page.viewportSize().width + 1 && box.y >= -1 && box.y + box.height <= page.viewportSize().height + 1, `Unreachable control ${i}: ${label}`);
    }
  };
  const capture = async (name) => { await page.locator('nav[aria-label="Shells"] > div, .shell-screen').evaluateAll((nodes) => nodes.forEach((node) => { node.scrollTop = 0; })); await root.screenshot({ path: resolve(out, `${name}.png`) }); };
  const review = async (name, prepare) => {
    await pref({ theme: 'dark-iris', zoom: 1 });
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 1100 }); await page.waitForTimeout(280); await prepare(width); await check(`${name} ${width}`);
      assert.equal(await page.locator('nav[aria-label="Shells"]').isVisible(), width >= 768, 'Phone hides structural management');
      if ([390, 1440].includes(width)) await capture(`${name}-${width}`);
    }
    await page.setViewportSize({ width: 390, height: 1100 }); await pref({ zoom: 1.5 }); await page.waitForTimeout(280); await prepare(390); await check(`${name} 150%`);
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--type-scale').trim()), '1.5'); await capture(`${name}-390-large-text`);
    await page.emulateMedia({ reducedMotion: 'reduce' }); await check(`${name} reduced motion`);
    assert.equal(await page.locator('[data-shell-screen]').evaluate((el) => [...el.querySelectorAll('*')].filter((n) => !n.closest('.xterm')).some((n) => getComputedStyle(n).transitionDuration.split(',').some((d) => parseFloat(d) > 0))), false);
    assert.equal(await page.evaluate(() => window.reviewTerminals.filter((t) => t.element?.isConnected).some((t) => t.options.cursorBlink)), false);
    await pref({ zoom: 1 }); await page.setViewportSize({ width: 1440, height: 1100 }); await page.waitForTimeout(280);
    for (const theme of ['light-iris', 'dark-teal', 'light-sky']) { await pref({ theme }); await prepare(1440); await check(`${name} ${theme}`); assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), theme); await capture(`${name}-${theme}`); }
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    console.log(`Passed ${name}`);
    results.push(`${name}: five widths 320/390/768/1024/1440, visible control reachability, no horizontal overflow, 150% text at390, reduced motion, and four theme captures passed.`);
  };
  await page.getByRole('heading', { name: 'Pick up where you left off' }).waitFor();
  await review('overview', async () => { await reset(); await go(); });
  await review('last-touched', async () => { await reset(); await pref({ shellView: 'clock' }); await go(); });
  await pref({ shellView: 'groups' });
  await review('terminal', async () => { await reset(); await pref({ shellPaneCount: 1 }); await go('shell-alpha'); await page.locator('.xterm-screen').first().waitFor(); });
  // Real xterm receives browser-local bytes, accepts input, and follows live type/theme preferences.
  const input = page.locator('.xterm-helper-textarea').first(); await input.focus(); await page.keyboard.type('echo review');
  assert.match(await page.evaluate(() => window.reviewInput.map((v) => v.text).join('')), /echo review/);
  assert.ok(await page.evaluate(() => window.reviewTerminals.filter((t) => t.element?.isConnected).length > 0));
  assert.ok(await page.evaluate(() => window.reviewTerminals.filter((t) => t.element?.isConnected).every((t) => t.buffer.active.getLine(0)?.translateToString(true).includes('Orbit workspace'))));
  await pref({ zoom: 1.5, theme: 'light-iris' }); await page.waitForTimeout(280);
  assert.ok(await page.evaluate(async () => { const { typeSize } = await import('/src/app/type.ts'); const css = getComputedStyle(document.documentElement); return window.reviewTerminals.filter((t) => t.element?.isConnected).every((t) => t.options.fontSize === typeSize('body') && t.options.theme.background === css.getPropertyValue('--bg-sunken').trim()); }));
  await pref({ zoom: 1 });
  await page.getByRole('button', { name: '2 panes', exact: true }).click(); await page.getByRole('combobox', { name: 'Shell for empty pane 2' }).selectOption('shell-beta');
  await page.waitForTimeout(280); assert.equal(await page.locator('[data-shell-pane]').count(), 2);
  await page.getByRole('button', { name: '1 pane', exact: true }).click(); await page.waitForTimeout(280); assert.equal(await page.locator('[data-shell-pane]').count(), 1);
  // Existing pointer divider and collapse affordance, with the terminal kept mounted.
  const separator = page.getByRole('separator', { name: 'resize the shell list' });
  const b = await separator.boundingBox(); await page.mouse.move(b.x + b.width / 2, b.y + 100); await page.mouse.down(); await page.mouse.move(b.x + 65, b.y + 100); await page.mouse.up();
  await page.getByRole('button', { name: 'collapse the shell list' }).click(); await page.waitForTimeout(280); await check('collapsed list'); await capture('collapsed-1440');
  await page.getByRole('button', { name: 'expand the shell list' }).click(); await page.waitForTimeout(280);
  await page.locator('[data-subnav-row]').filter({ has: page.getByRole('link', { name: 'Open Orbit workspace', exact: true }) }).dragTo(page.locator('.shell-drop').filter({ has: page.getByRole('heading', { name: 'Orbit project', exact: true }) }));
  assert.equal(await page.evaluate(async () => { const { useShells } = await import('/src/store/slices.ts'); return useShells.getState().data.shells.find((s) => s.id === 'shell-alpha').group; }), 'group-project');
  await review('split', async () => { await reset(); await pref({ shellPaneCount: 3 }); await go('shell-alpha+shell-beta+shell-gamma'); });
  // At 1440 three panes fit with the list collapsed; picking an occupied pane swaps IDs.
  await page.getByRole('button', { name: 'collapse the shell list' }).click(); await page.waitForTimeout(280);
  assert.equal(await page.locator('[data-shell-pane]').count(), 3);
  await page.getByRole('combobox', { name: 'Shell for Orbit workspace pane' }).selectOption('shell-beta'); await page.waitForTimeout(280);
  assert.match(new URL(page.url()).pathname, /shell-beta\+shell-alpha\+shell-gamma/);
  await capture('three-panes-1440'); await page.getByRole('button', { name: 'expand the shell list' }).click();
  await page.setViewportSize({ width: 390, height: 1100 }); await page.waitForTimeout(280);
  await page.getByRole('button', { name: 'pane 3 of 3: Release notes' }).click(); await page.waitForTimeout(400); await check('phone third pane');
  await page.setViewportSize({ width: 1440, height: 1100 }); await page.waitForTimeout(280); await pref({ shellPaneCount: 1 }); await go('shell-alpha');
  // Forms are hidden on phone; capture the same workspace without inventing mobile management.
  const nav = page.getByRole('navigation', { name: 'Shells' });
  await review('new-shell', async (width) => { if (width >= 768 && !await page.getByRole('form', { name: 'New shell', exact: true }).count()) { if (await page.getByRole('button', { name: 'Cancel', exact: true }).count()) await page.getByRole('button', { name: 'Cancel', exact: true }).click(); await nav.getByRole('button', { name: 'New shell', exact: true }).click(); } });
  const form = page.getByRole('form', { name: 'New shell', exact: true }); await form.getByLabel('Name', { exact: true }).fill('Review terminal'); await form.getByLabel('Group', { exact: true }).selectOption('group-project');
  await page.evaluate(() => { window.reviewReject = 'shell.create'; }); await form.getByRole('button', { name: 'Open shell' }).click(); await page.getByRole('alert').filter({ hasText: 'Simulated host refusal' }).waitFor(); assert.equal(await form.getByLabel('Name', { exact: true }).inputValue(), 'Review terminal');
  await review('create-rejected', async (width) => {
    if (width < 768) return;
    if (!await form.count()) await nav.getByRole('button', { name: 'New shell', exact: true }).click();
    await form.getByLabel('Name', { exact: true }).fill('Review terminal'); await form.getByLabel('Group', { exact: true }).selectOption('group-project');
    await page.evaluate(() => { window.reviewReject = 'shell.create'; });
    if (!await form.getByRole('alert').count()) { await form.getByRole('button', { name: 'Open shell' }).click(); await form.getByRole('alert').waitFor(); }
  }); await page.evaluate(() => { window.reviewReject = ''; window.reviewHold = 'shell.create'; }); await form.getByRole('button', { name: 'Open shell' }).click(); assert.equal(await form.getByRole('button', { name: 'Saving…' }).isDisabled(), true);
  await page.evaluate(() => { window.reviewHold = ''; window.reviewAcknowledge(); }); await page.waitForTimeout(280); assert.match(new URL(page.url()).pathname, /created-/);
  await review('edit-shell', async (width) => { if (width >= 768 && !await page.getByRole('form', { name: 'Edit Orbit workspace', exact: true }).count()) { if (await page.getByRole('button', { name: 'Cancel', exact: true }).count()) await page.getByRole('button', { name: 'Cancel', exact: true }).click(); await nav.getByRole('button', { name: 'Edit Orbit workspace' }).click(); } });
  await page.getByLabel('Name', { exact: true }).fill('Renamed workspace'); await page.getByLabel('Group', { exact: true }).selectOption('group-project'); await page.evaluate(() => { window.reviewReject = 'shell.group'; }); await page.getByRole('button', { name: 'Save', exact: true }).click(); await page.getByRole('alert').filter({ hasText: 'Simulated host refusal' }).waitFor(); assert.equal(await page.getByLabel('Name', { exact: true }).inputValue(), 'Renamed workspace');
  await page.evaluate(() => { window.reviewReject = ''; }); await page.getByRole('button', { name: 'Save', exact: true }).click(); await page.waitForTimeout(280);
  assert.equal(await page.getByRole('form').count(), 0);
  await review('new-group', async (width) => { if (width >= 768 && !await page.getByRole('form', { name: 'New group' }).count()) await nav.getByRole('button', { name: 'New group', exact: true }).click(); }); await page.getByLabel('Group name', { exact: true }).fill('Review group'); await page.getByRole('button', { name: 'Create group', exact: true }).click(); await nav.getByRole('heading', { name: 'Review group', exact: true }).waitFor();
  await nav.getByRole('button', { name: 'Close Renamed workspace' }).click(); assert.equal(await page.getByRole('group', { name: 'Confirm closing Renamed workspace' }).count(), 1); await page.getByRole('button', { name: 'Keep shell' }).click();
  await review('close-shell', async (width) => { if (width >= 768 && !await page.getByRole('group', { name: 'Confirm closing Renamed workspace' }).count()) await nav.getByRole('button', { name: 'Close Renamed workspace' }).click(); });
  await page.evaluate(() => { window.reviewReject = 'shell.close'; }); await page.getByRole('button', { name: 'Close shell', exact: true }).click(); await page.getByRole('alert').filter({ hasText: 'Simulated host refusal' }).waitFor(); await page.getByRole('button', { name: 'Keep shell' }).click();
  await reset(); await go('shell-alpha'); await page.locator('.xterm-screen').first().waitFor(); await page.evaluate(async () => { window.reviewFeed('shell-alpha'); const { useShells } = await import('/src/store/slices.ts'); const d = structuredClone(useShells.getState().data); d.shells[0].status = 'dead'; useShells.getState().apply(d, -1); });
  await page.getByText('Shell exited. Its last output stays above.').waitFor(); await capture('exited-output-1440');
  const beforeInput = await page.evaluate(() => window.reviewInput.length); await page.locator('.xterm-helper-textarea').first().focus(); await page.keyboard.type('must not send'); assert.equal(await page.evaluate(() => window.reviewInput.length), beforeInput);
  await review('exited', async () => { await reset(); await go('shell-dead'); });
  await page.evaluate(() => { window.reviewReject = 'shell.close'; }); await page.getByRole('button', { name: 'Restart here' }).click(); await page.getByRole('button', { name: 'Retry restart' }).waitFor();
  await page.evaluate(() => { window.reviewReject = 'shell.create'; }); await page.getByRole('button', { name: 'Retry restart' }).click(); await page.getByText('The exited record was removed. Retry creates its replacement in the same directory and group.').waitFor(); await capture('restart-rejected-1440');
  await page.evaluate(() => { window.reviewReject = ''; }); await page.getByRole('button', { name: 'Retry restart' }).click(); await page.waitForTimeout(280); assert.match(new URL(page.url()).pathname, /created-/);
  await review('missing', async () => { await reset(); await go('missing-id'); });
  await review('tmux-required', async () => { await page.evaluate(() => { const d = structuredClone(window.reviewBase); d.tmux = { present: false, version: '', hint: 'tmux 3.0 or later is required. Install it on the Ginu host.' }; window.reviewReset(d); }); await go(); });
  await review('empty', async () => { await page.evaluate(() => { window.reviewReset({ ...window.reviewBase, shells: [], groups: [] }); }); await go(); });
  await review('unavailable', async () => { await reset(); await page.evaluate(async () => { const { useWiredStore } = await import('/src/store/wired.ts'); useWiredStore.setState({ slices: new Set(), acts: new Set() }); }); await go(); });
  await review('not-reported', async () => { await page.evaluate(() => window.reviewReset({})); await go(); });
  await review('attachment-unavailable', async () => { await page.evaluate(() => window.reviewReset(window.reviewBase, [])); await go('shell-alpha'); });
  await page.getByRole('button', { name: 'about Shell', exact: true }).last().click(); await page.getByRole('dialog').waitFor(); await page.keyboard.press('Escape');
  assert.deepEqual(errors, []); results.push('Create pending/rejected/retry, group creation, ID-based edit/partial retry, close confirmation/cancel/refusal, restart close refusal and create retry, live xterm output/input/read-only exit, live canvas theme/text scale, split swap, phone pane navigation, divider drag/collapse and help passed. Zero JavaScript errors. All sockets and backend HTTP blocked.');
  await writeFile(resolve(out, 'verification.json'), JSON.stringify({ origin, results, errors }, null, 2)); console.log(results.join('\n'));
} finally { await browser.close(); }
