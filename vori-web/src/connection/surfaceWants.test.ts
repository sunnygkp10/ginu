import { describe, expect, test } from 'vitest';
import { WantLinger, WANT_LINGER_MS, toWant, wantedKeys } from './surfaceWants';

const want = (surface: string, tails = {}, visible = true) =>
  toWant(wantedKeys({ surface, tails, visible }), visible);

describe('wantedKeys / toWant', () => {
  test('each surface names only what it needs beyond always-on', () => {
    expect(want('home')).toEqual({ slices: [], tails: [], visible: true });
    expect(want('tasks').slices).toEqual(['agents']);
    expect(want('work').slices).toEqual(['projects']);
    expect(want('memory').slices).toEqual(['memory_meta']);
    expect(want('help').slices).toEqual([]);
  });

  test('a surface the table does not know wants nothing extra', () => {
    expect(want('nowhere').slices).toEqual([]);
  });

  test('focus tails come before prefetch ones', () => {
    const w = want('agents', { b: 'prefetch', a: 'focus', c: 'prefetch' });
    expect(w.tails).toEqual([
      { label: 'a', prio: 'focus' }, { label: 'b', prio: 'prefetch' }, { label: 'c', prio: 'prefetch' },
    ]);
  });

  test('a hidden page keeps its slices and drops every tail', () => {
    const w = want('tasks', { a: 'focus' }, false);
    expect(w).toEqual({ slices: ['agents'], tails: [], visible: false });
  });

  test('`without` drops a slice a surface would otherwise want', () => {
    const k = wantedKeys({ surface: 'tasks', tails: {}, visible: true, without: ['agents'] });
    expect(toWant(k, true).slices).toEqual([]);
  });
});

describe('WantLinger', () => {
  test('a slice that left the set stays wanted for 10 s, then goes', () => {
    let now = 1000;
    const l = new WantLinger(() => now);
    l.apply(wantedKeys({ surface: 'tasks', tails: {}, visible: true }));
    let r = l.apply(wantedKeys({ surface: 'home', tails: {}, visible: true }));
    expect(toWant(r.keep, true).slices).toEqual(['agents']);
    expect(r.nextExpiry).toBe(1000 + WANT_LINGER_MS);
    now += WANT_LINGER_MS - 1;
    r = l.apply(wantedKeys({ surface: 'home', tails: {}, visible: true }));
    expect(toWant(r.keep, true).slices).toEqual(['agents']);
    now += 2;
    r = l.apply(wantedKeys({ surface: 'home', tails: {}, visible: true }));
    expect(toWant(r.keep, true).slices).toEqual([]);
    expect(r.nextExpiry).toBeNull();
  });

  test('going back inside the linger cancels it, so leaving again restarts the clock', () => {
    let now = 0;
    const l = new WantLinger(() => now);
    const tasks = wantedKeys({ surface: 'tasks', tails: {}, visible: true });
    const home = wantedKeys({ surface: 'home', tails: {}, visible: true });
    l.apply(tasks); l.apply(home);
    now = 5000;
    l.apply(tasks);
    now = 6000;
    const r = l.apply(home);
    expect(r.nextExpiry).toBe(6000 + WANT_LINGER_MS);
  });

  test('a tail that fell off lingers as prefetch, not focus', () => {
    let now = 0;
    const l = new WantLinger(() => now);
    l.apply(wantedKeys({ surface: 'agents', tails: { a: 'focus' }, visible: true }));
    const r = l.apply(wantedKeys({ surface: 'agents', tails: { b: 'focus' }, visible: true }));
    expect(toWant(r.keep, true).tails).toEqual([
      { label: 'b', prio: 'focus' }, { label: 'a', prio: 'prefetch' },
    ]);
  });
});
