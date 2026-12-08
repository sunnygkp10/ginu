/**
 * The run detail over the 38-event catalogue-rebuild run, as the
 * server's read model turns it into rows (`sampleRuns/catalogue-rebuild-run5.json`),
 * and over the three-branch parallel log for the phase grouping.
 */
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { WorkflowRunDetail } from 'vori-types';
import { renderWithProviders as render } from '../../../testUtils';
import { useLive } from '../../../store/live';
import { useWiredStore } from '../../../store/wired';
import { queryClient } from '../../../connection/query';
import real from './sampleRuns/catalogue-rebuild-run5.json';
import fan from './sampleRuns/fanout-three-run.json';
import { groupByPhase, nextActionText } from './timelineModel';

const mockQuery = vi.fn();
vi.mock('../../../connection/connection', () => ({
  connection: { query: (...a: unknown[]) => mockQuery(...a), act: vi.fn() },
}));

const { RunDetailScreen } = await import('./RunDetailScreen');

function open(detail: unknown, id = 'catalogue-rebuild@1768780276277') {
  mockQuery.mockResolvedValue(detail);
  return render(
    <MemoryRouter initialEntries={[`/extensions/workflows/catalogue-rebuild/runs/${encodeURIComponent(id)}`]}>
      <Routes><Route path="/extensions/workflows/:slug/runs/:runId" element={<RunDetailScreen />} /></Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({ extensions: 1 }, [], [], undefined, ['ext.workflow_run']);
  mockQuery.mockReset();
});

describe('run detail, the real run', () => {
  test('asks for the run by its id and says how it ended', async () => {
    open(real);
    await screen.findByText(/ of 22 steps/);
    expect(mockQuery).toHaveBeenCalledWith('ext.workflow_run',
      { slug: 'catalogue-rebuild', run_id: 'catalogue-rebuild@1768780276277' });
    expect(screen.getByText(/by voice · took 1h 17m/)).toBeTruthy();
    expect(screen.getByText('14 of 22 steps · ran the current version')).toBeTruthy();
  });

  test('every step attempt is a row with its real length, in order', async () => {
    open(real);
    await screen.findByText(/ of 22 steps/);
    const rows = [...document.querySelectorAll('[data-step]')];
    expect(rows.map((r) => r.getAttribute('data-step'))).toEqual(
      ['b_p01', 'v_p01', 'g_p01', 'b_p2', 'v_p2', 'g_p2', 'b_p3', 'v_p3', 'g_p3', 'b_p4', 'v_p4', 'g_p4', 'fail_p4', 'halt']);
    const len = (id: string) => within(document.querySelector(`[data-step="${id}"]`) as HTMLElement)
      .getByText((_, el) => el?.hasAttribute('data-length') ?? false).textContent;
    expect(len('b_p01')).toBe('4m 51s');
    expect(len('v_p01')).toBe('17m 21s');
    expect(len('g_p01')).toBe('0s');
  });

  test('run-level rows are there and a step row carries its verdict, tags and task', async () => {
    open(real);
    await screen.findByText(/ of 22 steps/);
    expect(document.querySelector('[data-event="run_started"]')?.textContent).toContain('Started by voice');
    expect(document.querySelector('[data-event="run_finished"]')?.textContent).toContain('Done');
    const first = document.querySelector('[data-step="b_p01"]') as HTMLElement;
    expect(first.textContent).toContain('already in place and fast-forwarded');
    expect(within(first).getByText(/^branch task\/wf-catalogue-rebuild-b-p01/)).toBeTruthy();
    expect(within(first).getByText('open task ↗').getAttribute('href')).toContain('/tasks?task=');
  });

  test('an older-version run says so', async () => {
    open({ ...real, older_version: true });
    expect(await screen.findByText(/Ran an older version/)).toBeTruthy();
  });
});

