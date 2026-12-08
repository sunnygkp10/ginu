import { describe, expect, test } from 'vitest';
import { mandateIndicator, mandateWords, sourceWords, updateWords } from './AgentDetailScreen';

describe('agent detail wording', () => {
  test('read_only is the one mandate the harness enforces (AG-26)', () => {
    expect(mandateIndicator('read_only')).toBe('enforced');
    expect(mandateIndicator('tests')).toBe('prompt-only');
    expect(mandateIndicator('code')).toBe('prompt-only');
  });

  test('the allowed-to-change line says plainly what is enforced and what is only asked', () => {
    expect(mandateWords('read_only')).toMatch(/Enforced/);
    expect(mandateWords('tests')).toMatch(/asked, not forced/);
    expect(mandateWords('code')).toMatch(/Code and tests/);
  });

  test('source and update words are plain', () => {
    expect(sourceWords({ source: null } as never)).toBe('Written here');
    expect(sourceWords({ source: { kind: 'vori' } } as never)).toBe('Installed from vori');
    expect(updateWords('inherit')).toBe('Follows the Extensions setting');
    expect(updateWords('on')).toBe('Automatic');
  });
});
