#!/usr/bin/env node
/**
 * Screens for the workflow page (/extensions/workflows/:slug): this
 * worktree's vori-web on a spare port through verify-serve.mjs, no backend,
 * the sample catalogue-rebuild definition injected as the answer to `ext.read`.
 * Never 5173, one headless browser, closed in a finally. Clicks only
 * select a step, switch the layout and open a field's pencil.
 *
 *   node vori-web/scripts/verify-workflow-page.mjs <out-dir>
 *
 * Writes <out-dir>/<screen>-<width>-<light|dark>.png for 1440, 820, 390.
 */
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { injectState, openVerifyApp } from './verify-serve.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const worktree = resolve(here, '..', '..');
const out = resolve(process.argv[2] ?? '/tmp/wf-page-shots');
mkdirSync(out, { recursive: true });
const def = JSON.parse(readFileSync(join(here, '..', 'src', 'extensions', 'workflows', 'sampleDefinitions', 'catalogue-rebuild.json'), 'utf8'));
const slug = 'catalogue-rebuild';

const app = await openVerifyApp({ worktree, route: '/' });
try {
  const { page, origin } = app;
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  for (const theme of ['light', 'dark']) {
    for (const width of [1440, 820, 390]) {
      for (const dir of ['TB', 'LR']) {
        if (dir === 'LR' && width !== 1440) continue;
        await page.setViewportSize({ width, height: 900 });
        await page.goto(origin + '/');
        await page.evaluate((d) => localStorage.setItem('vori.workflow.orientation', d), dir);
        await page.goto(`${origin}/extensions/workflows/${slug}`);
        await injectState(page, {
          queries: ['ext.read', 'ext.workflow_report', 'ext.workflow_runs', 'ext.workflow_run'],
          slices: {
            extensions: {
              agents: [], skills: [], triggers: [], integrations: [], surfaces: [], vocabulary: {},
              packs: [], counts: {}, policy: {},
              workflows: [{
                kind: 'workflow', slug, name: def.name ?? 'Catalogue rebuild', use_when: def.use_when ?? 'Rebuild attention, phase by phase.',
                enabled: true, products: [], system: false, source: null, modified: null,
                update_available: false, auto_update: 'inherit', updated_at: 0, description: '',
                trigger: null, step_count: (def.steps ?? []).length,
              }],
            },
          },
        });
        await page.evaluate(async ({ def, theme }) => {
          const { connection } = await import('/src/connection/connection.ts');
          const { queryClient } = await import('/src/connection/query.ts');
          const { useLive } = await import('/src/store/live.ts');
          const { useView } = await import('/src/store/view.ts');
          useView.getState().set({ theme: theme === 'dark' ? 'dark-iris' : 'light-iris', zoom: 1 });
          connection.act = () => {};
          connection.query = async (name) => (name === 'ext.read' ? { envelope: def } : name === 'ext.workflow_runs' ? { runs: [] } : {});
          queryClient.clear();
          useLive.getState().setConn('live');
          const { useWiredStore } = await import('/src/store/wired.ts');
          useWiredStore.setState({ ready: true });
        }, { def, theme });
        await page.evaluate(() => document.fonts.ready);
        await page.getByText('warming up', { exact: true }).waitFor({ state: 'hidden' });
        await page.waitForTimeout(600);
        const tag = `${width}-${theme}`;
        await page.screenshot({ path: join(out, `overview-${dir}-${tag}.png`) });
        if (dir === 'TB' && width === 1440) {
          await page.getByRole('button', { name: 'Edit name' }).locator('..').hover();
          await page.waitForTimeout(250);
          await page.screenshot({ path: join(out, `hover-${tag}.png`) });
          await page.getByRole('button', { name: 'Edit name' }).click();
          await page.waitForTimeout(250);
          await page.screenshot({ path: join(out, `editing-${tag}.png`) });
          await page.keyboard.press('Escape');
        }
        if (dir === 'TB') {
          await page.getByRole('region', { name: 'steps' }).getByRole('button').nth(1).click();
          await page.waitForTimeout(400);
          await page.screenshot({ path: join(out, `step-${tag}.png`) });
        }
      }
    }
  }
  console.log(errors.length ? `page errors:\n${errors.join('\n')}` : 'no page errors');
} finally {
  await app.close();
}
