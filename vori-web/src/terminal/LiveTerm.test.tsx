/**
 * A pane that lives through a reconnect (task D2).
 *
 * What is pinned here is what a person sees, not how it is done: after
 * the connection drops and comes back, the pane they were looking at
 * still shows the screen it had, and it is attached again so it takes
 * keystrokes. The first half is the terminal instance surviving the
 * rebind; the second is exactly one `shell.attach` going out over the
 * new transport, per pane, per connection.
 *
 * Real xterm and a real `Connection`; the only thing faked is the
 * transport, at the same seam `connection.test.ts` fakes it. Terminals
 * are counted through a prototype patch so that "the same terminal" is
 * asserted rather than assumed.
 */

import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { act, cleanup, render } from '@testing-library/react';
import type { Terminal } from '@xterm/xterm';
import { LiveTerm } from './LiveTerm';
import { initConnection, type Transport } from '../connection/connection';
import { encodeShellFrame, ShellFrameKind } from '../connection/shellStream';
import { useLive } from '../store/live';

/**
 * The real xterm module, patched on the prototype rather than replaced
 * by a `vi.mock`: the component imports it dynamically, and two panes
 * mounting together race an async mock factory — one of them gets the
 * real module and the substitution silently misses it. A prototype spy
 * cannot be raced, because there is only ever one module.
 */
const xtermMod = await import('@xterm/xterm');
const opened: Terminal[] = [];
let disposals = 0;
const realOpen = xtermMod.Terminal.prototype.open;
const realDispose = xtermMod.Terminal.prototype.dispose;
xtermMod.Terminal.prototype.open = function open(this: Terminal, el: HTMLElement) {
  opened.push(this);
  return realOpen.call(this, el);
};
xtermMod.Terminal.prototype.dispose = function dispose(this: Terminal) {
  disposals += 1;
  return realDispose.call(this);
};

class FakeTransport implements Transport {
  readyState: number = WebSocket.OPEN;
  sent: string[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
    this.sent.push(typeof data === 'string' ? data : '<binary>');
  }
  close(): void {
    this.readyState = WebSocket.CLOSED;
    this.onclose?.(new CloseEvent('close'));
  }
  receive(msg: unknown): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(msg) }));
  }
  /** pty bytes down the same transport, the way the server sends them */
  feed(id: string, text: string): void {
    const frame = encodeShellFrame(ShellFrameKind.Output, id, new TextEncoder().encode(text));
    this.onmessage?.(new MessageEvent('message', { data: frame }));
  }
  attaches(): Array<{ name: string; params: Record<string, unknown> }> {
    return this.sent
      .map((s) => JSON.parse(s) as { type?: string; name?: string; params?: unknown })
      .filter((f) => f.type === 'act' && f.name === 'shell.attach')
      .map((f) => ({ name: f.name as string, params: f.params as Record<string, unknown> }));
  }
}

const HELLO = {
  type: 'hello',
  root: { session: 1 },
  state: { session: { activity: 'listening' } },
  server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
};

/** a live connection over a fake transport, already past the handshake */
function connect() {
  const c = initConnection('ws://never-opened.invalid/ws', { start: false });
  const t = new FakeTransport();
  act(() => {
    c.bindTransport(t);
    t.receive(HELLO);
  });
  return { c, t };
}

/** the transport dies and the peer ladder hands over a fresh one */
function rebind(c: ReturnType<typeof connect>['c'], old: FakeTransport) {
  const next = new FakeTransport();
  act(() => {
    old.close();
    c.bindTransport(next, { fresh: true });
  });
  return next;
}

function screenOf(t: Terminal): string {
  const buf = t.buffer.active;
  return Array.from({ length: buf.length }, (_, i) => buf.getLine(i)?.translateToString(true) ?? '')
    .join('\n');
}

afterEach(async () => { cleanup(); await new Promise<void>((resolve) => window.setTimeout(resolve, 0)); });

