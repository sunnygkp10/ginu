import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, test } from 'vitest';
import type { WorkflowRunDetail } from 'vori-types';
import { StatusStrip } from './StatusStrip';
import { stripModel } from './stripModel';
import type { WorkflowRunActivity } from './types';

const NOW = Date.UTC(2026, 10, 15, 0, 20, 0);
const titleOf = (id: string) => ({ v2: 'Verify phase 2', b2: 'Build phase 2' } as Record<string, string>)[id] ?? id;

const live = (over: Partial<WorkflowRunActivity> = {}): WorkflowRunActivity => ({
  run_id: 'wf@1', workflow: 'wf', name: 'wf', status: 'running', by: 'voice', step: 'v2',
  step_index: 8, step_count: 22, started_at: NOW / 1000 - 360, updated_at: 0, message: '', error: '',
  armed: [], older_version: false, ...over,
});

const detail = (over: Partial<WorkflowRunDetail> = {}): WorkflowRunDetail => ({
  run_id: 'wf@1', status: 'done', by: 'voice', started_at: NOW / 1000 - 4620, finished_at: NOW / 1000,
  duration_s: 4620, steps_done: 22, steps_total: 22, current: [], reason: '', reopened: 0,
  got_going: true, pause: '', slug: 'wf', definition: {}, older_version: false,
  timeline: [{
    type: 'step', step: 'b2', title: 'Build phase 2', kind: 'agent', agent: 'standard', phase: '',
    branch: '', attempt: 1, started_at: 1, ended_at: 2, duration_s: 1, state: 'ok',
    verdict: 'Built it; 11 commits.', tags: [], error: '', next_action: '', task: '',
  }],
  ...over,
});

const html = (m: NonNullable<ReturnType<typeof stripModel>>) => render(
  <MemoryRouter><StatusStrip model={m} slug="wf" /></MemoryRouter>);

describe('stripModel with several cursors', () => {
  const side = live({
    step: 'b2', steps: [{ step: 'b2', branch: 'b2' }, { step: 'v2', branch: 'v2' }, { step: 'x3', branch: 'x3' }],
    fans: { f: { join: 'j', joined: false, branches: { b2: 'running', v2: 'waiting-lock', x3: 'running' } } },
  });
  test('names how many run side by side, each by title, and how many wait for the merge', () => {
    const m = stripModel({ live: side, detail: undefined, titleOf, now: NOW })!;
    expect(m.headline).toContain('3 side by side: Build phase 2, Verify phase 2, x3');
    expect(m.headline).toContain('1 waiting for the merge');
    expect(m.live).toBe(true);
  });
  test('one cursor reads as before', () => {
    const m = stripModel({ live: live({ steps: [{ step: 'v2', branch: '' }] }), detail: undefined, titleOf, now: NOW })!;
    expect(m.headline).not.toContain('side by side');
    expect(m.headline).toContain('Verify phase 2');
  });
  test('pausing names every step in flight', () => {
    const m = stripModel({ live: { ...side, pause: 'after_step' }, detail: undefined, titleOf, now: NOW })!;
    expect(m.headline).toContain('Pausing after Build phase 2, Verify phase 2, x3');
  });
});

describe('stripModel', () => {
  test('nothing live and nothing remembered shows no strip', () => {
    expect(stripModel({ live: undefined, detail: undefined, titleOf, now: NOW })).toBeNull();
  });
  test('running: step by title, elapsed, step n of m, last verdict', () => {
    const m = stripModel({ live: live(), detail: detail({ status: 'running' }), titleOf, now: NOW })!;
    expect(m.state).toBe('running');
    expect(m.live).toBe(true);
    expect(m.headline).toContain('Verify phase 2');
    expect(m.headline).toContain('6m in');
    expect(m.headline).toContain('step 9 of 22');
    expect(m.last).toBe('Build phase 2: Built it; 11 commits.');
  });
  test('a pause waiting on the step reads "Pausing after <step>"', () => {
    const m = stripModel({ live: live({ pause: 'after_step' }), detail: undefined, titleOf, now: NOW })!;
    expect(m.state).toBe('pausing');
    expect(m.headline).toContain('Pausing after Verify phase 2');
  });
  test('paused is its own state, still live', () => {
    const m = stripModel({ live: live({ status: 'paused', pause: 'after_step' }), detail: undefined, titleOf, now: NOW })!;
    expect(m.state).toBe('paused');
    expect(m.live).toBe(true);
  });
  test('waiting on you keeps the checkpoint state', () => {
    expect(stripModel({ live: live({ status: 'checkpoint' }), detail: undefined, titleOf, now: NOW })!.state)
      .toBe('checkpoint');
  });
  test('just ended, done: duration and step count', () => {
    const m = stripModel({ live: undefined, detail: detail(), titleOf, now: NOW })!;
    expect(m.live).toBe(false);
    expect(m.state).toBe('done');
    expect(m.headline).toBe('took 1h 17m · 22 of 22 steps');
  });
  test('just ended, failed: where and why', () => {
    const m = stripModel({
      live: undefined, titleOf, now: NOW,
      detail: detail({
        status: 'failed', reason: 'two tests red',
        timeline: [{
          type: 'step', step: 'v2', title: 'Verify phase 2', kind: 'agent', agent: 'verify', phase: '',
          branch: '', attempt: 1, started_at: 1, ended_at: 2, duration_s: 1, state: 'failed',
          verdict: '', tags: [], error: 'two tests red', next_action: 'stop', task: '',
        }],
      }),
    })!;
    expect(m.state).toBe('failed');
    expect(m.headline).toContain('at Verify phase 2: two tests red');
  });
  test('just ended, stopped and ended-with-no-record use their words', () => {
    expect(stripModel({ live: undefined, detail: detail({ status: 'cancelled' }), titleOf })!.state).toBe('cancelled');
    expect(stripModel({ live: undefined, detail: detail({ status: 'ended' }), titleOf })!.state).toBe('ended');
  });
});

describe('StatusStrip', () => {
  test.each([
    ['running', 'Running'], ['pausing', 'Pausing after this step'], ['paused', 'Paused'],
    ['checkpoint', 'Waiting on you'], ['done', 'Done'], ['failed', 'Failed'],
    ['cancelled', 'Stopped'], ['ended', 'Ended, no record'],
  ])('%s reads %s', (state, word) => {
    const live = ['running', 'pausing', 'paused', 'checkpoint'].includes(state);
    html({ runId: 'wf@1', state, tone: 'muted', live, headline: 'x', last: '' });
    expect(screen.getByText(word)).toBeTruthy();
  });
  test('only a live strip carries the live mark, and Open run links to the run', () => {
    const { container, unmount } = html({ runId: 'wf@1', state: 'running', tone: 'accent', live: true, headline: '', last: 'Last thing' });
    expect(container.querySelector('[data-strip-live]')).not.toBeNull();
    expect(screen.getByText('Open run').getAttribute('href')).toBe('/extensions/workflows/wf/runs/wf%401');
    expect(screen.getByText(/Last thing/)).toBeTruthy();
    unmount();
    const ended = html({ runId: 'wf@1', state: 'done', tone: 'ok', live: false, headline: '', last: '' });
    expect(ended.container.querySelector('[data-strip-live]')).toBeNull();
  });
});
