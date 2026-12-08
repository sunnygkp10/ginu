/**
 * The ring buffer rtc.ts fills and connection.ts drains — pairstats added a
 * second event kind (`PeerStatsEvent`) sharing it with the original state
 * transitions (`PeerStateEvent`). What has to stay true: state transitions
 * still dedup on repeat, stats samples never dedup (each one is a fresh
 * measurement even when the numbers repeat), both kinds interleave in
 * recorded order, the cap still holds, and a drain empties the buffer for
 * the next connection.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { drainPeerStates, recordPeerStats, recordPeerState } from './postmortem';

const sample = {
  state: 'succeeded',
  requestsSent: 4,
  requestsReceived: 4,
  responsesSent: 4,
  responsesReceived: 4,
  consentRequestsSent: 1,
  bytesSent: 200,
  bytesReceived: 300,
  currentRoundTripTime: 0.02,
  localCandidateType: 'srflx',
  remoteCandidateType: 'host',
  protocol: 'udp',
  localCandidateAddress: '203.0.113.64',
  localCandidatePort: 52787,
  remoteCandidateAddress: '198.51.100.84',
  remoteCandidatePort: 64050,
};

beforeEach(() => {
  drainPeerStates(); // leftovers from a prior test must not leak in
  vi.useFakeTimers();
  vi.setSystemTime(0);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('state transitions', () => {
  test('a repeated (conn, ice) pair is not recorded twice', () => {
    recordPeerState('connected', 'connected');
    recordPeerState('connected', 'connected');
    recordPeerState('failed', 'failed');
    const events = drainPeerStates();
    expect(events).toEqual([
      { kind: 'state', ms: 0, conn: 'connected', ice: 'connected' },
      { kind: 'state', ms: 0, conn: 'failed', ice: 'failed' },
    ]);
  });
});

describe('stats samples', () => {
  test('every sample is kept, even identical ones back to back', () => {
    recordPeerStats(sample);
    recordPeerStats(sample);
    const events = drainPeerStates();
    expect(events).toHaveLength(2);
    expect(events[0]).toEqual({ kind: 'stats', ms: 0, ...sample });
  });
});

describe('the shared buffer', () => {
  test('state and stats events interleave in the order they happened', () => {
    recordPeerState('connected', 'connected');
    recordPeerStats(sample);
    recordPeerState('failed', 'failed');
    recordPeerStats({ ...sample, state: 'failed' });
    const events = drainPeerStates();
    expect(events.map((e) => e.kind)).toEqual(['state', 'stats', 'state', 'stats']);
  });

  test('a drain hands over everything and leaves the buffer empty', () => {
    recordPeerState('connected', 'connected');
    expect(drainPeerStates()).toHaveLength(1);
    expect(drainPeerStates()).toHaveLength(0); // nothing left for the next drain
  });

  test('a stuck connection cannot flood the log past the cap', () => {
    for (let i = 0; i < 200; i += 1) recordPeerStats(sample);
    const events = drainPeerStates();
    expect(events.length).toBeLessThanOrEqual(60);
    // the tail survives, not the head — the most recent evidence is the
    // useful evidence
    expect(events).toHaveLength(60);
  });
});
