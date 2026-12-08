#!/usr/bin/env node
/**
 * Screens for the workflow run list and run detail (redesign plan phase R):
 * this worktree's vori-web on a spare port through verify-serve.mjs, no
 * backend, the sample catalogue-rebuild run records injected as the answers
 * to `ext.workflow_runs` / `ext.workflow_run`. Never 5173, one headless
 * browser, closed in a finally.
 *
 *   node vori-web/scripts/verify-workflow-runs.mjs <out-dir> [--graph]
 *
 * Writes <out-dir>/<screen>-<width>-<light|dark>.png for 1440, 820, 390.
 */
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { injectState, openVerifyApp } from './verify-serve.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const worktree = resolve(here, '..', '..');
const out = resolve(process.argv[2] ?? '/tmp/wf-runs-shots');
const graph = process.argv.includes('--graph');
mkdirSync(out, { recursive: true });

const dir = join(here, '..', 'src', 'extensions', 'workflows', 'runs', 'sampleRuns');
const read = (f) => JSON.parse(readFileSync(join(dir, f), 'utf8'));
const list = read('catalogue-rebuild-runs.json');
const done = read('catalogue-rebuild-run5.json');
const fan = read('fanout-three-run.json');
const now = Date.now() / 1000;

// A live run: the real run cut after its fifth step, the next one in flight.
const liveRows = done.timeline.slice(0, 5);
liveRows.push({ ...done.timeline[5], state: 'running', ended_at: null, duration_s: null,
  started_at: now - 375, verdict: '', tags: [] });
const live = { ...done, run_id: 'catalogue-rebuild@live', status: 'running', pause: '', finished_at: null,
  started_at: now - 3000, duration_s: 3000, steps_done: 4, reopened: 1,
  current: [{ step: 'v_p2', title: 'Verify phase 2' }], timeline: liveRows };
// A failed run: the real timeline with its fifth step failing.
const failRows = done.timeline.slice(0, 5);
failRows.push({ ...done.timeline[5], state: 'failed', verdict: '', tags: [],
  error: 'Two tests are red: test_attention_door and test_fold_ids.\nThe verify agent could not reproduce the green run.',
  next_action: 'stop' });
failRows.push({ type: 'event', event: 'run_finished', started_at: failRows[5].ended_at, ended_at: failRows[5].ended_at,
  text: 'Failed: two tests red', step: '', branch: '', status: 'failed' });
const failed = { ...done, run_id: 'catalogue-rebuild@fail', status: 'failed', reason: 'two tests red',
  steps_done: 4, timeline: failRows };
const runs = { runs: [{ ...live, current: live.current }, ...list.runs] };
const details = Object.fromEntries([done, live, failed, fan].map((d) => [d.run_id, d]));

const shots = [
  ['list', '/extensions/workflows/catalogue-rebuild/runs'],
  ['detail', `/extensions/workflows/catalogue-rebuild/runs/${encodeURIComponent(done.run_id)}`],
  ['live', `/extensions/workflows/catalogue-rebuild/runs/${encodeURIComponent(live.run_id)}`],
  ['failed', `/extensions/workflows/catalogue-rebuild/runs/${encodeURIComponent(failed.run_id)}`],
  ['parallel', `/extensions/workflows/fanout-three/runs/${encodeURIComponent(fan.run_id)}`],
];

const app = await openVerifyApp({ worktree, route: '/' });
try {
  const { page, origin } = app;
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  for (const [name, route] of shots) {
    for (const theme of ['light', 'dark']) {
      for (const width of [1440, 820, 390]) {
        await page.setViewportSize({ width, height: 900 });
        await page.goto(origin + route);
        await injectState(page, {
          queries: ['ext.workflow_runs', 'ext.workflow_run', 'ext.read'],
          slices: {
            extensions: {
              agents: [], skills: [], triggers: [], integrations: [], surfaces: [], vocabulary: {},
              packs: [], counts: {}, policy: {},
              workflows: ['catalogue-rebuild', 'fanout-three'].map((slug) => ({
                kind: 'workflow', slug, name: slug, use_when: 'x', enabled: true, products: [], system: false,
                source: null, modified: null, update_available: false, auto_update: 'inherit',
                updated_at: 0, description: '', trigger: null, step_count: 22,
              })),
            },
          },
        });
        await page.evaluate(async ({ runs, details, theme, graph }) => {
          const { connection } = await import('/src/connection/connection.ts');
          const { queryClient } = await import('/src/connection/query.ts');
          const { useLive } = await import('/src/store/live.ts');
          const { useView } = await import('/src/store/view.ts');
          useView.getState().set({ theme: theme === 'dark' ? 'dark-iris' : 'light-iris', zoom: 1 });
          connection.act = () => {};
          connection.query = async (name, params = {}) => {
            if (name === 'ext.workflow_runs') return runs;
            if (name === 'ext.workflow_run') return details[params.run_id];
            return {};
          };
          queryClient.clear();
          useLive.getState().setConn('live');
          const { useWiredStore } = await import('/src/store/wired.ts');
          useWiredStore.setState({ ready: true });
        }, { runs, details, theme, graph });
        await page.evaluate(() => document.fonts.ready);
        await page.getByText('warming up', { exact: true }).waitFor({ state: 'hidden' });
        await page.waitForTimeout(500);
        if (graph && name !== 'list') {
          const sw = page.getByRole('button', { name: 'Graph', exact: true });
          if (await sw.count()) { await sw.click(); await page.waitForTimeout(300); }
        }
        await page.screenshot({ path: join(out, `${name}${graph && name !== 'list' ? '-graph' : ''}-${width}-${theme}.png`), fullPage: false });
      }
    }
  }
  console.log(errors.length ? `page errors:\n${errors.join('\n')}` : 'no page errors');
} finally {
  await app.close();
}
