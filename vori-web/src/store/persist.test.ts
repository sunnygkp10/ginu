/**
 * The feature-detection half of build L7 (remote-state-transport design
 * §9.1, §11 assumption A11): this file deliberately does NOT import
 * `fake-indexeddb/auto`, so `indexedDB` is exactly what happy-dom leaves it
 * as — undefined, same as a real browser or WKWebView that has none. The
 * round-trip behaviour against a real store is `connection.test.ts`'s job,
 * where the polyfill is loaded.
 */
import { describe, expect, test } from 'vitest';
import { loadPersisted, persistBoot, persistSlice } from './persist';

describe('persist.ts with no IndexedDB available', () => {
  test('loadPersisted resolves empty rather than throwing', async () => {
    expect(typeof indexedDB).toBe('undefined');
    await expect(loadPersisted('some-key')).resolves.toEqual({ slices: {}, boot: null });
  });

  test('persistSlice and persistBoot are silent no-ops', () => {
    expect(() => persistSlice('some-key', 'agents', { agents: {} }, 4)).not.toThrow();
    expect(() => persistBoot('some-key', 'boot-1')).not.toThrow();
  });
});
