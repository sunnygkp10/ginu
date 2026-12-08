/**
 * The line store's stitching rules (design §3.2): snapshot, stream, gap,
 * run change, boot change — as pure state transitions.
 */
import { beforeEach, describe, expect, test } from 'vitest';
import {
  TERM_LINE_LIMIT, termApplyReply, termBeginFetch, termEnsure, termOnFrame, termRegister,
  termRequestSync, termReset, termResetBoot, useTermStore, type TermReply,
} from './agentTerm';

const e = (label = 'a') => useTermStore.getState().entries[label];
const reply = (over: Partial<TermReply> = {}): TermReply =>
  ({ run: 'r1', seq: 5, lines: ['l1', 'l2', 'l3', 'l4', 'l5'], truncated: false, ...over });
const frame = (seq: number, run = 'r1') => ({ line: `l${seq}`, run, seq });

/** open an entry and take its snapshot */
function open(r = reply()) {
  termEnsure('a');
  termRequestSync('a');
  const ask = termBeginFetch('a')!;
  termApplyReply('a', ask, r);
}

beforeEach(() => termReset());

describe('snapshot then stream', () => {
  test('a first request is a snapshot ask, and holds frames until the reply', () => {
    termEnsure('a');
    termRequestSync('a');
    const ask = termBeginFetch('a')!;
    expect(ask.since).toBeUndefined();
    expect(e().fetching).toBe(true);
    termOnFrame('a', frame(6));                 // arrived before the reply
    termOnFrame('a', frame(4));                 // already inside the snapshot
    expect(e().lines).toEqual([]);
    termApplyReply('a', ask, reply());
    expect(e().lines).toEqual(['l1', 'l2', 'l3', 'l4', 'l5', 'l6']);
    expect(e().lastSeq).toBe(6);
    expect(e().fetching).toBe(false);
  });

  test('frames out of order around the reply are applied in seq order', () => {
    termEnsure('a');
    termRequestSync('a');
    const ask = termBeginFetch('a')!;
    termOnFrame('a', frame(7));
    termOnFrame('a', frame(6));
    termApplyReply('a', ask, reply());
    expect(e().lines.slice(-2)).toEqual(['l6', 'l7']);
    expect(e().lastSeq).toBe(7);
  });

  test('live frames after the snapshot append, duplicates are dropped', () => {
    open();
    termOnFrame('a', frame(6));
    termOnFrame('a', frame(6));
    termOnFrame('a', frame(3));
    expect(e().lines).toHaveLength(6);
    expect(e().lastSeq).toBe(6);
  });
});

describe('gap', () => {
  test('a skipped seq holds the frame, wants a fill from lastSeq, renders nothing past the hole', () => {
    open();
    termOnFrame('a', frame(8));
    expect(e().lines).toHaveLength(5);
    expect(e().want).toBe('gap');
    const ask = termBeginFetch('a')!;
    expect(ask).toMatchObject({ since: 5, run: 'r1' });
    termApplyReply('a', ask, reply({ seq: 8, lines: ['l6', 'l7', 'l8'] }));
    expect(e().lines).toEqual(['l1', 'l2', 'l3', 'l4', 'l5', 'l6', 'l7', 'l8']);
    expect(e().lastSeq).toBe(8);
    expect(e().pending).toEqual([]);
  });

  test('a frame that raced the fill and is newer than it is applied after', () => {
    open();
    termOnFrame('a', frame(7));
    const ask = termBeginFetch('a')!;
    termOnFrame('a', frame(9));                 // in flight
    termApplyReply('a', ask, reply({ seq: 8, lines: ['l6', 'l7', 'l8'] }));
    expect(e().lastSeq).toBe(9);
    expect(e().lines.slice(-2)).toEqual(['l8', 'l9']);
  });

  test('a fill that leaves a hole asks again', () => {
    open();
    termOnFrame('a', frame(9));
    const ask = termBeginFetch('a')!;
    termApplyReply('a', ask, reply({ seq: 7, lines: ['l6', 'l7'] }));
    expect(e().want).toBe('gap');
    expect(e().lastSeq).toBe(7);
  });
});

