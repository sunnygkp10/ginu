import { describe, expect, test } from 'vitest';
import { canCreateAgent } from './agentCreateGate';

describe('canCreateAgent', () => {
  test('refuses with no name', () => {
    expect(canCreateAgent('', 'use this for X', true, false)).toBe(false);
  });

  test('refuses an unaccepted use-when, even a non-empty one', () => {
    expect(canCreateAgent('reviewer', 'use this for X', false, false)).toBe(false);
  });

  test('refuses an accepted but empty use-when', () => {
    expect(canCreateAgent('reviewer', '', true, false)).toBe(false);
  });

  test('refuses an accepted, blank (whitespace-only) use-when', () => {
    expect(canCreateAgent('reviewer', '   ', true, false)).toBe(false);
  });

  test('refuses while a create is already in flight', () => {
    expect(canCreateAgent('reviewer', 'use this for X', true, true)).toBe(false);
  });

  test('allows a named agent with an accepted, non-empty use-when', () => {
    expect(canCreateAgent('reviewer', 'use this for X', true, false)).toBe(true);
  });
});
