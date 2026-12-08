/**
 * The remote pairing card's appear/clear contract (pairpad brief): the
 * scratchpad occupant is a pure mirror of `useLive`'s `pairing` STREAM
 * value, factored out as `pairingOccupant` so it's testable without a
 * React render (this repo's usual seam — see reconnect.test.ts). The
 * card going null on connect or on the unclaimed timeout is a backend
 * guarantee (RemoteLifecycle.pairing_visible, scripts/test_remote_lifecycle.py
 * and scripts/test_remote_pairing_display.py) — this only proves the
 * frontend half of that contract: null in, no occupant out, and vice versa.
 */
import { describe, expect, test } from 'vitest';
import { pairingOccupant } from './occupant';

describe('the pairing card', () => {
  test('appears once the stream carries a live pairing', () => {
    expect(pairingOccupant({ url: 'https://mac.local/r/tok123', passcode: '041732' }))
      .toEqual({ kind: 'pairing', url: 'https://mac.local/r/tok123', passcode: '041732' });
  });

  test('is absent while nothing is live', () => {
    expect(pairingOccupant(null)).toBeNull();
  });

  test('clears the instant the stream reports null — connect or timeout look identical here', () => {
    const live = pairingOccupant({ url: 'https://mac.local/r/tok123', passcode: '041732' });
    expect(live).not.toBeNull();
    expect(pairingOccupant(null)).toBeNull();
  });

  test('tolerates a payload missing either field rather than crashing the pad', () => {
    expect(pairingOccupant({})).toEqual({ kind: 'pairing', url: '', passcode: '' });
  });
});
