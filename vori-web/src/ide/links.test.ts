import { describe, expect, test } from 'vitest';
import { candidatePaths, pathCandidate } from './links';

describe('path candidates', () => {
  test.each([
    ['src/parse.ts', 'src/parse.ts', null],
    ['./a/b.py:42', './a/b.py', 42],
    ['README.md', 'README.md', null],
  ])('%s is a candidate', (code, path, line) => {
    expect(pathCandidate(code)).toEqual({ path, line });
  });
  test.each(['useState', 'git status', 'a b/c.ts', '..', '1.5', 'x = 1'])('%s is not', (code) => {
    expect(pathCandidate(code)).toBeNull();
  });
  test('only inline code is asked about, once each', () => {
    expect(candidatePaths(['see src/a.ts and `src/a.ts` and `b.ts:3`', '`src/a.ts` `foo`']))
      .toEqual(['src/a.ts', 'b.ts']);
  });
});