describe('run and boot', () => {
  test('a frame of another run wants a fresh snapshot, and the reply replaces the lines', () => {
    open();
    termOnFrame('a', frame(1, 'r2'));
    expect(e().want).toBe('snapshot');
    const before = e().epoch;
    const ask = termBeginFetch('a')!;
    expect(ask.since).toBeUndefined();
    termApplyReply('a', ask, reply({ run: 'r2', seq: 3, lines: ['n1', 'n2', 'n3'] }));
    expect(e().lines).toEqual(['n1', 'n2', 'n3']);
    expect(e().run).toBe('r2');
    expect(e().epoch).toBe(before + 1);
  });

  test('re-opening within the run asks only for what was missed', () => {
    open();
    useTermStore.setState((s) => ({ entries: { ...s.entries, a: { ...s.entries.a } } }));
    termRequestSync('a');
    const ask = termBeginFetch('a')!;
    expect(ask).toMatchObject({ since: 5, run: 'r1' });
    termApplyReply('a', ask, reply({ seq: 6, lines: ['l6'] }));
    expect(e().lines).toHaveLength(6);
    expect(e().epoch).toBe(1);                  // appended, not replaced
  });

  test('a reply of another run to a since ask replaces rather than appends', () => {
    open();
    termRequestSync('a');
    const ask = termBeginFetch('a')!;
    termApplyReply('a', ask, reply({ run: 'r9', seq: 2, lines: ['x1', 'x2'] }));
    expect(e().lines).toEqual(['x1', 'x2']);
  });

  test('a boot change drops the sequence and wants a snapshot; lines stay until it lands', () => {
    open();
    termResetBoot();
    expect(e().run).toBeNull();
    expect(e().lastSeq).toBe(0);
    expect(e().want).toBe('snapshot');
    expect(e().lines).toHaveLength(5);
    termOnFrame('a', frame(1));                 // a new boot's seq 1 is not a duplicate
    const ask = termBeginFetch('a')!;
    expect(ask.since).toBeUndefined();
    termApplyReply('a', ask, reply({ seq: 2, lines: ['n1', 'n2'] }));
    expect(e().lines).toEqual(['n1', 'n2']);
  });
});

describe('the rest', () => {
  test('frames without a seq (an older backend) append with no tracking', () => {
    open();
    termOnFrame('a', { line: 'plain' });
    expect(e().lines.at(-1)).toBe('plain');
    expect(e().lastSeq).toBe(5);
    expect(e().want).toBeNull();
  });

  test('frames for a label nobody opened are ignored', () => {
    termOnFrame('ghost', frame(1));
    expect(e('ghost')).toBeUndefined();
  });

  test('the cap slides the window and counts what it dropped', () => {
    open(reply({ seq: TERM_LINE_LIMIT, lines: Array.from({ length: TERM_LINE_LIMIT }, (_, i) => `l${i + 1}`) }));
    termOnFrame('a', frame(TERM_LINE_LIMIT + 1));
    expect(e().lines).toHaveLength(TERM_LINE_LIMIT);
    expect(e().dropped).toBe(1);
    expect(e().lines.at(-1)).toBe(`l${TERM_LINE_LIMIT + 1}`);
  });

  test('interest follows mounts: focus beats prefetch, and releasing removes it', () => {
    const p = termRegister('a', 'prefetch');
    expect(useTermStore.getState().interest).toEqual({ a: 'prefetch' });
    const f = termRegister('a', 'focus');
    expect(useTermStore.getState().interest).toEqual({ a: 'focus' });
    f();
    expect(useTermStore.getState().interest).toEqual({ a: 'prefetch' });
    p();
    p();                                         // a double release is harmless
    expect(useTermStore.getState().interest).toEqual({});
  });

  test('idle entries are bounded, a mounted one never dropped', () => {
    const release = termRegister('keep', 'focus');
    termEnsure('keep');
    for (let i = 0; i < 30; i++) termEnsure(`x${i}`);
    expect(Object.keys(useTermStore.getState().entries).length).toBeLessThanOrEqual(13);
    expect(e('keep')).toBeDefined();
    release();
  });
});
