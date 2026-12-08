import { describe, expect, it } from 'vitest';
import { gitCommit } from './gitCommit';

describe('gitCommit', () => {
  it('resolves a non-empty short SHA inside this checkout', () => {
    // Regression guard for the build stamp (remote-web-ui R5): if this ever
    // comes back empty here, __VORI_WEB_BUILD__ will be empty in the
    // production bundle too, and About silently falls back to "dev".
    expect(gitCommit()).toMatch(/^[0-9a-f]{7,}$/);
  });
});
