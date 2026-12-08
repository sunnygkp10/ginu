/**
 * The `want` sender: gated on `scoped`, newest-wins, ack and re-send, and
 * the set riding inside a reconnect's `have` (design §2.2, §4, §6).
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { WANT_ACK_MS, WantSender, type WantFrame, type WantSet } from './wantSender';

const set = (over: Partial<WantSet> = {}): WantSet =>
  ({ slices: ['agents'], tails: [], visible: true, ...over });

let sent: WantFrame[];
let open: boolean;
const make = () => new WantSender((f) => { if (!open) return false; sent.push(f); return true; });

beforeEach(() => { vi.useFakeTimers(); sent = []; open = true; });
afterEach(() => vi.useRealTimers());

describe('WantSender', () => {
  test('an old server (never scoped) is sent nothing, however the screen changes', () => {
    const w = make();
    w.set(set());
    w.set(set({ slices: ['projects'] }));
    w.setScoped(false);
    expect(sent).toEqual([]);
    expect(w.forHave()).toBeNull();
  });

  test('a scoped hello sends the set held so far; later changes send the new one with a newer seq', () => {
    const w = make();
    w.set(set());
    w.setScoped(true);
    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({ type: 'want', slices: ['agents'], visible: true });
    w.set(set({ slices: ['projects'] }));
    expect(sent).toHaveLength(2);
    expect(sent[1].seq).toBeGreaterThan(sent[0].seq);
  });

  test('declaring an identical set again sends nothing', () => {
    const w = make();
    w.setScoped(true);
    w.set(set());
    w.set(set());
    expect(sent).toHaveLength(1);
  });

  test('no ack in 3 s: sent again under a newer seq; an ack stops it', () => {
    const w = make();
    w.setScoped(true);
    w.set(set());
    vi.advanceTimersByTime(WANT_ACK_MS);
    expect(sent).toHaveLength(2);
    expect(sent[1].seq).toBeGreaterThan(sent[0].seq);
    w.ack(sent[1].seq);
    vi.advanceTimersByTime(WANT_ACK_MS * 3);
    expect(sent).toHaveLength(2);
  });

  test('an ack of an older seq does not stop the wait for the newest', () => {
    const w = make();
    w.setScoped(true);
    w.set(set());
    w.set(set({ slices: ['work'] }));
    w.ack(sent[0].seq);
    vi.advanceTimersByTime(WANT_ACK_MS);
    expect(sent).toHaveLength(3);
  });

  test('re-sends are bounded; a closed link clears the wait', () => {
    const w = make();
    w.setScoped(true);
    w.set(set());
    vi.advanceTimersByTime(WANT_ACK_MS * 20);
    expect(sent.length).toBe(5);
    w.closed();
    vi.advanceTimersByTime(WANT_ACK_MS * 20);
    expect(sent.length).toBe(5);
  });

  test('a closed link does not send; the set rides the next have', () => {
    const w = make();
    w.setScoped(true);
    w.set(set());
    open = false;
    w.set(set({ slices: ['memory_meta'] }));
    expect(sent).toHaveLength(1);
    const have = w.forHave()!;
    expect(have).toMatchObject({ slices: ['memory_meta'] });
    expect(have.seq).toBeGreaterThan(sent[0].seq);
  });
});
