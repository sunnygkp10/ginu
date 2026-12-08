#!/usr/bin/env node
/**
 * Screens for parallel steps on screen (redesign plan phase V): the run
 * timeline's fan block over P10's three-branch log (done, and a variant
 * with a lock wait and a failed branch), and the workflow page with three
 * cursors in flight. verify-serve.mjs on this worktree, no backend, state
 * injected. Never 5173 or 8765; one headless browser, closed in a finally.
 *
 *   node vori-web/scripts/verify-workflow-fan.mjs <out-dir> [timeline|canvas]
 *
 * Writes <out-dir>/<screen>-<width>-<light|dark>.png for 1440, 820, 390.
 */
import { mkdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { injectState, openVerifyApp } from './verify-serve.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const worktree = resolve(here, '..', '..');
const out = resolve(process.argv[2] ?? '/tmp/wf-fan-shots');
const only = process.argv[3] ?? 'all';
mkdirSync(out, { recursive: true });

const fan = JSON.parse(readFileSync(join(here, '..', 'src', 'extensions', 'workflows', 'runs', 'sampleRuns', 'fanout-three-run.json'), 'utf8'));
const now = Date.now() / 1000;

// The variant: Check C fails, Merge B is held by the lock, the join reports it.
const failedRows = fan.timeline.map((r) => {
  if (r.type === 'fan') {
    const lanes = r.lanes.map((l) => l.branch === 'bc'
      ? { ...l, state: 'failed', error: 'Two tests are red: test_attention_door and test_fold_ids.',
          rows: l.rows.filter((x) => x.type === 'step').map((x) => ({ ...x, state: 'failed', verdict: '', tags: [],
            error: 'Two tests are red: test_attention_door and test_fold_ids.', next_action: 'stop' })) }
      : l.branch === 'bb' ? { ...l, state: 'waiting-lock', rows: l.rows.slice(0, 2) } : l);
    return { ...r, state: 'failed', passed: ['ba'], failed: ['bc'], lanes };
  }
  if (r.type === 'event' && r.event === 'fan_joined') {
    return { ...r, text: 'Joined: 1 of 3 passed. Stopped here; Build A is merged.', passed: ['ba'], failed: ['bc'] };
  }
  return r;
}).filter((r) => !(r.type === 'step' && ['join', 'end'].includes(r.step)) && !(r.type === 'event' && r.event === 'run_finished'));
const failed = { ...fan, run_id: 'fanout-three@fail', status: 'failed', reason: '1 of 3 branches passed',
  steps_done: 4, timeline: failedRows };

const live = {
  run_id: 'fanout-three@live', workflow: 'fanout-three', name: 'fanout-three', status: 'running', by: 'voice',
  step: 'ba', step_index: 1, step_count: 8, started_at: now - 540, updated_at: now, message: 'splitting',
  error: '', armed: [], older_version: false, history: [{ step: 'plan', status: 'ok' }],
  steps: [{ step: 'ba', branch: 'ba' }, { step: 'mb', branch: 'bb' }, { step: 'bc', branch: 'bc' }],
  fans: { plan: { join: 'join', joined: false, branches: { ba: 'running', bb: 'waiting-lock', bc: 'running' } } },
};

const base = '/extensions/workflows/fanout-three';
const shots = [
  ['timeline-done', `${base}/runs/${encodeURIComponent(fan.run_id)}`, 'timeline'],
  ['timeline-failed', `${base}/runs/${encodeURIComponent(failed.run_id)}`, 'timeline'],
  ['canvas-live', base, 'canvas'],
].filter(([, , kind]) => only === 'all' || only === kind);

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
          queries: ['ext.workflow_runs', 'ext.workflow_run', 'ext.read', 'ext.workflow_report'],
          slices: {
            extensions: {
              agents: [], skills: [], triggers: [], integrations: [], surfaces: [], vocabulary: {},
              packs: [], counts: {}, policy: {},
              workflows: [{
                kind: 'workflow', slug: 'fanout-three', name: 'fanout-three', use_when: 'x', enabled: true,
                products: [], system: false, source: null, modified: null, update_available: false,
                auto_update: 'inherit', updated_at: 0, description: 'Three branches, one merge lock.',
                trigger: null, step_count: 8,
              }],
            },
            ext_activity: { triggers: [], runs: name === 'canvas-live' ? [live] : [] },
          },
        });
        await page.evaluate(async ({ details, def, theme }) => {
          const { connection } = await import('/src/connection/connection.ts');
          const { queryClient } = await import('/src/connection/query.ts');
          const { useLive } = await import('/src/store/live.ts');
          const { useView } = await import('/src/store/view.ts');
          const { useWiredStore } = await import('/src/store/wired.ts');
          useView.getState().set({ theme: theme === 'dark' ? 'dark-iris' : 'light-iris', zoom: 1 });
          connection.act = () => {};
          connection.query = async (q, params = {}) => {
            if (q === 'ext.workflow_run') return details[params.run_id] ?? Object.values(details)[0];
            if (q === 'ext.workflow_runs') return { runs: [] };
            if (q === 'ext.read') return { envelope: def };
            if (q === 'ext.workflow_report') return { ok: true, problems: [] };
            return {};
          };
          queryClient.clear();
          useLive.getState().setConn('live');
          useWiredStore.setState({ ready: true });
        }, { details: { [fan.run_id]: fan, [failed.run_id]: failed }, def: fan.definition, theme });
        await page.evaluate(() => document.fonts.ready);
        await page.getByText('warming up', { exact: true }).waitFor({ state: 'hidden' });
        await page.waitForTimeout(600);
        await page.screenshot({ path: join(out, `${name}-${width}-${theme}.png`), fullPage: false });
      }
    }
  }
  console.log(errors.length ? `page errors:\n${errors.join('\n')}` : 'no page errors');
} finally {
  await app.close();
}
