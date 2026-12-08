/** Isolated browser verification. No live socket or backend acts reach Ginu.
 * Run against this checkout's dev server: node scripts/check-work-surface.mjs
 * Optional args: origin, screenshot directory. Uses only test-owned data. */
import { chromium } from 'playwright';
import { mkdirSync } from 'node:fs';
import assert from 'node:assert/strict';

const origin = process.argv[2] || 'http://[::1]:5173';
const out = process.argv[3] || '/private/tmp/vori-work-surface-check';
const themes = ['dark-iris', 'light-sky', 'light-iris', 'dark-teal', 'dark-sky', 'dark-ember', 'light-iris'];
mkdirSync(out, { recursive: true });
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce' });
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
// Register before navigation: the application cannot reach the live session.
await page.routeWebSocket(/.*/, () => {});
await page.route(/\/(api|lease-check|attach)(\/|\?|$)/, (r) => r.abort());
try {
  await page.goto(`${origin}/work/projects/retry`, { waitUntil: 'networkidle' });
  // The served source and timestamp identify this dev checkout, independent of
  // the bundle on :8765. Keep the marker check specific to the redesign.
  const served = await page.request.get(`${origin}/src/screens/work/ProjectNow.tsx`);
  assert.equal(served.status(), 200);
  assert.match(await served.text(), /Current project state/);
  console.log('Dev source verified:', origin, served.headers().date);
  await page.evaluate(async () => {
    const { connection } = await import('/src/connection/connection.ts');
    connection.act = (name, params, cb) => {
      window.workActs.push({ name, params });
      cb?.(false, 'Test refusal: another review owns this file');
      return 'test-act';
    };
    connection.query = async () => ({ content: '# Design\n\nPartial draft.\n\n## Assumptions\n\n- Requests have stable ids.', updated_at: 100 });
    window.workActs = [];
    const slices = await import('/src/store/slices.ts');
    const { useLive } = await import('/src/store/live.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    const { useView } = await import('/src/store/view.ts');
    useView.getState().set({ theme: 'light-iris', workNavView: 'list' });
    const learned = { total: 0, decisions: 0, conventions: 0 };
    window.workProject = {
      slug: 'retry', name: 'Reliable delivery', product: 'relay', status: 'active',
      problem: 'Requests must survive a dropped connection without being delivered twice. The design is still being refined; research and requirements have already been written.',
      stage: 'design', stage_label: 'design stage', updated_at: Date.now() / 1000 - 3600,
      stages: {
        research: { exists: true, state: 'accepted', fact: '4 findings · 6 links', updated_at: 100 },
        requirements: { exists: true, state: 'accepted', fact: '8 statements', updated_at: 100 },
        design: { exists: true, state: 'drafted', fact: 'drafted 1h ago · assumptions: 2', updated_at: 100 },
        tasks: { exists: false, state: 'not-started', fact: '', updated_at: 0 },
      },
      tasks: { open: 0, done: 0, board_open: 0, rows: [] }, learned,
    };
    window.workProduct = { slug: 'relay', name: 'Relay', description: 'Reliable message delivery.', status: 'active', artifacts: [], build_test: '', guidelines: '', learned, updated_at: 100 };
    slices.useProjects.getState().apply({ projects: [window.workProject], products: [window.workProduct], active: 'retry' }, 1);
    slices.useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
    slices.useReview.getState().apply({ active: {}, pending: [], lease_paths: [] }, 1);
    slices.useSession.getState().apply({ ...slices.useSession.getState().data, landing: false, mic_attention: 'muted', speaker_muted: true }, 1);
    useWiredStore.getState().setFromHello({ projects: 1, agents: 1, review: 1, session: 1 }, ['stage_review', 'note_edit', 'set_active', 'project_create', 'product_create', 'task_run', 'artifact_add', 'artifact_edit', 'artifact_delete'], [], undefined, ['work.read']);
    useLive.getState().setConn('live');
  });
  const now = page.getByRole('region', { name: 'Current project state' });
  await now.waitFor();
  const primary = now.getByRole('button', { name: 'Review design' });
  assert((await primary.boundingBox()).y < 600, 'next action must be above the fold');
  assert.equal(await page.getByText('No tasks yet — they come from `tasks.md`.').count(), 0);
  await page.screenshot({ path: `${out}/design-paper.png`, fullPage: true });
  for (const theme of themes) {
    await page.evaluate(async (theme) => {
      const { useView } = await import('/src/store/view.ts');
      useView.getState().set({ theme });
    }, theme);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.getByRole('separator', { name: 'resize the work list' }).waitFor();
    await page.screenshot({ path: `${out}/project-${theme}-1280.png`, fullPage: true });
    const palette = await page.evaluate(() => {
      const root = document.querySelector('.work-layout');
      const probe = document.createElement('span');
      probe.style.color = 'var(--bg)'; document.body.append(probe);
      const background = getComputedStyle(probe).color; probe.remove();
      const rgb = (s) => s.match(/[\d.]+/g).slice(0, 3).map(Number);
      const luminance = (s) => rgb(s).map((v) => { const x = v / 255; return x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; }).reduce((n, v, i) => n + v * [.2126, .7152, .0722][i], 0);
      const bg = luminance(background), fg = luminance(getComputedStyle(document.querySelector('.work-next-copy > p')).color);
      return { followsTheme: getComputedStyle(root).backgroundColor === background, contrast: (Math.max(bg, fg) + .05) / (Math.min(bg, fg) + .05) };
    });
    assert(palette.followsTheme, `${theme}: Work must inherit the actual theme background`);
    assert(palette.contrast >= 4.5, `${theme}: reading text contrast ${palette.contrast.toFixed(2)}`);
    console.log(`${theme}: reading contrast ${palette.contrast.toFixed(2)}:1`);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole('button', { name: 'Browse work', exact: true }).waitFor();
    await page.getByRole('separator', { name: 'resize the work list' }).waitFor({ state: 'hidden' });
    await page.screenshot({ path: `${out}/phone-${theme}.png`, fullPage: true });
    const actionBox = await primary.boundingBox();
    assert(actionBox && actionBox.y + actionBox.height < 730, `phone next action must be above the bottom bar: ${JSON.stringify(actionBox)}`);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no phone horizontal overflow');
    const smallTargets = await page.locator('.work-layout button').evaluateAll((buttons) => buttons.filter((b) => {
      const box = b.getBoundingClientRect(); if (!box.width || !box.height) return false;
      const hit = getComputedStyle(b, '::before');
      return Math.max(box.width, parseFloat(hit.width) || 0) < 44 || Math.max(box.height, parseFloat(hit.height) || 0) < 44;
    }).map((b) => b.getAttribute('aria-label') || b.textContent));
    assert.deepEqual(smallTargets, [], `${theme}: mobile controls need 44px hit areas`);
    await page.screenshot({ path: `${out}/phone-${theme}.png`, fullPage: true });
    await page.getByRole('button', { name: 'Browse work', exact: true }).click();
    const drawer = page.getByRole('dialog', { name: 'Browse work' });
    await drawer.waitFor();
    await page.screenshot({ path: `${out}/phone-nav-${theme}.png`, fullPage: true });
    await drawer.getByRole('link', { name: /Reliable delivery/ }).click();
    await drawer.waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: 'More destinations', exact: true }).click();
    const more = page.getByRole('dialog', { name: 'More destinations' });
    assert.equal(await more.getByRole('link', { name: 'Shell', exact: true }).getAttribute('href'), '/shell');
    assert.equal(await more.getByRole('link', { name: 'Settings', exact: true }).getAttribute('href'), '/settings');
    await more.getByRole('button', { name: 'Close', exact: true }).click();
    await more.waitFor({ state: 'hidden' });
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.evaluate(async () => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme: 'light-iris' }); });
  await primary.click();
  await page.getByRole('alert').filter({ hasText: 'Test refusal' }).waitFor();
  assert.deepEqual(await page.evaluate(() => window.workActs.filter((a) => a.name === 'stage_review')), [{ name: 'stage_review', params: { project: 'retry', stage: 'design' } }]);
  await page.getByRole('button', { name: 'Read Design', exact: false }).click();
  await page.getByText('Partial draft.').waitFor();
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.screenshot({ path: `${out}/design-scratchpad.png`, fullPage: true });
  const overflow = await now.evaluate((el) => ({ client: el.clientWidth, scroll: el.scrollWidth }));
  assert(overflow.scroll <= overflow.client + 1, `current state overflow: ${JSON.stringify(overflow)}`);
  await page.evaluate(async () => {
    const { useView } = await import('/src/store/view.ts');
    useView.getState().set({ theme: 'dark-iris', zoom: 1.5 });
  });
  assert.equal(await now.locator('h2').evaluate((el) => parseFloat(getComputedStyle(el).fontSize)), 36, 'Work text respects 150% enlargement');
  await page.screenshot({ path: `${out}/design-dark-zoom.png`, fullPage: true });
  await page.evaluate(async () => {
    const { useView } = await import('/src/store/view.ts');
    const { useProjects, useAgents } = await import('/src/store/slices.ts');
    useView.getState().set({ theme: 'light-iris', zoom: 1 });
    const p = window.workProject;
    p.stage = 'tasks'; p.stage_label = 'building';
    p.stages.design.state = 'accepted';
    p.stages.tasks = { exists: true, state: 'accepted', fact: 'tasks 60/100', updated_at: 100 };
    p.tasks = { open: 40, done: 60, board_open: 3, rows: Array.from({ length: 100 }, (_, i) => ({
      n: i + 1, task_line_id: `line-${i + 1}`, title: `${i + 1}. Delivery task ${i + 1}`,
      done: i < 60, heading: `Part ${Math.floor(i / 25) + 1}`, line_from: i + 1, line_to: i + 1,
      board: i === 60 ? 'blocked' : i === 61 ? 'running' : i === 62 ? 'queued' : '',
    })) };
    useAgents.getState().apply({ agents: {
      a: { label: 'blocked-delivery', title: 'Delivery task 61', project: 'retry', task_line_id: 'line-61', status: 'blocked', question: 'Which retry limit should we use?' },
      b: { label: 'running-delivery', title: 'Delivery task 62', project: 'retry', task_line_id: 'line-62', status: 'running' },
      c: { label: 'queued-delivery', title: 'Previous title', project: 'retry', task_line_id: 'line-63', status: 'queued', executor: 'assistant' },
    }, scratchpad: {} }, 2);
    useProjects.getState().apply({ projects: [{ ...p }], products: [window.workProduct], active: 'retry' }, 2);
  });
  await now.getByRole('button', { name: 'Answer blocker' }).waitFor();
  await page.screenshot({ path: `${out}/blocked-and-running.png`, fullPage: true });
  const tasks = page.getByRole('region', { name: 'Project tasks' });
  await tasks.scrollIntoViewIfNeeded();
  const select = tasks.getByRole('combobox', { name: 'Filter tasks' });
  assert(await select.isVisible(), 'narrow document uses the compact filter');
  await select.selectOption('needs-you');
  await tasks.getByRole('button', { name: '61. Delivery task 61', exact: true }).waitFor();
  assert.equal(await tasks.getByRole('button', { name: '62. Delivery task 62', exact: true }).count(), 0);
  await page.screenshot({ path: `${out}/tasks-needs-you-narrow.png`, fullPage: true });
  await select.selectOption('open');
  await tasks.getByRole('button', { name: 'Run Delivery task 63' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Run now' }).click();
  await page.getByRole('dialog').getByRole('alert').waitFor();
  assert.deepEqual(await page.evaluate(() => window.workActs.filter((a) => a.name === 'task_run')), [{ name: 'task_run', params: { label: 'queued-delivery' } }]);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await tasks.getByRole('textbox', { name: 'Search tasks' }).fill('no matching task');
  await tasks.getByText('No tasks match this search.').waitFor();
  await tasks.getByRole('button', { name: 'Show all tasks' }).click();
  assert.equal(await tasks.getByRole('button', { expanded: false }).count(), 100);
  await page.getByRole('button', { name: 'close the scratchpad', exact: true }).click();
  await page.setViewportSize({ width: 1500, height: 1000 });
  await tasks.getByRole('button', { name: 'Needs you', exact: true }).click();
  assert.equal(await tasks.getByRole('button', { name: 'Needs you', exact: true }).getAttribute('aria-pressed'), 'true');
  await page.screenshot({ path: `${out}/tasks-needs-you-wide.png`, fullPage: true, animations: 'disabled' });
  await page.evaluate(async () => {
    const { useProjects } = await import('/src/store/slices.ts');
    const p = window.workProduct;
    p.description = 'The delivery infrastructure behind every customer message. Relay owns the transport, client libraries and operational tooling that keep messages moving safely.';
    p.updated_at = Date.now() / 1000 - 7200;
    p.build_test = 'Run `pnpm test` before opening a review.\n\nUse `pnpm build` to check all packages together.';
    p.guidelines = 'Keep delivery idempotent. A retry must never create a second customer message.';
    p.artifacts = [
      { kind: 'repo', name: 'Relay monorepo', identity: 'github.com/example/relay', path: '/example/relay', description: 'Transport and client libraries', url: '', verification: { state: 'verified' } },
      { kind: 'package', name: 'JavaScript client', identity: '@example/relay-js', promise: 'Client library', url: '', verification: {} },
      { kind: 'doc', name: 'Delivery guarantees', identity: 'delivery-guarantees', promise: 'Architecture reference', url: '', verification: {} },
    ];
    const extra = { ...window.workProject, slug: 'observability', name: 'Delivery observability', problem: 'Make every message traceable from enqueue to acknowledgement.', stage: 'requirements',
      stages: { ...window.workProject.stages, requirements: { exists: true, state: 'drafted' }, design: { exists: false, state: 'not-started' }, tasks: { exists: false, state: 'not-started' } },
      tasks: { done: 0, open: 0, rows: [] } };
    useProjects.getState().apply({ projects: [window.workProject, extra], products: [p], active: 'retry' }, 4);
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.getByRole('link', { name: 'Relay', exact: true }).first().click();
  await page.getByRole('button', { name: 'New project in Relay' }).waitFor();
  await page.screenshot({ path: `${out}/product-paper.png`, fullPage: true, animations: 'disabled' });
  for (const theme of themes) {
    await page.evaluate(async (theme) => { const { useView } = await import('/src/store/view.ts'); useView.getState().set({ theme }); }, theme);
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await page.screenshot({ path: `${out}/product-${theme}-${width}.png`, fullPage: true });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `no product overflow at ${width}`);
    }
  }
  await page.getByRole('button', { name: 'New project in Relay' }).click();
  await page.getByRole('textbox', { name: 'Project name' }).waitFor();
  await page.screenshot({ path: `${out}/phone-create-project.png`, fullPage: true });
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await page.getByRole('button', { name: 'Add artifact', exact: true }).click();
  await page.getByRole('button', { name: 'pipelines', exact: true }).click();
  await page.getByRole('textbox', { name: 'Identifier', exact: true }).waitFor();
  await page.screenshot({ path: `${out}/phone-create-artifact.png`, fullPage: true });
  // Lifecycle follow-up: original long prose, explicit outcomes, history.
  await page.evaluate(async () => {
    const { useProjects, useAgents } = await import('/src/store/slices.ts');
    const { useWiredStore } = await import('/src/store/wired.ts');
    useWiredStore.getState().setFromHello({ projects: 1, agents: 1, review: 1 }, ['project_status', 'project_edit', 'archive', 'note_edit', 'stage_review', 'set_active']);
    const p = window.workProject;
    p.problem = 'Keep delivery reliable when a connection fails. ' + 'Decisions remain with the author; the original wording and references must remain available. '.repeat(18) + 'See design.md:919 for the implementation boundary.';
    p.tasks = { done: 0, open: 2, board_open: 1, rows: [] };
    p.status = 'active';
    window.lifecycleProjects = [p, { ...p, slug: 'finished', name: 'Finished delivery', status: 'complete' }, { ...p, slug: 'cancelled', name: 'Retired experiment', status: 'cancelled' }, { ...p, slug: 'archived', name: 'Shelved work', status: 'archived' }];
    useAgents.getState().apply({ agents: {}, scratchpad: {} }, 8);
    useProjects.getState().apply({ projects: window.lifecycleProjects, products: [window.workProduct], active: 'retry' }, 8);
    history.pushState({}, '', '/work/projects/retry'); dispatchEvent(new PopStateEvent('popstate'));
  });
  for (const width of [1280, 390]) {
    await page.evaluate(async (width) => {
      const { useView } = await import('/src/store/view.ts');
      useView.getState().set({ theme: width === 1280 ? 'dark-iris' : 'light-sky' });
    }, width);
    await page.setViewportSize({ width, height: 844 });
    await page.getByRole('button', { name: 'Browse work' }).waitFor({ state: width === 390 ? 'visible' : 'hidden' });
    await page.waitForFunction(() => document.querySelectorAll('.work-brief-section').length === 1);
    await page.locator('.work-brief-section').evaluate((el) => el.scrollIntoView({ block: 'start' }));
    await page.getByText('Read full brief', { exact: true }).click();
    await page.getByText('Collapse full brief', { exact: true }).waitFor();
    const full = page.locator('.work-brief-section details');
    assert.equal(await full.locator('.work-prose').innerText(), await page.evaluate(() => window.workProject.problem));
    await page.locator('.work-brief-section').screenshot({ path: `${out}/brief-expanded-${width}.png` });
    await page.getByText('Collapse full brief', { exact: true }).click();
    await page.getByText('Read full brief', { exact: true }).waitFor();
    assert(await page.locator('.work-brief-preview').evaluate((el) => {
      const first = el.querySelector('.work-prose > div > :first-child');
      return first && el.getBoundingClientRect().height <= parseFloat(getComputedStyle(first).lineHeight) * 4 + 1;
    }), 'the opening excerpt occupies at most four complete lines');
    await page.locator('.work-brief-section').screenshot({ path: `${out}/brief-collapsed-${width}.png` });
    await page.getByRole('button', { name: 'Reliable delivery actions', exact: true }).click();
    const actions = page.getByRole('dialog', { name: 'Reliable delivery actions' });
    await actions.waitFor();
    assert(await actions.getByRole('button', { name: 'Delete project…' }).isVisible());
    await page.screenshot({ path: `${out}/project-actions-${width}.png` });
    await actions.getByRole('button', { name: /Mark complete/ }).click();
    await actions.getByText(/2 unchecked tasks will stay unchecked/).waitFor();
    await page.screenshot({ path: `${out}/complete-confirmation-${width}.png` });
    await actions.getByRole('button', { name: 'Mark complete', exact: true }).click();
    await actions.getByRole('alert').waitFor();
    assert.deepEqual(await page.evaluate(() => window.workActs.at(-1)), { name: 'project_status', params: { slug: 'retry', status: 'complete' } });
    await actions.getByRole('button', { name: 'close', exact: true }).click();
  }
  await page.evaluate(() => { history.pushState({}, '', '/work/products/relay'); dispatchEvent(new PopStateEvent('popstate')); });
  await page.getByRole('button', { name: 'New project in Relay' }).waitFor();
  const historySection = page.getByRole('region', { name: 'Historical projects' });
  assert(!(await historySection.getByText('Finished delivery', { exact: true }).isVisible()));
  await historySection.getByText('Project history (2)', { exact: true }).click();
  await historySection.getByRole('link', { name: 'Finished delivery — Complete' }).waitFor();
  await page.screenshot({ path: `${out}/project-history-phone.png` });
  assert.equal(await page.getByRole('region', { name: 'Product projects' }).getByText('Finished delivery', { exact: true }).count(), 0);
  assert.equal(await page.getByText('Shelved work', { exact: true }).count(), 0);
  console.log('Lifecycle passed: unchanged expanded prose, short/long disclosure, desktop/phone action groups, confirmation, refusal, stable ids, collapsed outcome history, archive exclusion.');
  await page.evaluate(() => {
    history.pushState({}, '', '/work/projects/not-a-project');
    dispatchEvent(new PopStateEvent('popstate'));
  });
  await page.getByRole('heading', { name: 'Project unavailable' }).waitFor();
  await page.screenshot({ path: `${out}/missing-project.png`, fullPage: true, animations: 'disabled' });
  assert.equal(errors.length, 0, errors.join('\n'));
  console.log('Passed: seven themes at 1280px/390px, contrast, 44px targets, first-viewport action, drawer/More navigation, refusal feedback, exact review/run targets, scratchpad, 150% type, 100 tasks, product forms, no page errors.');
  console.log('Screenshots:', out);
} finally {
  await browser.close();
}
