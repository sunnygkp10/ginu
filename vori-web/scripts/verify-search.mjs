#!/usr/bin/env node
/**
 * Browser verification of search.
 * OPT-IN, like the other verify-*.mjs: nothing in `pnpm lint` or vitest runs
 * it, so it only means something on the day somebody runs it.
 *
 * Start THIS worktree's dev server (never :8765, which serves a stale prebuilt
 * bundle) and point the script at it:
 *
 *     npx vite --port 5173 --strictPort
 *     node scripts/verify-search.mjs http://127.0.0.1:5173 [outdir]
 *     node scripts/verify-search.mjs http://127.0.0.1:5173 --sabotage   # must FAIL
 *
 * No app socket is used: the WebSocket is stubbed, the stores are seeded in the
 * page, and `connection.query` answers `search.global` from a canned reply.
 * It drives local find in the conversation and the machine feed, the focus-
 * scoped Ctrl/Cmd+F, global search (top-bar icon, Ctrl/Cmd+K, grouped results,
 * keyboard, a jump), and the phone layout at 390px — and screenshots each.
 *
 * `--sabotage` hides the conversation's find icon before the checks run. A
 * script that cannot go red is not evidence; this proves this one can.
 */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const args = process.argv.slice(2);
const sabotage = args.includes('--sabotage');
const [origin = 'http://127.0.0.1:5173', outArg = '/tmp/search-verify'] = args.filter((a) => !a.startsWith('--'));
const out = resolve(outArg);
await mkdir(out, { recursive: true });

