import { describe, expect, test } from 'vitest';
import { formatMinutes, parseDuration, toBackendArg } from './duration';

describe('parseDuration — accepted shapes', () => {
  test.each([
    ['45m', 45],
    ['90 min', 90],
    ['90 minutes', 90],
    ['1h30', 90],
    ['1h30m', 90],
    ['1h 30m', 90],
    ['3h', 180],
    ['2 hours', 120],
    ['30m', 30],
    ['12h', 720],
  ])('%s -> %i minutes', (text, minutes) => {
    expect(parseDuration(text)).toEqual({ minutes, error: null });
  });
});

describe('parseDuration — the harness rule (30m-12h)', () => {
  test('below the floor names the rule', () => {
    const { minutes, error } = parseDuration('20m');
    expect(minutes).toBeNull();
    expect(error).toMatch(/30 minutes to 12 hours/);
  });

  test('above the ceiling names the rule', () => {
    const { minutes, error } = parseDuration('24h');
    expect(minutes).toBeNull();
    expect(error).toMatch(/30 minutes to 12 hours/);
  });

  test('exactly on the floor and ceiling are accepted', () => {
    expect(parseDuration('30m')).toEqual({ minutes: 30, error: null });
    expect(parseDuration('12h')).toEqual({ minutes: 720, error: null });
  });
});

describe('parseDuration — rejected input', () => {
  test('empty string is not an error — nothing typed yet', () => {
    expect(parseDuration('')).toEqual({ minutes: null, error: null });
    expect(parseDuration('   ')).toEqual({ minutes: null, error: null });
  });

  test('unparseable text gets a hint, not a crash', () => {
    const { minutes, error } = parseDuration('banana');
    expect(minutes).toBeNull();
    expect(error).toBeTruthy();
  });

  test('a bare number with no unit is rejected, not guessed', () => {
    const { minutes, error } = parseDuration('45');
    expect(minutes).toBeNull();
    expect(error).toBeTruthy();
  });

  test('an unknown unit names the unit', () => {
    const { minutes, error } = parseDuration('45 seconds');
    expect(minutes).toBeNull();
    expect(error).toMatch(/unit/);
  });
});

describe('formatMinutes', () => {
  test.each([
    [45, '45m'],
    [60, '1h'],
    [90, '1h 30m'],
    [720, '12h'],
  ])('%i -> %s', (minutes, text) => {
    expect(formatMinutes(minutes)).toBe(text);
  });
});

describe('toBackendArg', () => {
  test('always normalizes to whole minutes the backend parser accepts', () => {
    expect(toBackendArg(90)).toBe('90m');
    expect(toBackendArg(30)).toBe('30m');
  });
});
