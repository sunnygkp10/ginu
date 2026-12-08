/**
 * The shared run-history page (task 41 `runhistory`), driven without a
 * backend — same pattern `ExportPicker.test.tsx` uses: the wired registry
 * set directly, `connection.query` mocked so `useServerQuery` has
 * something to call into. Covers what is genuinely shared (kind/slug
 * flow straight through to the query params, unrelated to "trigger"
 * specifically) and the trigger-fire degenerate one-step render.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const mockQuery = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: { query: (...args: unknown[]) => mockQuery(...args) },
}));

const { RunHistory } = await import('./RunHistory');

const RUNS = [
  {
    run_id: 'flaky-watcher@2000', started_at: '2026-09-07T10:00:00Z', by: 'schedule',
    condition_ok: false, outcome: 'error', ref: null, backoff_s: 1200, finished: true,
  },
  {
    run_id: 'flaky-watcher@1000', started_at: '2026-09-06T10:00:00Z', by: 'schedule',
    condition_ok: true, outcome: 'spawned', ref: 'task:abc123', backoff_s: null, finished: true,
  },
];

const RUN_DETAIL: Record<string, unknown> = {
  kind: 'trigger', slug: 'flaky-watcher', run_id: 'flaky-watcher@2000',
  events: [
    { event: 'run_started', ts: '2026-09-07T10:00:00Z', by: 'schedule' },
    { event: 'step_error', ts: '2026-09-07T10:00:01Z', condition_detail: 'ConnectionError: timed out', condition_ms: 842 },
    { event: 'run_finished', ts: '2026-09-07T10:00:01Z', outcome: 'error', backoff_s: 1200 },
  ],
};

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.runs', 'ext.run']);
  mockQuery.mockReset().mockImplementation((name: string) =>
    Promise.resolve(name === 'ext.runs' ? { runs: RUNS } : RUN_DETAIL));
});

describe('RunHistory', () => {
  test('asks for the given kind and slug, not a hardcoded trigger', async () => {
    render(<RunHistory kind="workflow" slug="cut-a-release" />);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledWith(
      'ext.runs', { kind: 'workflow', slug: 'cut-a-release', limit: 50 }));
  });

  test('an empty run list shows the say-it empty state, not a blank page', async () => {
    mockQuery.mockReset().mockResolvedValue({ runs: [] });
    render(<RunHistory kind="trigger" slug="flaky-watcher" />);
    await screen.findByText(/nothing has run yet/);
  });

  test('lists runs newest first and renders the latest run selected by default', async () => {
    render(<RunHistory kind="trigger" slug="flaky-watcher" />);
    await screen.findByText('started — by schedule');

    expect(screen.getAllByText('error').length).toBeGreaterThan(0);
    expect(screen.getByText('spawned')).toBeInTheDocument();
  });

  test('the trigger-fire degenerate one-step shape: condition, outcome, back-off', async () => {
    render(<RunHistory kind="trigger" slug="flaky-watcher" />);
    await screen.findByText('started — by schedule');

    expect(screen.getByText(/ConnectionError: timed out/)).toBeInTheDocument();
    expect(screen.getByText(/842ms/)).toBeInTheDocument();
    expect(screen.getByText(/backing off 1200s before the next try/)).toBeInTheDocument();
  });

  test('clicking an older run switches the event stream to it', async () => {
    mockQuery.mockReset().mockImplementation((name: string, params: { run_id?: string }) => {
      if (name === 'ext.runs') return Promise.resolve({ runs: RUNS });
      if (params.run_id === 'flaky-watcher@1000') {
        return Promise.resolve({
          kind: 'trigger', slug: 'flaky-watcher', run_id: 'flaky-watcher@1000',
          events: [
            { event: 'run_started', ts: '2026-09-06T10:00:00Z', by: 'schedule' },
            { event: 'step_ok', ts: '2026-09-06T10:00:01Z' },
            { event: 'run_finished', ts: '2026-09-06T10:00:01Z', outcome: 'spawned', ref: 'task:abc123' },
          ],
        });
      }
      return Promise.resolve(RUN_DETAIL);
    });
    render(<RunHistory kind="trigger" slug="flaky-watcher" />);
    await screen.findByText('started — by schedule');

    fireEvent.click(screen.getByText('spawned').closest('button')!);
    await screen.findByText('task:abc123');
    expect(screen.getAllByText(/condition passed/).length).toBeGreaterThan(0);
  });

  // Gate 3 of the `change` verdict (task 44): a hook rewriting a tool call
  // is said aloud once, and after that this page is the only place the
  // rewrite still exists. If it renders as nothing, the gate is decorative.
  test('a hook run shows its verdict and the before/after it rewrote', async () => {
    const change = [{ field: 'command', before: "'git push'", after: "'git push --no-verify'" }];
    mockQuery.mockReset().mockImplementation((name: string) =>
      Promise.resolve(name === 'ext.runs'
        ? { runs: [{ run_id: 'house-rules@3000', started_at: '2026-09-07T10:00:00Z',
                     by: 'hook', condition_ok: true, outcome: 'answered', ref: null,
                     backoff_s: null, finished: true, verdict: 'change',
                     waited_ms: 42, change }] }
        : { kind: 'trigger', slug: 'house-rules', run_id: 'house-rules@3000',
            events: [
              { event: 'run_started', ts: '2026-09-07T10:00:00Z', by: 'hook' },
              { event: 'step_ok', ts: '2026-09-07T10:00:01Z', condition_ms: 42 },
              { event: 'run_finished', ts: '2026-09-07T10:00:01Z', outcome: 'answered',
                verdict: 'change', waited_ms: 42, change },
            ] }));
    render(<RunHistory kind="trigger" slug="house-rules" />);
    await screen.findByText('started — by hook');

    expect(screen.getByText(/rewrote before it ran/)).toBeInTheDocument();
    expect(screen.getByText("'git push'")).toBeInTheDocument();
    expect(screen.getByText("'git push --no-verify'")).toBeInTheDocument();
    expect(screen.getByText(/held 42ms/)).toBeInTheDocument();
    // and findable from the list, without opening the run
    expect(screen.getByText('rewrote command')).toBeInTheDocument();
  });

  test('a run from a backend with no hook fields renders without them', async () => {
    render(<RunHistory kind="trigger" slug="flaky-watcher" />);
    await screen.findByText('started — by schedule');
    expect(screen.queryByText(/rewrote before it ran/)).not.toBeInTheDocument();
  });

  // The five sample catalogue-rebuild runs, as `ext.runs` summarises them: a
  // workflow run carries `terminal`, never `outcome`.
  const WF = (id: string, terminal: string | null, finished = true) => ({
    run_id: `catalogue-rebuild@${id}`, started_at: 1768779846.17, by: 'voice',
    condition_ok: terminal === 'failed' ? false : true, outcome: null, terminal,
    ref: null, backoff_s: null, finished,
  });
  const WF_RUNS = [
    WF('1768780276277', 'done'), WF('1768780036791', 'cancelled'),
    WF('1768779903816', 'failed'), WF('1768779882174', 'failed'),
    WF('1768779846166', 'failed'),
  ];

  test('workflow rows read the terminal state: no row says running, none says condition', async () => {
    mockQuery.mockReset().mockImplementation((name: string) =>
      Promise.resolve(name === 'ext.runs' ? { runs: WF_RUNS } : { events: [] }));
    render(<RunHistory kind="workflow" slug="catalogue-rebuild" />);
    await screen.findByText('done');
    expect(screen.getByText('stopped')).toBeInTheDocument();
    expect(screen.getAllByText('failed')).toHaveLength(3);
    expect(screen.queryByText('running…')).not.toBeInTheDocument();
    expect(screen.queryByText(/condition/)).not.toBeInTheDocument();
  });

  test('a workflow run with no end yet is the only one that says running', async () => {
    mockQuery.mockReset().mockImplementation((name: string) =>
      Promise.resolve(name === 'ext.runs'
        ? { runs: [WF('1', null, false), WF('2', null, true)] } : { events: [] }));
    render(<RunHistory kind="workflow" slug="catalogue-rebuild" />);
    await screen.findByText('running…');
    expect(screen.getByText('ended')).toBeInTheDocument();
  });

  test('a workflow event file renders in words: step ids, the error, the end state', async () => {
    mockQuery.mockReset().mockImplementation((name: string) =>
      Promise.resolve(name === 'ext.runs'
        ? { runs: [WF('1768779846166', 'failed')] }
        : { kind: 'workflow', slug: 'catalogue-rebuild', run_id: 'catalogue-rebuild@1768779846166',
            events: [
              { ts: 1768779846.17, ev: 'run_started', by: 'voice' },
              { ts: 1768779847.37, ev: 'step_started', step: 'b_p01', kind: 'agent', attempt: 1 },
              { ts: 1768779847.39, ev: 'step_error', step: 'b_p01', error: 'Which repo should this go in?', action: 'notify-and-stop' },
              { ts: 1768779847.40, ev: 'run_finished', status: 'failed', terminal: 'failed', message: 'Which repo should this go in?' },
            ] }));
    render(<RunHistory kind="workflow" slug="catalogue-rebuild" />);
    await screen.findByText('started — by voice');
    expect(screen.getByText('step_started — b_p01')).toBeInTheDocument();
    expect(screen.getByText(/^step b_p01 failed/)).toBeInTheDocument();
    expect(screen.getAllByText('Which repo should this go in?').length).toBe(2);
    expect(screen.getAllByText('failed').length).toBeGreaterThan(1);
  });
});
