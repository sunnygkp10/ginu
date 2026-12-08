import { describe, expect, test } from 'vitest';
import FIXTURE from './createPayloads.json';
import {
  buildTriggerFields, formProblems, isoWithOffset, toSeconds, type TriggerForm,
} from './createPayload';

describe('the builder produces exactly the fixture the server validates', () => {
  test.each(FIXTURE.valid.map((c) => [c.label, c] as const))('%s', (_label, c) => {
    expect(buildTriggerFields(c.form as TriggerForm)).toEqual(c.fields);
  });

  test('every valid form passes the form\'s own checks', () => {
    for (const c of FIXTURE.valid) expect(formProblems(c.form as TriggerForm)).toEqual([]);
  });

  test('created off unless "Turn on now" is ticked', () => {
    const flags = FIXTURE.valid.map((c) => [Boolean((c.form as { turnOnNow?: boolean }).turnOnNow),
                                           c.fields.enabled]);
    for (const [ticked, enabled] of flags) expect(enabled).toBe(ticked);
    expect(flags.some(([t]) => !t)).toBe(true);
  });

  test('the old blank stub is in the fixture as the known-bad case', () => {
    expect(FIXTURE.invalid[0].fields).toEqual({
      name: 'new trigger', trigger_source: { kind: 'schedule' }, condition: null, action: { kind: 'task' },
    });
  });
});

describe('form checks', () => {
  const base: TriggerForm = {
    name: 'x', when: { kind: 'every', amount: 5, unit: 'minutes' },
    do: { kind: 'workflow', workflow: 'w' },
  };
  test('an interval outside 1 s to 7 days is caught before sending', () => {
    expect(formProblems({ ...base, when: { kind: 'every', amount: 8, unit: 'days' } }))
      .toEqual(['interval: must be between 1 second and 7 days']);
    expect(formProblems({ ...base, when: { kind: 'every', amount: 0, unit: 'minutes' } }))
      .toEqual(['interval: must be between 1 second and 7 days']);
  });
  test('missing parts are named', () => {
    expect(formProblems({ ...base, name: ' ' })).toEqual(['name: required']);
    expect(formProblems({ ...base, do: { kind: 'task', agent: '', brief: '', project: '' } }))
      .toEqual(['agent: pick one', 'brief: what the filed task is asked to do',
                'project: which repo the task runs in']);
    expect(formProblems({ ...base, when: { kind: 'file_change', target: '' } }))
      .toEqual(['target: a repo path or a glob']);
  });
  test('text is trimmed on the way out', () => {
    const f = buildTriggerFields({ ...base, name: '  Hi  ', do: { kind: 'workflow', workflow: ' w ' } });
    expect(f.name).toBe('Hi');
    expect(f.action).toEqual({ kind: 'workflow', workflow: 'w' });
  });
});

describe('time helpers', () => {
  test('units to seconds', () => {
    expect([toSeconds(30, 'minutes'), toSeconds(2, 'hours'), toSeconds(1, 'days')])
      .toEqual([1800, 7200, 86400]);
  });
  test('a local date-time plus an offset is ISO with the offset, never bare', () => {
    expect(isoWithOffset('2026-11-16T09:00', 60)).toBe('2026-11-16T09:00:00+01:00');
    expect(isoWithOffset('2026-11-16T09:00:30', -330)).toBe('2026-11-16T09:00:30-05:30');
    expect(isoWithOffset('2026-11-16T09:00', 0)).toBe('2026-11-16T09:00:00+00:00');
    expect(isoWithOffset('tomorrow', 0)).toBe('');
  });
});