const browser = await chromium.launch();
const errors = [];
const results = [];
const ok = (msg) => { results.push(msg); };

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, hasTouch: false });
  const page = await context.newPage();
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.routeWebSocket('**/*', (ws) => ws.onMessage(() => {}));
  await page.route(/\/(api\/|lease-check|attach)/, (route) => route.abort());
  await page.goto(`${origin}/`);

  // seed: a conversation, a machine feed, a project, a task; the server's answer to search.global
  await page.evaluate(async () => {
    const slices = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { connection } = await import('/src/connection/connection.ts');
    window.queries = [];
    connection.query = async (name, params) => {
      window.queries.push({ name, params });
      if (name !== 'search.global') throw new Error(`unexpected query ${name}`);
      return {
        groups: [
          { scope: 'memory', total: 1, truncated: false, hits: [{ ref: 'mem_1', title: 'Use Postgres', snippet: 'We chose Postgres for the billing store', spans: [[9, 17], [32, 39]], detail: 'decisions', jump: { route: '/memory', params: { note: 'mem_1' } } }] },
          { scope: 'stage_files', total: 1, truncated: false, hits: [{ ref: 'plan/design', title: 'Billing plan', snippet: 'the billing design', spans: [[4, 11]], detail: 'design.md', jump: { route: '/work/projects/plan', params: { open: 'design' } } }] },
        ],
      };
    };
    slices.useSession.getState().apply({ ...slices.useSession.getState().data, landing: false }, 1);
    slices.useConversation.getState().apply({
      lines: [
        { kind: 'you', text: 'where is the billing migration' },
        { kind: 'header', text: '▌ ◒‿◒ Ginu' },
        { kind: 'claude', text: '  The billing migration is half done.' },
        { kind: 'claude', text: '  Tokens move next, then billing tests.' },
      ],
      pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 1,
      conversation: { id: 'conv_a' },
    }, 1);
    slices.useMachineChannel.getState().apply({
      lines: [{ kind: 'tool', text: '✔ [billing] finished' }, { kind: 'tool', text: '⟩ Read · notes.md' }, { kind: 'tool', text: '✔ [auth] finished' }],
      cursor: 0, pause_at: 0,
    }, 1);
    slices.useProjects.getState().apply({ products: [], active: '', projects: [{ slug: 'plan', name: 'Billing plan', product: '', status: 'active', problem: 'Fix billing', stage: 'design', stage_label: 'Design', stages: {}, tasks: { open: 0, done: 0, board_open: 0, rows: [] }, learned: {}, updated_at: 0 }] }, 1);
    useWiredStore.getState().setFromHello(
      { session: 1, conversation: 1, machine_channel: 1, projects: 1, agents: 1, attention: 1, permissions: 1 },
      [], [], undefined, ['search.global'],
    );
    useLive.getState().setConn('live');
    const { useView } = await import('/src/store/view.ts');
    useView.getState().set({ machineFeedCollapsed: false });
  });
  await page.locator('[data-search-root="conversation"]').waitFor({ timeout: 10000 });
  if (sabotage) {
    await page.addStyleTag({ content: '[aria-label="find in conversation"] { display: none !important; }' });
  }

  // ── local find: the conversation ───────────────────────────────────────
  const convoIcon = page.getByRole('button', { name: 'find in conversation' });
  assert.ok(await convoIcon.isVisible(), 'the conversation find icon is visible');
  const color = await convoIcon.evaluate((el) => getComputedStyle(el).color);
  const faint = await page.evaluate(() => {
    const probe = document.createElement('span');
    probe.className = 'text-fg-faint';
    document.body.appendChild(probe);
    const c = getComputedStyle(probe).color;
    probe.remove();
    return c;
  });
  assert.notEqual(color, faint, 'the find icon is not the disabled-looking faint grey');
  await page.screenshot({ path: `${out}/desktop-1-icon.png` });
  ok('conversation find icon is visible and not --fg-faint');

  await convoIcon.click();
  const bar = page.getByRole('search', { name: 'find in conversation' });
  await bar.waitFor();
  await bar.getByRole('textbox').fill('billing');
  await page.waitForFunction(() => document.querySelector('[role="search"]')?.textContent?.includes('1 / 3'));
  const painted = await page.evaluate(() => ({
    api: typeof CSS !== 'undefined' && !!CSS.highlights,
    all: CSS.highlights?.get('find')?.size ?? -1,
    current: CSS.highlights?.get('find-current')?.size ?? -1,
    fallback: document.querySelectorAll('[data-find-current]').length,
  }));
  if (painted.api) assert.deepEqual([painted.all, painted.current], [3, 1], 'three matches painted, one current');
  else assert.equal(painted.fallback, 1, 'fallback marks the current match');
  await page.screenshot({ path: `${out}/desktop-2-find.png` });
  await page.keyboard.press('Enter');
  assert.match(await bar.innerText(), /2 \/ 3/, 'Enter steps');
  await page.keyboard.press('Shift+Enter');
  assert.match(await bar.innerText(), /1 \/ 3/, 'Shift+Enter steps back');
  await page.keyboard.press('Escape');
  await bar.waitFor({ state: 'detached' });
  const cleared = await page.evaluate(() => (CSS.highlights?.get('find')?.size ?? 0) + document.querySelectorAll('[data-find-current]').length);
  assert.equal(cleared, 0, 'closing clears the highlights');
  ok('conversation find: opens, counts 1 / 3, paints, steps with Enter / Shift+Enter, Esc closes and clears');

  // ── the registry key, and the browser's own find outside the panels ────
  const mod = process.platform === 'darwin' ? 'Meta' : 'Control';
  await page.evaluate(() => { window.lastKey = null; window.addEventListener('keydown', (e) => { window.lastKey = { code: e.code, prevented: e.defaultPrevented }; }); });
  await page.locator('[data-search-root="conversation"]').click({ position: { x: 20, y: 20 } });
  await page.keyboard.press(`${mod}+KeyF`);
  assert.equal((await page.evaluate(() => window.lastKey)).prevented, true, 'Mod+F inside the conversation is taken');
  await bar.waitFor();
  await page.keyboard.press('Escape');
  await page.evaluate(() => document.querySelector('header')?.setAttribute('tabindex', '-1'));
  await page.evaluate(() => document.querySelector('header').focus());
  await page.keyboard.press(`${mod}+KeyF`);
  assert.equal((await page.evaluate(() => window.lastKey)).prevented, false, 'Mod+F outside the panels is left to the browser');
  ok('Mod+F is default-prevented inside the conversation and left alone in the top bar');

  // ── local find: the machine feed ───────────────────────────────────────
  const feedIcon = page.getByRole('button', { name: 'find in machine feed' });
  assert.ok(await feedIcon.isVisible(), 'the feed find icon is visible while the feed has lines');
  const fold = page.getByRole('button', { name: /^[▾▴] machine feed/ });
  assert.equal(await fold.locator('button').count(), 0, 'no button inside the fold button');
  await page.screenshot({ path: `${out}/desktop-3-feed.png` });
  await fold.click();
  await page.waitForTimeout(400);
  assert.equal(await fold.getAttribute('aria-expanded'), 'false', 'the fold button still folds');
  await feedIcon.click();
  await page.waitForTimeout(400);
  assert.equal(await fold.getAttribute('aria-expanded'), 'true', 'find unfolds a folded feed');
  const feedBar = page.getByRole('search', { name: 'find in machine feed' });
  await feedBar.getByRole('textbox').fill('finished');
  await page.waitForFunction(() => document.querySelector('[role="search"][aria-label="find in machine feed"]')?.textContent?.includes('1 / 2'));
  await page.keyboard.press('Escape');
  ok('machine feed find: icon beside (not inside) the fold button, unfolds a folded feed, counts 1 / 2');

  // ── global search ──────────────────────────────────────────────────────
  const globalIcon = page.getByRole('button', { name: 'search everything' });
  assert.ok(await globalIcon.isVisible(), 'the top-bar search icon is visible');
  const inTopBar = await globalIcon.evaluate((el) => !!el.closest('header'));
  assert.ok(inTopBar, 'the global search icon lives in the top bar');
  await globalIcon.click();
  const dialog = page.getByRole('dialog', { name: 'search everything' });
  await dialog.waitFor();
  await dialog.getByRole('combobox').fill('billing');
  await page.waitForFunction(() => [...document.querySelectorAll('[role="group"]')].some((g) => g.getAttribute('aria-label') === 'memory' && g.querySelector('[role="option"]')));
  const order = await dialog.locator('[role="group"]').evaluateAll((gs) => gs.map((g) => g.getAttribute('aria-label')));
  assert.deepEqual(order, ['conversation', 'machine feed', 'projects', 'memory'], 'groups in the fixed order');
  assert.equal(await page.evaluate(() => window.queries.length), 1, 'one server query, after the debounce');
  await page.screenshot({ path: `${out}/desktop-4-global.png` });
  await page.keyboard.press('ArrowDown');
  const active = await dialog.getByRole('combobox').getAttribute('aria-activedescendant');
  assert.ok(active, 'arrows move the active row');
  await page.keyboard.press(`${mod}+KeyK`);
  await dialog.waitFor({ state: 'detached' });
  await page.keyboard.press(`${mod}+KeyK`);
  await dialog.waitFor();
  await dialog.getByRole('combobox').fill('billing');
  await page.waitForFunction(() => document.querySelector('[role="group"][aria-label="memory"] [role="option"]'));
  for (let i = 0; i < 10; i++) {
    if ((await dialog.getByRole('combobox').getAttribute('aria-activedescendant'))?.startsWith('search-opt-memory')) break;
    await page.keyboard.press('ArrowDown');
  }
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/memory\?note=mem_1/);
  await dialog.waitFor({ state: 'detached' });
  ok('global search: top-bar icon, fixed group order, one debounced query, arrows, Mod+K toggles, Enter jumps to /memory?note=');

  // ── phone ──────────────────────────────────────────────────────────────
  await page.setViewportSize({ width: 390, height: 844 }); // same page, stores intact: the layout is responsive, not reloaded
  await page.waitForTimeout(500);
  const phoneIcon = page.getByRole('button', { name: 'search everything' });
  const tap = await phoneIcon.evaluate((el) => { const s = getComputedStyle(el, '::before'); return [parseFloat(s.width), parseFloat(s.height)]; });
  assert.deepEqual(tap, [44, 44], 'the phone tap target is 44×44');
  await phoneIcon.click();
  const sheet = page.getByRole('dialog', { name: 'search everything' });
  await sheet.waitFor();
  const box = await sheet.boundingBox();
  assert.ok(box && Math.abs(box.height - 844) <= 1 && Math.abs(box.width - 390) <= 1, `a full-height sheet (${JSON.stringify(box)})`);
  assert.equal(await sheet.getByText('Esc', { exact: true }).count(), 0, 'no key hint on a phone');
  await page.screenshot({ path: `${out}/phone-1-global.png` });
  await page.keyboard.press('Escape');
  ok('phone: top-bar icon has a 44px tap area, search opens as a full-height sheet with no key hints');

  assert.deepEqual(errors, [], 'no browser JavaScript errors');
  ok('zero browser JavaScript errors');
  await writeFile(`${out}/verification.json`, JSON.stringify({ origin, sabotage, results, errors }, null, 2));
  console.log(results.map((r) => `ok  ${r}`).join('\n'));
} catch (e) {
  console.error(`FAIL  ${e instanceof Error ? e.message : e}`);
  process.exitCode = 1;
} finally {
  await browser.close();
}
