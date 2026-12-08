import { describe, expect, it } from 'vitest';
import { plainTitle } from './plainTitle';

describe('plainTitle', () => {
  it('strips **bold**', () => expect(plainTitle('Fix **the** bug')).toBe('Fix the bug'));
  it('strips __bold__', () => expect(plainTitle('Fix __the__ bug')).toBe('Fix the bug'));
  it('strips backticks', () => expect(plainTitle('Run `pnpm lint` now')).toBe('Run pnpm lint now'));
  it('strips a leading ## ', () => expect(plainTitle('## Heading here')).toBe('Heading here'));
  it('reduces [text](url) to text', () =>
    expect(plainTitle('See [the doc](https://x.dev/a_b) first')).toBe('See the doc first'));
  it('cleans the real case', () =>
    expect(plainTitle('**T0.3 — Write `scripts/corpus_pass.py`.** Runs every'))
      .toBe('T0.3 — Write scripts/corpus_pass.py. Runs every'));
  it('trims the full stop left by a bold lead-in at the end', () =>
    expect(plainTitle('**Ship it.**')).toBe('Ship it'));
  it('leaves a plain trailing full stop alone', () => expect(plainTitle('Ship it.')).toBe('Ship it.'));
  it('leaves plain text unchanged', () => expect(plainTitle('Failed tasks must always notify')).toBe('Failed tasks must always notify'));
  it('returns an empty string as is', () => expect(plainTitle('')).toBe(''));
  it('falls back to the input when only markup is left', () => {
    expect(plainTitle('****')).toBe('****');
    expect(plainTitle('## ')).toBe('## ');
    expect(plainTitle('``')).toBe('``');
  });
});
