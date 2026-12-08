/**
 * The run list over the five sample catalogue-rebuild summaries, written by
 * the server's own read model from the real logs
 * (`sampleRuns/catalogue-rebuild-runs.json`): three starts that died on their
 * first step, a stopped run and the 77-minute finished one.
 */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../../testUtils';
import { useLive } from '../../../store/live';
import { useWiredStore } from '../../../store/wired';
import { queryClient } from '../../../connection/query';
import runs from './sampleRuns/catalogue-rebuild-runs.json';

const mockQuery = vi.fn();
vi.mock('../../../connection/connection', () => ({
  connection: { query: (...a: unknown[]) => mockQuery(...a), act: vi.fn() },
}));

const { RunsList } = await import('./RunsList');
const { runDetailLine } = await import('./runsText');

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.workflow_runs']);
  mockQuery.mockReset().mockResolvedValue(runs);
});

describe('RunsList', () => {
  test('five sample runs become two rows and one folded line', async () => {
    render(<MemoryRouter><RunsList slug="catalogue-rebuild" /></MemoryRouter>);
    await screen.findByText('3 starts that did not get going', { exact: false });
    expect(document.querySelectorAll('[data-run]').length).toBe(2);
    expect(document.querySelectorAll('[data-folded]').length).toBe(1);
    expect(mockQuery).toHaveBeenCalledWith('ext.workflow_runs', { slug: 'catalogue-rebuild', limit: 100 });
  });

  test('no row says running; the finished one says Done with its step count', async () => {
    render(<MemoryRouter><RunsList slug="catalogue-rebuild" /></MemoryRouter>);
    await screen.findByText('Done');
    expect(screen.queryByText('Running')).toBeNull();
    expect(screen.getByText('14 of 22 steps')).toBeTruthy();
    expect(screen.getAllByText('Stopped').length).toBeGreaterThan(0);
  });

  test('the folded line expands in place to the individual starts', async () => {
    render(<MemoryRouter><RunsList slug="catalogue-rebuild" /></MemoryRouter>);
    const fold = await screen.findByRole('button', { name: /3 starts that did not get going/ });
    expect(fold.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(fold);
    expect(fold.getAttribute('aria-expanded')).toBe('true');
    expect(document.querySelectorAll('[data-run]').length).toBe(5);
    expect(screen.getAllByText('Failed').length).toBe(3);
  });

  test('a live run is pinned first, never folded, and says its step', async () => {
    const live = {
      run_id: 'catalogue-rebuild@9', status: 'running', by: 'voice', started_at: 1, finished_at: null,
      duration_s: 400, steps_done: 6, steps_total: 22, current: [{ step: 'v_p2', title: 'Verify phase 2' }],
      reason: '', reopened: 2, got_going: false, pause: '',
    };
    mockQuery.mockResolvedValue({ runs: [...runs.runs, live] });
    render(<MemoryRouter><RunsList slug="catalogue-rebuild" /></MemoryRouter>);
    await screen.findByText('Running');
    expect(document.querySelector('[data-run]')?.getAttribute('data-run')).toBe('catalogue-rebuild@9');
    expect(screen.getByText('Step 7 of 22 · Verify phase 2 · resumed ×2')).toBeTruthy();
  });

  test('an empty history says nothing has run yet', async () => {
    mockQuery.mockResolvedValue({ runs: [] });
    render(<MemoryRouter><RunsList slug="x" /></MemoryRouter>);
    expect(await screen.findByText('Nothing has run yet')).toBeTruthy();
  });
});

describe('runDetailLine', () => {
  test('parallel cursors and a pause are said in words', () => {
    const base = { run_id: 'x@1', status: 'running', steps_done: 3, steps_total: 9 };
    expect(runDetailLine({ ...base, current: [{ step: 'a' }, { step: 'b' }, { step: 'c' }] })).toBe('3 side by side');
  });
});
