import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import data from './whats-new.generated.json';
import { compareVersions, WHATS_NEW_CAP, whatsNewTour } from './whatsNew';
import { resolveStep } from './resolve';
import { configureTourIO, useTour } from './store';
import type { StepTarget } from './types';

const v = (version: string, n: number, surface = 'profile') => ({
  version, date: '2026-10-01',
  steps: Array.from({ length: n }, (_, i) => ({ text: `${version} change ${i}`, target: { surface } as StepTarget, category: 'Added' })),
});

describe('versions', () => {
  it('orders by SemVer precedence', () => {
    expect(compareVersions('0.10.0', '0.9.9')).toBeGreaterThan(0);
    expect(compareVersions('0.3.0', '0.3.0-beta.1')).toBeGreaterThan(0);
    expect(compareVersions('0.3.0', '0.3.0')).toBe(0);
  });
});

describe("what's new for the user", () => {
  const versions = [v('0.2.0', 2), v('0.4.0', 2), v('0.3.0', 3), v('0.5.0', 1)];

  it('every version after the one the user saw, up to the running build, newest first', () => {
    const t = whatsNewTour({ seen: '0.2.0', current: '0.4.0' }, versions);
    expect(t.steps.map((s) => s.id)).toEqual(['0.4.0-0', '0.4.0-1', '0.3.0-0', '0.3.0-1', '0.3.0-2']);
    expect(t.title).toBe('New in 0.4.0');
    expect(t.more).toBeUndefined();
  });

  it('the words are the bullet, verbatim', () => {
    const t = whatsNewTour({ seen: '0.3.0', current: '0.4.0' }, versions);
    expect(t.steps[0].copy).toEqual({ from: 'changelog', text: '0.4.0 change 0' });
  });

  it(`caps at ${WHATS_NEW_CAP} and points the rest at Settings → Updates`, () => {
    const many = [v('0.3.0', 6), v('0.4.0', 6)];
    const t = whatsNewTour({ current: '0.4.0' }, many);
    expect(t.steps.length).toBe(WHATS_NEW_CAP);
    expect(t.steps[0].id).toBe('0.4.0-0');
    expect(t.more?.route).toBe('/settings/updates');
  });

  it('nothing new is an empty tour, not an old one', () => {
    expect(whatsNewTour({ seen: '0.5.0', current: '0.5.0' }, versions).steps).toEqual([]);
  });
});

describe('the generated file (scripts/whats_new.py)', () => {
  const SRC = join(__dirname, '..');
  const anchors = new Set<string>();
  const walk = (dir: string) => {
    for (const f of readdirSync(dir)) {
      const p = join(dir, f);
      if (statSync(p).isDirectory()) walk(p);
      else if (/\.tsx?$/.test(f)) for (const m of readFileSync(p, 'utf8').matchAll(/data-tour="([\w-]+)"/g)) anchors.add(m[1]);
    }
  };
  walk(SRC);

  for (const ver of (data as { versions: { version: string; steps: { text: string; target: StepTarget }[] }[] }).versions) {
    for (const [i, step] of ver.steps.entries()) {
      it(`${ver.version} step ${i} targets something that exists`, () => {
        if ('anchor' in step.target) {
          expect(anchors.has(step.target.anchor), step.target.anchor).toBe(true);
        } else {
          const r = resolveStep({ id: 'x', target: step.target, copy: { from: 'changelog', text: step.text } });
          expect('why' in r ? r.why : '').toBe('');
        }
      });
    }
  }

  it('is well-formed', () => {
    expect(Array.isArray((data as { versions: unknown[] }).versions)).toBe(true);
  });
});

describe("an empty what's-new", () => {
  const command = vi.fn();
  beforeEach(() => {
    command.mockReset();
    configureTourIO({ command, report: vi.fn() });
    useTour.setState({ run: null, ended: [], slot: null });
  });

  it('ends at once and tells the server it was empty, so Ginu says so', () => {
    useTour.getState().adopt(
      { active: true, id: 'whats-new', nonce: 'w1', step: 0, seq: 1, seen: { 'whats-new': '99.0.0' } },
      { phone: false, current: '99.0.0' });
    expect(useTour.getState().run).toBeNull();
    expect(command).toHaveBeenCalledWith('end empty');
  });
});
