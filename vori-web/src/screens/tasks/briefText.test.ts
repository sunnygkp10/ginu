import { describe, expect, it } from 'vitest';
import { normaliseBrief } from './briefText';

describe('normaliseBrief', () => {
  it('splits (1) (2) (3) onto numbered lines, keeping the preamble', () => {
    expect(normaliseBrief('Do this: (1) read the file (2) fix it (3) run tests.'))
      .toBe('Do this:\n\n1. read the file\n2. fix it\n3. run tests.');
  });
  it('splits the 1) 2) form', () => {
    expect(normaliseBrief('1) one 2) two')).toBe('1. one\n2. two');
  });
  it('leaves a single (1) alone', () => {
    expect(normaliseBrief('See note (1) for context.')).toBe('See note (1) for context.');
  });
  it('ignores out-of-sequence markers', () => {
    expect(normaliseBrief('see (2) and (3) here')).toBe('see (2) and (3) here');
  });
  it('does not touch text that is already markdown', () => {
    const md = '1. first\n2. second\n\n```\n(1) a (2) b\n```';
    expect(normaliseBrief(md)).toBe(md);
    expect(normaliseBrief('# Title\nfoo (1) a (2) b')).toBe('# Title\nfoo (1) a (2) b');
  });
  it('does not split function-call-like text', () => {
    expect(normaliseBrief('call f(1) then g(2) done')).toBe('call f(1) then g(2) done');
  });
  it('turns single newlines in plain prose into hard breaks', () => {
    expect(normaliseBrief('line one\nline two\n\npara')).toBe('line one  \nline two\n\npara');
  });
  it('tidies a paragraph beside a code fence and leaves the fence alone', () => {
    expect(normaliseBrief('Do: (1) a (2) b\n\n```\n(1) x (2) y\n```\n\nthen (1) only'))
      .toBe('Do:\n\n1. a\n2. b\n\n```\n(1) x (2) y\n```\n\nthen (1) only');
  });
  it('handles empty', () => {
    expect(normaliseBrief('')).toBe('');
  });
});
