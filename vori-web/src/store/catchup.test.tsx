/**
 * Re-entering a slice on a scoped link (design §3.1, T14): a held slice is
 * "updating" (a thin bar) until it arrives, a never-held slice has no bar
 * (its skeleton keys on version), and the bar never sticks when the Mac had
 * nothing to send.
 */
import 'fake-indexeddb/auto';
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { Connection, type Transport } from '../connection/connection';
import { CatchingUp } from '../components/Loaders';
import {
  CATCHUP_GRACE_MS, catchupNoteAck, catchupNoteReady, catchupNoteSent, catchupReset, useCatchup,
} from './catchup';
import { resetVersions, useAgents } from './slices';

const catching = () => Object.keys(useCatchup.getState().catching);

beforeEach(() => {
  vi.useFakeTimers();
  catchupReset();
  resetVersions();
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 3);   // held at v3
});
afterEach(() => vi.useRealTimers());

describe('catchup store', () => {
  test('a slice entering a sent want is catching; one already in it is not', () => {
    catchupNoteSent(['agents']);
    expect(catching()).toEqual(['agents']);
    catchupNoteReady('agents');
    catchupNoteSent(['agents', 'projects']);          // agents was already wanted
    expect(catching()).toEqual(['projects']);
  });

  test('arrival clears it', () => {
    catchupNoteSent(['agents']);
    catchupNoteReady('agents');
    expect(catching()).toEqual([]);
  });

  test('a slice that left and came back is catching again', () => {
    catchupNoteSent(['agents']);
    catchupNoteReady('agents');
    catchupNoteSent([]);
    catchupNoteSent(['agents']);
    expect(catching()).toEqual(['agents']);
  });

  test('an ack with nothing arriving clears it after the grace — it never sticks', () => {
    catchupNoteSent(['agents']);
    catchupNoteAck(['agents'], () => false);
    vi.advanceTimersByTime(CATCHUP_GRACE_MS - 1);
    expect(catching()).toEqual(['agents']);
    vi.advanceTimersByTime(2);
    expect(catching()).toEqual([]);
  });

  test('…but not while parts are still arriving', () => {
    catchupNoteSent(['agents']);
    let assembling = true;
    catchupNoteAck(['agents'], () => assembling);
    vi.advanceTimersByTime(CATCHUP_GRACE_MS * 3);
    expect(catching()).toEqual(['agents']);
    assembling = false;
    vi.advanceTimersByTime(CATCHUP_GRACE_MS);
    expect(catching()).toEqual([]);
  });

  test('a dropped link starts clean', () => {
    catchupNoteSent(['agents']);
    catchupReset();
    expect(catching()).toEqual([]);
    catchupNoteSent(['agents']);                      // the next have re-sends it
    expect(catching()).toEqual(['agents']);
  });
});

describe('CatchingUp bar', () => {
  test('shows over a held slice while catching up, and never for a never-held one', () => {
    render(<CatchingUp slices={['agents']} />);
    expect(screen.queryByTestId('updating-bar')).toBeNull();
    act(() => catchupNoteSent(['agents']));
    expect(screen.getByTestId('updating-bar')).toBeTruthy();
    act(() => catchupNoteReady('agents'));
    expect(screen.queryByTestId('updating-bar')).toBeNull();

    resetVersions();                                  // never held: the skeleton's job
    act(() => { catchupReset(); catchupNoteSent(['agents']); });
    expect(screen.queryByTestId('updating-bar')).toBeNull();
  });
});

describe('through the connection', () => {
  class T implements Transport {
    readyState: number = WebSocket.OPEN;
    sent: string[] = [];
    onopen = null; onclose: ((e: CloseEvent) => void) | null = null; onerror = null;
    onmessage: ((ev: MessageEvent) => void) | null = null;
    send(d: string | ArrayBufferLike | Blob | ArrayBufferView) { this.sent.push(String(d)); }
    close() { this.readyState = WebSocket.CLOSED; this.onclose?.(new CloseEvent('close')); }
    receive(m: unknown) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(m) })); }
  }
  const HELLO = { type: 'hello', root: { agents: 3 }, state: {}, features: ['scoped'], queries: [] };

  test('a want sends it catching; the slice patch arriving clears it', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new T();
    c.bindTransport(t);
    c.setWant({ slices: ['agents'], tails: [], visible: true });
    t.receive(HELLO);
    expect(catching()).toEqual(['agents']);
    t.receive({ type: 'patch', slice: 'agents', version: 4, data: { agents: {}, scratchpad: {} } });
    expect(catching()).toEqual([]);
  });

  test('an ack with no patch behind it clears it after the grace', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new T();
    c.bindTransport(t);
    c.setWant({ slices: ['agents'], tails: [], visible: true });
    t.receive(HELLO);
    const want = t.sent.map((s) => JSON.parse(s)).find((f) => f.type === 'want');
    t.receive({ type: 'want_ack', seq: want.seq });
    vi.advanceTimersByTime(CATCHUP_GRACE_MS + 10);
    expect(catching()).toEqual([]);
  });

  test('an unscoped server never marks anything', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new T();
    c.bindTransport(t);
    c.setWant({ slices: ['agents'], tails: [], visible: true });
    t.receive({ ...HELLO, features: [] });
    expect(catching()).toEqual([]);
  });
});
