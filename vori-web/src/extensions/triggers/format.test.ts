import { describe, expect, test } from 'vitest';
import { triggerState, backoffNote, costWarning, fmtAt, sourceSummary, toYamlish, verdictSummary, whenNext } from './format';

describe('whenNext', () => {
  test('a schedule with no reported next_due_at falls back to its interval', () => {
    expect(whenNext({ kind: 'schedule', interval_s: 300 })).toBe('every 5m');
  });

  test('a schedule with a live next_due_at reads a countdown', () => {
    const soon = Date.now() / 1000 + 240; // 4 minutes out
    expect(whenNext({ kind: 'schedule', interval_s: 300 }, {
      slug: 'x', status: 'watching', next_due_at: soon, last_fired_at: 0,
      last_outcome: '', last_error: '', consecutive_errors: 0, current_interval_s: 0,
    })).toBe('in 4m');
  });

  test('an unfiltered task_finished source reads "on any task finishing"', () => {
    expect(whenNext({ kind: 'task_finished' })).toBe('on any task finishing');
  });

  test('a filtered task_finished source names the filter', () => {
    expect(whenNext({ kind: 'task_finished', role: 'diagnose' })).toBe('on a diagnose task finishing');
  });

  test('file_change names the watched target', () => {
    expect(whenNext({ kind: 'file_change', target: '~/code/thing' })).toBe('watching `~/code/thing`');
  });

  test('startup reads plainly', () => {
    expect(whenNext({ kind: 'startup' })).toBe('on session start');
  });
});

describe('backoffNote', () => {
  test('a healthy trigger (no errors) has no note', () => {
    expect(backoffNote({ kind: 'schedule', interval_s: 300 }, {
      slug: 'x', status: 'watching', next_due_at: 0, last_fired_at: 0,
      last_outcome: '', last_error: '', consecutive_errors: 0, current_interval_s: 0,
    })).toBeUndefined();
  });

  test('a failing streak names the count and the backed-off interval', () => {
    const note = backoffNote({ kind: 'schedule', interval_s: 300 }, {
      slug: 'x', status: 'error', next_due_at: 0, last_fired_at: 0,
      last_outcome: '', last_error: '', consecutive_errors: 3, current_interval_s: 1200,
    });
    expect(note).toContain('3 checks in a row failed');
    expect(note).toContain('every 20m');
    expect(note).toContain('was every 5m');
  });
});

describe('sourceSummary', () => {
  test('schedule names the interval and catch-up', () => {
    expect(sourceSummary({ kind: 'schedule', interval_s: 3600, catch_up: true }))
      .toBe('every 1h, catching up once at startup if it was missed');
  });

  test('file_change names the target and poll interval', () => {
    expect(sourceSummary({ kind: 'file_change', target: 'repo', poll_s: 60 }))
      .toBe('watches `repo`, checked every 1m');
  });
});

describe('costWarning', () => {
  test('an agent condition under the threshold warns', () => {
    const w = costWarning({ kind: 'schedule', interval_s: 60 }, { kind: 'agent', agent: 'triage' });
    expect(w).toContain('every 1m');
  });

  test('an agent condition at or above the threshold does not warn', () => {
    expect(costWarning({ kind: 'schedule', interval_s: 900 }, { kind: 'agent', agent: 'triage' })).toBeUndefined();
  });

  test('a script condition never warns, whatever the interval', () => {
    expect(costWarning({ kind: 'schedule', interval_s: 10 }, { kind: 'script', run: 'check.sh' })).toBeUndefined();
  });

  test('no condition at all never warns', () => {
    expect(costWarning({ kind: 'schedule', interval_s: 10 }, null)).toBeUndefined();
  });
});

describe('toYamlish', () => {
  test('round-trips a flat map into readable key: value lines', () => {
    expect(toYamlish({ name: 'digest', enabled: true })).toBe('name: digest\nenabled: true');
  });

  test('nests a non-empty map under its key', () => {
    expect(toYamlish({ trigger_source: { kind: 'schedule', interval_s: 300 } }))
      .toBe('trigger_source:\n  kind: schedule\n  interval_s: 300');
  });

  test('an empty list or map stays inline, never a dangling key', () => {
    expect(toYamlish({ products: [] })).toBe('products: []');
  });
});

