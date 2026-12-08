import { describe, expect, it } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { isPaused, lane, pausedPhrase, resumablePhrase } from './shared';

const rec = (over: Partial<AgentRecord>): AgentRecord =>
  ({ label: 'auth', status: 'running', ...over }) as AgentRecord;

describe('a task paused on its engine usage limit', () => {
  const paused = rec({ status: 'parked', paused_reason: 'usage limit', resume_at: 1791743400 });

  it('stays in the running lane rather than folding into done', () => {
    expect(isPaused(paused)).toBe(true);
    expect(lane(paused)).toBe('running');
  });

  it('reads "paused: usage limit, resumes ~<time>"', () => {
    expect(pausedPhrase(paused)).toMatch(/^paused: usage limit, resumes ~\d{1,2}:\d{2}/);
  });

  it('says no time when the watcher has none yet', () => {
    expect(pausedPhrase(rec({ status: 'parked', paused_reason: 'usage limit' }))).toBe('paused: usage limit');
  });

  it('a plain parked chat (no reason) is not paused', () => {
    expect(isPaused(rec({ status: 'parked' }))).toBe(false);
    expect(lane(rec({ status: 'parked' }))).toBe('done');
  });
});

describe('a finished lane a follow-up can still reopen (lane reuse)', () => {
  it('reads "Can be reopened until <time>" while the window is open', () => {
    const r = rec({ status: 'finished', resumable_until: 2000 });
    expect(resumablePhrase(r, 1000)).toMatch(/^Can be reopened until \d{1,2}:\d{2}/);
  });

  it('says nothing once the window has closed, or when the server says it cannot', () => {
    expect(resumablePhrase(rec({ status: 'finished', resumable_until: 2000 }), 2001)).toBe('');
    expect(resumablePhrase(rec({ status: 'finished', resumable_until: 0 }), 1000)).toBe('');
    expect(resumablePhrase(rec({ status: 'finished' }), 1000)).toBe('');
  });
});
