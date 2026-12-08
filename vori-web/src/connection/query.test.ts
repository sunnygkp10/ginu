/**
 * The patch → staleness map, and the one entry that is load-bearing.
 *
 * A slice patch is the only non-click refresh path in the app: nothing polls,
 * `staleTime` is 30 s, and a refetch happens because a patch invalidated the
 * key. That matters most for the account row, whose value changes while the
 * person is looking at a *browser tab*: the ack that `AccountRow` invalidates
 * on was spent when the flow started, and the session can arrive any time in
 * the next ten minutes. Without `account: ['account.']` the row would read
 * `signed out` under an open tab until something else happened to invalidate
 * it — a stale row, not a broken one, which is the kind of bug that survives
 * a green suite.
 */
import { beforeEach, describe, expect, test } from 'vitest';
import { ACCOUNT_STATUS } from '../account/account';
import { invalidateForPatch, queryClient } from './query';

/** Seed a query under the key the app actually uses, and return a reader for
 *  whether it has gone stale. */
function seed(name: string): () => boolean {
  queryClient.setQueryData([name, {}], { seeded: true });
  return () => queryClient.getQueryState([name, {}])?.isInvalidated ?? false;
}

beforeEach(() => {
  queryClient.clear();
});

describe('invalidateForPatch', () => {
  test('an account patch makes the profile row stale', () => {
    const row = seed(ACCOUNT_STATUS);
    const unrelated = seed('vault.read');
    expect(row()).toBe(false);

    invalidateForPatch('account');

    expect(row()).toBe(true);
    expect(unrelated()).toBe(false);
  });

  test('the row is the account status query, under its dotted name', () => {
    // Guards the seed above against a rename on either side: if the row ever
    // asks under a different key, this test is asking a question nobody is
    // making and the first test would pass for the wrong reason.
    expect(ACCOUNT_STATUS).toBe('account.status');
  });

  test('a patch for a slice with no entry changes nothing', () => {
    const row = seed(ACCOUNT_STATUS);
    invalidateForPatch('session');
    invalidateForPatch('not_a_slice');
    expect(row()).toBe(false);
  });
});

describe('the paged board', () => {
  test('the always-on projections and task acts make tasks.page stale; unrelated queries are left alone', () => {
    const page = seed('tasks.page');
    const other = seed('vault.read');
    invalidateForPatch('agents_live');
    expect(page()).toBe(true);
    expect(other()).toBe(false);
    queryClient.clear();
    const again = seed('tasks.page');
    invalidateForPatch('agents_news');
    expect(again()).toBe(true);
  });
});
