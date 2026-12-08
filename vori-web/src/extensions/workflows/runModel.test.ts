import { describe, expect, test } from 'vitest';
import {
  durationText, foldRuns, foldedLabel, isLive, runHeadline, startedText, stateColor,
  stateTone, stateWord, type WorkflowRunRow,
} from './runModel';

/** The five sample catalogue-rebuild runs, as the run view will summarise
 *  them from `~/.vori/logs/workflows/catalogue-rebuild/` (times are the
 *  log's own epoch seconds; durations from first to last event). Given in
 *  the order the server lists them — not sorted — to prove the fold sorts. */
const REAL: WorkflowRunRow[] = [
  { run_id: 'catalogue-rebuild@1768779846166', status: 'failed', by: 'voice',
    started_at: 1768779846.170871, finished_at: 1768779847.403994, duration_s: 1.233,
    steps_done: 0, steps_total: 22, reason: 'Which repo should this go in?', got_going: false },
  { run_id: 'catalogue-rebuild@1768780276277', status: 'done', by: 'voice',
    started_at: 1768780276.2787352, finished_at: 1768784904.952302, duration_s: 4628.67,
    steps_done: 14, steps_total: 22, got_going: true },
  { run_id: 'catalogue-rebuild@1768779903816', status: 'failed', by: 'voice',
    started_at: 1768779903.81735, finished_at: 1768779904.028314, duration_s: 0.21,
    steps_done: 0, steps_total: 22, reason: 'Which repo should this go in?', got_going: false },
  { run_id: 'catalogue-rebuild@1768780036791', status: 'cancelled', by: 'voice',
    started_at: 1768780036.793427, finished_at: 1768780271.071038, duration_s: 234.28,
    steps_done: 0, steps_total: 22, got_going: true },
  { run_id: 'catalogue-rebuild@1768779882174', status: 'failed', by: 'voice',
    started_at: 1768779882.175189, finished_at: 1768779882.373706, duration_s: 0.2,
    steps_done: 0, steps_total: 22,
    reason: 'Which repo for catalogue-panel-site? ginu or vori-server?', got_going: false },
];

describe('state words and colours', () => {
  test('every state in the plan table has its word', () => {
    expect(['running', 'paused', 'pausing', 'waiting', 'queued', 'checkpoint', 'done',
            'failed', 'needs-human', 'cancelled', 'ended'].map(stateWord)).toEqual([
      'Running', 'Paused', 'Pausing after this step', 'Waiting', 'Queued', 'Waiting on you',
      'Done', 'Failed', 'Needs you', 'Stopped', 'Ended, no record']);
  });
  test('tones: accent only for running, never accent for a finished run', () => {
    expect(stateTone('running')).toBe('accent');
    expect(stateTone('done')).toBe('ok');
    expect(stateTone('failed')).toBe('error');
    expect(stateTone('checkpoint')).toBe('warning');
    expect(stateTone('needs-human')).toBe('warning');
    for (const s of ['paused', 'pausing', 'waiting', 'queued', 'cancelled', 'ended']) {
      expect(stateTone(s)).toBe('muted');
    }
    expect(stateColor('done')).toBe('var(--ok)');
  });
  test('an unknown state renders as itself, muted', () => {
    expect(stateWord('frozen')).toBe('Frozen');
    expect(stateTone('frozen')).toBe('muted');
  });
  test('live states', () => {
    expect(isLive('paused')).toBe(true);
    expect(isLive('done')).toBe(false);
  });
});

describe('durationText', () => {
  test.each([
    [0, '0s'], [0.2, '0s'], [48, '48s'], [60, '1m'], [234.28, '3m 54s'], [362, '6m 02s'],
    [1450, '24m 10s'], [3599, '59m 59s'], [3600, '1h'], [4628.67, '1h 17m'],
  ])('%s s reads %s', (s, text) => expect(durationText(s as number)).toBe(text));
  test('unreadable is empty', () => {
    expect(durationText(null)).toBe('');
    expect(durationText(undefined)).toBe('');
    expect(durationText(-3)).toBe('');
    expect(durationText(Number.NaN)).toBe('');
  });
});

describe('startedText', () => {
  const at = 1768780276.2787352;           // seconds, not ms
  const now = at * 1000;
  test('relative inside 24 hours, read as seconds', () => {
    expect(startedText(at, now + 20_000)).toBe('just now');
    expect(startedText(at, now + 12 * 60_000)).toBe('12m ago');
    expect(startedText(at, now + 3 * 3600_000)).toBe('3h ago');
  });
  test('a real date and time beyond a day, never 1970', () => {
    const text = startedText(at, now + 2 * 86400_000);
    expect(text).toMatch(/^\d{1,2} [A-Z][a-z]{2}, \d{2}:\d{2}$/);
    expect(text).not.toMatch(/1970/);
  });
  test('another year shows the year', () => {
    expect(startedText(at, now + 400 * 86400_000)).toMatch(/^\d{1,2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2}$/);
  });
  test('unreadable is empty', () => {
    expect(startedText(null)).toBe('');
    expect(startedText('')).toBe('');
  });
});

test('runHeadline joins when, how long and who', () => {
  const now = REAL[1].started_at! * 1000 + 5 * 86400_000;
  expect(runHeadline(REAL[1], now)).toMatch(/^\d{1,2} [A-Z][a-z]{2}, \d{2}:\d{2} · 1h 17m · started by voice$/);
});

describe('foldRuns on the five sample rows', () => {
  const entries = foldRuns(REAL);

  test('three entries: the done run, the stopped run, and one fold of the three dud starts', () => {
    expect(entries.map((e) => e.kind)).toEqual(['run', 'run', 'folded']);
    expect(entries[0]).toMatchObject({ run: { status: 'done' } });
    expect(entries[1]).toMatchObject({ run: { status: 'cancelled' } });
  });

  test('the fold holds the three failed starts, newest first, with a reason and a label', () => {
    const fold = entries[2];
    if (fold.kind !== 'folded') throw new Error('expected a fold');
    expect(fold.runs.map((r) => r.run_id)).toEqual([
      'catalogue-rebuild@1768779903816', 'catalogue-rebuild@1768779882174',
      'catalogue-rebuild@1768779846166']);
    expect(fold.reason).toBe('Which repo should this go in?');
    expect(foldedLabel(fold)).toBe('3 starts that did not get going');
    expect(fold.started_at).toBe(1768779903.81735);
  });

  test('a stretch broken by a real run folds separately', () => {
    const dud = (id: number, t: number): WorkflowRunRow => ({
      run_id: `w@${id}`, status: 'failed', started_at: t, got_going: false });
    const real: WorkflowRunRow = { run_id: 'w@3', status: 'done', started_at: 30, got_going: true };
    const out = foldRuns([dud(1, 10), real, dud(2, 40), dud(4, 20)]);
    expect(out.map((e) => e.kind === 'folded' ? `fold${e.runs.length}` : e.run.run_id))
      .toEqual(['fold1', 'w@3', 'fold2']);
    expect(foldedLabel(out[0] as never)).toBe('1 start that did not get going');
  });

  test('a live run is pinned first and never folded', () => {
    const live: WorkflowRunRow = { run_id: 'w@9', status: 'running', started_at: 1, got_going: false };
    const out = foldRuns([...REAL, live]);
    expect(out[0]).toMatchObject({ kind: 'run', run: { run_id: 'w@9' } });
  });

  test('a row with no got_going never folds', () => {
    const out = foldRuns([{ run_id: 'w@1', status: 'failed', started_at: 1 }]);
    expect(out.map((e) => e.kind)).toEqual(['run']);
  });
});