beforeEach(() => {
  opened.length = 0;
  disposals = 0;
  useLive.getState().setConn('connecting');
});

describe('a reconnect under a mounted pane', () => {
  test('re-attaches once, on the terminal that already has the screen', async () => {
    const { c, t } = connect();
    render(<LiveTerm id="s-1" />);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(1));

    t.feed('s-1', 'work in progress');
    const term = opened[0];
    await vi.waitFor(() => expect(screenOf(term)).toContain('work in progress'));

    const t2 = rebind(c, t);
    await vi.waitFor(() => expect(t2.attaches()).toHaveLength(1));

    // the picture held — same terminal, never disposed, still showing
    // what it was showing before the drop
    expect(opened).toHaveLength(1);
    expect(disposals).toBe(0);
    expect(screenOf(term)).toContain('work in progress');
    // and the re-attach carries the size the pane is at now
    expect(t2.attaches()[0].params).toMatchObject({ id: 's-1', cols: term.cols, rows: term.rows });

    // the pane is a live one again: bytes over the new transport paint
    t2.feed('s-1', 'and back');
    await vi.waitFor(() => expect(screenOf(term)).toContain('and back'));
  });

  test('one attach per pane, and nothing for a pane that is not mounted', async () => {
    const { c, t } = connect();
    render(<><LiveTerm id="s-1" /><LiveTerm id="s-2" /></>);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(2));

    const t2 = rebind(c, t);
    await vi.waitFor(() => expect(t2.attaches()).toHaveLength(2));
    expect(t2.attaches().map((a) => a.params.id).sort()).toEqual(['s-1', 's-2']);
    expect(opened).toHaveLength(2);
    expect(disposals).toBe(0);
  });

  test('an ordinary re-render is not a reconnect', async () => {
    const { t } = connect();
    const { rerender } = render(<LiveTerm id="s-1" />);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(1));

    // a new callback identity every render is the normal case for this
    // component's props — it must not read as a new connection
    rerender(<LiveTerm id="s-1" onClipped={() => {}} />);
    rerender(<LiveTerm id="s-1" onClipped={() => {}} onAltChange={() => {}} />);
    await Promise.resolve();
    expect(t.attaches()).toHaveLength(1);
    expect(disposals).toBe(0);
  });

  test('a resync is not a reconnect either — the attachment is still good', async () => {
    const { c, t } = connect();
    render(<LiveTerm id="s-1" />);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(1));

    act(() => c.resync());
    await Promise.resolve();
    // the fresh snapshot is on its way, but the shell never went
    // anywhere: asking again would be a repaint nobody asked for
    expect(t.attaches()).toHaveLength(1);
    expect(disposals).toBe(0);
  });
});


describe('an exited terminal keeps its output without accepting input', () => {
  test('turning a mounted terminal read-only preserves output and refuses pasted input', async () => {
    const { t } = connect();
    const { rerender } = render(<LiveTerm id="s-1" />);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(1));
    t.feed('s-1', 'Process finished');
    await vi.waitFor(() => expect(screenOf(opened[0])).toContain('Process finished'));
    rerender(<LiveTerm id="s-1" readOnly />);
    opened[0].paste('do not send this');
    expect(t.sent.filter((frame) => frame === '<binary>')).toHaveLength(0);
    expect(screenOf(opened[0])).toContain('Process finished');
    expect(disposals).toBe(0);
  });
  test('a reconnect does not reattach an exited read-only terminal', async () => {
    const { c, t } = connect();
    const { rerender } = render(<LiveTerm id="s-1" />);
    await vi.waitFor(() => expect(t.attaches()).toHaveLength(1));
    rerender(<LiveTerm id="s-1" readOnly />);
    const next = rebind(c, t);
    await Promise.resolve();
    expect(next.attaches()).toHaveLength(0);
    expect(disposals).toBe(0);
  });
});
