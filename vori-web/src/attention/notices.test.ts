/**
 * The client half of "expired never shown, closed never again": the slice
 * carries what was live at the last fetch, and the next fetch can be half
 * an hour off, so the clock is read here.
 */
import { describe, expect, test } from 'vitest';
import type { ServiceNotice } from 'vori-types';
import { liveNotices, nextBoundary, outageBanner } from './notices';

const n = (over: Partial<ServiceNotice> = {}): ServiceNotice => ({
  id: 'a', severity: 'info', title: 'T', body: 'B',
  starts: '2026-10-06T10:00:00Z', ends: '2026-10-06T11:00:00Z', ...over,
});
const at = (iso: string) => Date.parse(iso);

describe('liveNotices', () => {
  test('shows only while starts <= now < ends', () => {
    const items = [n()];
    expect(liveNotices(items, [], at('2026-10-06T09:59:59Z'))).toEqual([]);
    expect(liveNotices(items, [], at('2026-10-06T10:00:00Z'))).toHaveLength(1);
    expect(liveNotices(items, [], at('2026-10-06T10:59:59Z'))).toHaveLength(1);
    expect(liveNotices(items, [], at('2026-10-06T11:00:00Z'))).toEqual([]);
  });

  test('a dismissed id is absent even while live; a new id is not', () => {
    const items = [n({ id: 'a' }), n({ id: 'b' })];
    expect(liveNotices(items, ['a'], at('2026-10-06T10:30:00Z')).map((x) => x.id)).toEqual(['b']);
  });

  test('an unparseable time drops the notice rather than showing it forever', () => {
    expect(liveNotices([n({ ends: 'soon' })], [], at('2026-10-06T10:30:00Z'))).toEqual([]);
  });

  test('anything that is not a list renders nothing (an old backend)', () => {
    expect(liveNotices(undefined as unknown as ServiceNotice[], [], 0)).toEqual([]);
    expect(liveNotices([n()], undefined as unknown as string[], at('2026-10-06T10:30:00Z'))).toHaveLength(1);
  });
});

describe('nextBoundary', () => {
  test('is the soonest start or end still ahead of now', () => {
    const items = [n({ id: 'a', ends: '2026-10-06T12:00:00Z' }),
                   n({ id: 'b', starts: '2026-10-06T10:40:00Z', ends: '2026-10-06T11:30:00Z' })];
    expect(nextBoundary(items, at('2026-10-06T10:30:00Z'))).toBe(at('2026-10-06T10:40:00Z'));
    expect(nextBoundary(items, at('2026-10-06T10:45:00Z'))).toBe(at('2026-10-06T11:30:00Z'));
    expect(nextBoundary(items, at('2026-10-06T13:00:00Z'))).toBeNull();
  });
});

describe('outageBanner', () => {
  test('only outage severity, and the one ending last when several are live', () => {
    const items = [
      n({ id: 'w', severity: 'warning', ends: '2026-10-06T23:00:00Z' }),
      n({ id: 'o1', severity: 'outage', ends: '2026-10-06T11:00:00Z' }),
      n({ id: 'o2', severity: 'outage', ends: '2026-10-06T12:00:00Z' }),
    ];
    expect(outageBanner(items)?.id).toBe('o2');
    expect(outageBanner([items[0]])).toBeNull();
    expect(outageBanner([])).toBeNull();
  });
});
