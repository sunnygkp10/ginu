/**
 * state-sync T2, client half — the same fixture directory
 * `scripts/test_state_diff.py` loads. Two implementations of one algorithm
 * are only worth having if something proves they agree; this and its
 * Python twin are that proof, and neither of them is allowed to be the
 * one that is right.
 */

import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { applyDiff, deepEqual, diffSections, type DiffSections } from './diff';

const FIXTURES = join(
  dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'vori-types', 'fixtures', 'diff');

interface Fixture {
  name: string;
  note: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  expected: DiffSections | null;
}

const fixtures: Fixture[] = readdirSync(FIXTURES)
  .filter((f) => f.endsWith('.json'))
  .sort()
  .map((f) => JSON.parse(readFileSync(join(FIXTURES, f), 'utf8')) as Fixture);

describe('the two-level keyed diff', () => {
  it('loads the shared fixture set', () => {
    expect(fixtures.length).toBeGreaterThanOrEqual(10);
  });

  for (const fx of fixtures) {
    it(`${fx.name}: diff is exactly the expected patch — ${fx.note}`, () => {
      expect(diffSections(fx.before, fx.after)).toEqual(fx.expected);
    });

    if (fx.expected !== null) {
      it(`${fx.name}: apply(before, diff) === after`, () => {
        expect(applyDiff(fx.before, fx.expected as DiffSections)).toEqual(fx.after);
      });
    }
  }

  it('every keyed section is idempotent, and a list op is not', () => {
    const notIdempotent: string[] = [];
    for (const fx of fixtures) {
      if (fx.expected === null) continue;
      const once = applyDiff(fx.before, fx.expected);
      const twice = applyDiff(once, fx.expected);
      if (!deepEqual(once, twice)) notIdempotent.push(fx.name);
    }
    // Exactly the fixtures with a `list` section, and no others — the
    // limit design §3.4 does not state and the client's gap rule enforces.
    const withList = fixtures
      .filter((fx) => fx.expected !== null && fx.expected.list !== undefined)
      .map((fx) => fx.name);
    expect(notIdempotent.sort()).toEqual(withList.sort());
  });
});

describe('applyDiff and reference identity', () => {
  it('leaves untouched entities reference-equal', () => {
    const a = { n: 1 };
    const b = { n: 2 };
    const data = { agents: { a, b }, scratchpad: {} };
    const next = applyDiff(data, { set: { agents: { b: { n: 3 } } } });
    expect(next.agents.a).toBe(a);       // not re-rendered
    expect(next.agents.b).not.toBe(b);   // the one row that changed
    expect(next.scratchpad).toBe(data.scratchpad);
    expect(next).not.toBe(data);
    // and the source is never mutated — the store's old value must stay
    // valid for anything mid-render that already read it
    expect(data.agents.b).toBe(b);
  });

  it('drop_head applies before append', () => {
    const next = applyDiff({ lines: ['a', 'b', 'c'] },
                           { list: { lines: { drop_head: 2, append: ['d'] } } });
    expect(next.lines).toEqual(['c', 'd']);
  });

  it('a missing section is a no-op, not a crash', () => {
    expect(applyDiff({ a: 1 }, {})).toEqual({ a: 1 });
    expect(applyDiff({ a: 1 }, { del: { nope: ['x'] } })).toEqual({ a: 1 });
    expect(applyDiff({ a: 1 }, { list: { fresh: { append: ['x'] } } }))
      .toEqual({ a: 1, fresh: ['x'] });
  });
});

describe('deepEqual', () => {
  it('ignores key order and compares nested values', () => {
    expect(deepEqual({ a: 1, b: [1, { c: 2 }] }, { b: [1, { c: 2 }], a: 1 })).toBe(true);
    expect(deepEqual({ a: 1 }, { a: 1, b: undefined })).toBe(false);
    expect(deepEqual([1, 2], [2, 1])).toBe(false);
    expect(deepEqual(null, undefined)).toBe(false);
  });
});