describe('verdictSummary', () => {
  test('on_hang allow, may_change false', () => {
    expect(verdictSummary('allow', false)).toBe(
      'allows the action on timeout · may only allow or block — never rewrites the call');
  });

  test('on_hang block, may_change true', () => {
    const s = verdictSummary('block', true);
    expect(s).toContain('blocks the action on timeout');
    expect(s).toContain('may rewrite the call before it runs');
  });
});

describe('one-shot (at)', () => {
  const idle = {
    slug: 'x', status: 'watching', next_due_at: 0, last_fired_at: 0,
    last_outcome: '', last_error: '', consecutive_errors: 0, current_interval_s: 0,
  };

  test('fmtAt says "today" for a time on the reader\'s own day', () => {
    const now = new Date(2026, 9, 13, 10, 0);
    const at = new Date(2026, 9, 13, 15, 0).toISOString();
    expect(fmtAt(at, now)).toMatch(/today$/);
    expect(fmtAt(new Date(2026, 9, 14, 9, 30).toISOString(), now)).toMatch(/14 Oct|Oct 14/);
  });

  test('fmtAt falls back to the raw string when it does not parse', () => {
    expect(fmtAt('not a time')).toBe('not a time');
  });

  test('not yet reported: names the time', () => {
    expect(whenNext({ kind: 'at', at: '2099-01-01T09:00:00+00:00' })).toMatch(/^once at /);
  });

  test('a near countdown reads "in Xm"', () => {
    const soon = Date.now() / 1000 + 240;
    expect(whenNext({ kind: 'at', at: new Date(soon * 1000).toISOString() },
      { ...idle, next_due_at: soon })).toBe('in 4m');
  });

  test('spent reads fired, or missed', () => {
    const src = { kind: 'at', at: '2026-10-13T15:00:00+01:00' };
    expect(whenNext(src, { ...idle, spent_outcome: 'filed' })).toMatch(/^fired /);
    expect(whenNext(src, { ...idle, spent_outcome: 'missed' })).toMatch(/^missed /);
  });

  test('sourceSummary names the grace, or catch-up', () => {
    expect(sourceSummary({ kind: 'at', at: '2026-10-13T15:00:00+01:00' })).toContain('up to 15m late');
    expect(sourceSummary({ kind: 'at', at: '2026-10-13T15:00:00+01:00', catch_up: true })).toContain('however late');
  });
});

describe('triggerState', () => {
  const idle = { slug: 'x', status: 'watching', next_due_at: 0, last_fired_at: 0,
    last_outcome: '', last_error: '', consecutive_errors: 0, current_interval_s: 0 };
  test('a paused trigger reads only "Paused", even when it is due', () => {
    const past = Date.now() / 1000 - 60;
    expect(triggerState({ kind: 'schedule', interval_s: 300 }, { enabled: false }, { ...idle, next_due_at: past }).text).toBe('Paused');
  });
  test('a live countdown reads "Runs in 4m"', () => {
    const soon = Date.now() / 1000 + 240;
    expect(triggerState({ kind: 'schedule', interval_s: 300 }, { enabled: true }, { ...idle, next_due_at: soon }).text).toBe('Runs in 4m');
  });
  test('startup, interval fallback and failing', () => {
    expect(triggerState({ kind: 'startup' }, { enabled: true }).text).toBe('Runs at session start');
    expect(triggerState({ kind: 'schedule', interval_s: 3600 }, { enabled: true }).text).toBe('Runs every 1h');
    expect(triggerState({ kind: 'schedule', interval_s: 3600 }, { enabled: true }, { ...idle, consecutive_errors: 2 })).toEqual({ text: 'Failing, retrying', tone: 'error' });
  });
  test('a spent one-shot says how it ended', () => {
    expect(triggerState({ kind: 'at', at: '2020-01-01T09:00:00Z' }, { enabled: true }, { ...idle, spent_outcome: 'filed' }).text).toBe('Fired once');
    expect(triggerState({ kind: 'at', at: '2020-01-01T09:00:00Z' }, { enabled: true }, { ...idle, spent_outcome: 'missed' }).text).toBe('Missed');
  });
});