describe('failed and live rows', () => {
  const step = {
    type: 'step', step: 's1', title: 'Verify phase 2', kind: 'agent', agent: 'verify', phase: '',
    branch: '', attempt: 1, started_at: 1768780000, ended_at: 1768780100, duration_s: 100,
    state: 'failed', verdict: '', tags: [], error: 'two tests red:\n  a\n  b', next_action: 'stop', task: '',
  };
  const base = { ...real, status: 'failed', timeline: [step] } as unknown as WorkflowRunDetail;

  test('a failed row shows the whole error and what the engine did next', async () => {
    open(base);
    const row = await waitRow('s1');
    expect(row.textContent).toContain('two tests red:');
    expect(row.textContent).toContain('b');
    expect(within(row).getByText('Stopped the run')).toBeTruthy();
    expect(within(row).getByText('Verify phase 2')).toBeTruthy();
  });

  test('a live run shows the step in flight with a running timer', async () => {
    const started = Date.now() / 1000 - 125;
    open({ ...base, status: 'running', finished_at: null,
      timeline: [{ ...step, state: 'running', ended_at: null, duration_s: null, error: '', started_at: started }] });
    const row = await waitRow('s1');
    expect(within(row).getByText(/^2m 0\ds$/)).toBeTruthy();
    expect(screen.getByText('Open workflow')).toBeTruthy();
  });
});

async function waitRow(id: string) {
  await screen.findByText(/steps/);
  return document.querySelector(`[data-step="${id}"]`) as HTMLElement;
}

describe('timeline model', () => {
  test('consecutive steps with one phase get a header with their total time', () => {
    const items = groupByPhase((fan as unknown as WorkflowRunDetail).timeline);
    const phases = items.filter((i) => i.kind === 'phase');
    expect(phases.map((p) => p.kind === 'phase' && p.phase)).toContain('Plan');
    expect(items.filter((i) => i.kind === 'row').length).toBe((fan as unknown as WorkflowRunDetail).timeline.length);
  });

  test('steps without a phase are listed flat', () => {
    const items = groupByPhase((real as unknown as WorkflowRunDetail).timeline);
    expect(items.some((i) => i.kind === 'phase')).toBe(false);
  });

  test('what the engine did next, in words', () => {
    expect(nextActionText('retry')).toBe('Retried');
    expect(nextActionText('stop')).toBe('Stopped the run');
    expect(nextActionText('')).toBe('');
  });
});

describe('graph switch', () => {
  test('Graph draws the snapshot read-only, every node painted by its last attempt', async () => {
    open(real);
    await screen.findByText(/ of 22 steps/);
    expect(document.querySelector('[data-run-graph]')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }));
    expect(document.querySelector('[data-run-graph]')).not.toBeNull();
    expect(document.querySelector('[data-timeline]')).toBeNull();
    const node = (id: string) => document.querySelector(`[data-node="${id}"]`) as HTMLElement;
    expect(node('b_p01').getAttribute('data-run-state')).toBe('ok');
    expect(node('b_p01').textContent).toContain('4m 51s');
    // steps this run never reached are drawn, quietly, with no state
    const unreached = [...document.querySelectorAll('[data-node]')]
      .filter((n) => n.getAttribute('data-run-state') === 'not-reached');
    expect(unreached.length).toBe(22 - 14);
    expect(document.querySelectorAll('[data-node]').length).toBe(22);
  });

  test('a clicked node is found in the timeline when the switch is flipped back', async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    open(real);
    await screen.findByText(/ of 22 steps/);
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }));
    fireEvent.click(document.querySelector('[data-node="v_p3"]') as HTMLElement);
    expect(scroll).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Timeline' }));
    expect(scroll).toHaveBeenCalledTimes(1);
    expect((scroll.mock.contexts[0] as HTMLElement).getAttribute('data-step')).toBe('v_p3');
  });

  test('a run with no recorded definition says so instead of drawing nothing', async () => {
    open({ ...real, definition: {} });
    await screen.findByText(/ of 22 steps/);
    fireEvent.click(screen.getByRole('button', { name: 'Graph' }));
    expect(screen.getByText(/no recorded definition/)).toBeTruthy();
  });
});
