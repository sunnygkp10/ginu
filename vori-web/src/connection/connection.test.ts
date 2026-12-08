/**
 * `Connection` over a transport it did not open (remote-web-ui task 8):
 * the seam the paired phone's data channel will plug into. A hand-rolled
 * transport in WebSocket's shape stands in for the channel; nothing here
 * opens a socket.
 */
// happy-dom (this project's test environment) has no IndexedDB of its own
// (design §11 assumption A11 is about the real iOS WKWebView, not this) —
// build L7's persistence needs a real-enough one to round-trip against.
// A side-effecting import, so it has to land before anything else opens a
// database; every other test in this file constructs `Connection` with no
// `persistKey`, so it never touches this and is unaffected either way.
import 'fake-indexeddb/auto';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { Connection, staleSeconds, type Transport } from './connection';
import { useLive } from '../store/live';
import { resetVersions, sliceVersion, useAgents, useMachineChannel, useProjects } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { useFocused } from '../store/focused';

class FakeTransport implements Transport {
  readyState: number = WebSocket.OPEN;
  sent: string[] = [];
  closed = false;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
    this.sent.push(typeof data === 'string' ? data : '<binary>');
  }
  close(): void {
    this.closed = true;
    this.readyState = WebSocket.CLOSED;
    this.onclose?.(new CloseEvent('close'));
  }
  receive(msg: unknown): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(msg) }));
  }
  frames(): Array<Record<string, unknown>> {
    return this.sent.map((s) => JSON.parse(s) as Record<string, unknown>);
  }
}

const HELLO = {
  type: 'hello',
  root: { session: 3 },
  state: { session: { activity: 'listening' } },
  acts: ['say', 'mic_mute'],
  queries: ['work.list'],
  streams: ['level'],
  server: { version: '0.1', commit: 'abc', machine: 'test' },
};

beforeEach(() => {
  useLive.getState().setConn('connecting');
});

describe('task acts and the paged board', () => {
  test('an ok task_* ack makes tasks.page stale; another act does not', async () => {
    const { queryClient } = await import('./query');
    queryClient.clear();
    const mark = (name: string) => { queryClient.setQueryData([name, {}], 1); return () => queryClient.getQueryState([name, {}])?.isInvalidated ?? false; };
    const page = mark('tasks.page');
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    t.receive({ type: 'ack', act: 'mic_mute', ok: true, why: '', rid: 'x' });
    await new Promise((r) => setTimeout(r, 20));
    expect(page()).toBe(false);
    t.receive({ type: 'ack', act: 'task_queue', ok: true, why: '', rid: 'y' });
    await vi.waitFor(() => expect(page()).toBe(true));
  });
});

describe('want (scoped push)', () => {
  const bound = () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    return { c, t };
  };
  const wants = (t: FakeTransport) => t.frames().filter((f) => f.type === 'want');
  const SET = { slices: ['agents'], tails: [{ label: 'a', prio: 'focus' as const }], visible: true };

  test('an old hello (no features): the client never sends a want', () => {
    const { c, t } = bound();
    c.setWant(SET);
    t.receive(HELLO);
    c.setWant({ ...SET, slices: ['projects'] });
    expect(wants(t)).toEqual([]);
  });

  test('a scoped hello sends the held set at once, and an ack settles it', () => {
    vi.useFakeTimers();
    const { c, t } = bound();
    c.setWant(SET);
    t.receive({ ...HELLO, features: ['scoped'] });
    expect(wants(t)).toHaveLength(1);
    expect(wants(t)[0]).toMatchObject({ slices: ['agents'], tails: SET.tails, visible: true });
    t.receive({ type: 'want_ack', seq: wants(t)[0].seq });
    vi.advanceTimersByTime(10_000);
    expect(wants(t)).toHaveLength(1);
    vi.useRealTimers();
  });

  test('a reconnect carries the set inside its have', () => {
    const { c, t } = bound();
    t.receive({ ...HELLO, features: ['scoped'] });
    c.setWant(SET);
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    expect(t2.frames()[0]).toMatchObject({ type: 'have', proto: 4, want: { type: 'want', ...SET } });
  });

  test('a server that stopped advertising scoped is not sent one on the next have', () => {
    const { c, t } = bound();
    t.receive({ ...HELLO, features: ['scoped'] });
    c.setWant(SET);
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    t2.receive(HELLO);
    const t3 = new FakeTransport();
    c.bindTransport(t3);
    expect(t3.frames()[0]).not.toHaveProperty('want');
  });
});

describe('bindTransport', () => {
  test('an already-open transport gets `have` at once and goes live on the hello', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    expect(t.frames()[0]?.type).toBe('have');
    expect(useLive.getState().conn).toBe('syncing');
    t.receive(HELLO);
    expect(useLive.getState().conn).toBe('live');
    expect(useWiredStore.getState().acts?.has('mic_mute')).toBe(true);
    expect(useWiredStore.getState().queries?.has('work.list')).toBe(true);
  });

  test('a transport that opens later gets `have` on its open event', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    t.readyState = WebSocket.CONNECTING;
    c.bindTransport(t);
    expect(t.sent).toEqual([]);
    expect(useLive.getState().conn).toBe('connecting');
    t.readyState = WebSocket.OPEN;
    t.onopen?.(new Event('open'));
    expect(t.frames()[0]?.type).toBe('have');
  });

  test('acts and queries ride the bound transport; an ack and a result come back', async () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    const acks: unknown[] = [];
    const rid = c.act('mic_mute', { on: true }, (ok, why) => acks.push([ok, why]));
    const p = c.query<{ n: number }>('work.list');
    const [, act, query] = t.frames();
    expect(act).toMatchObject({ type: 'act', act: 'mic_mute', on: true, rid });
    expect(query).toMatchObject({ type: 'query', name: 'work.list' });
    t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: 'muted' });
    t.receive({ type: 'result', id: query.id, ok: true, data: { n: 1 } });
    expect(acks).toEqual([[true, 'muted']]);
    await expect(p).resolves.toEqual({ n: 1 });
  });

  test('a close cleans up, marks reconnecting, and schedules no retry of its own', async () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    const p = c.query('work.list');
    t.close();
    await expect(p).rejects.toMatchObject({ code: 'unavailable' });
    expect(useLive.getState().conn).toBe('reconnecting');
    // nothing was opened behind our back: a query into the dropped
    // transport fails at once rather than waiting on a socket
    await expect(c.query('work.list')).rejects.toMatchObject({ code: 'unavailable' });
    // …and a fresh channel from the peer ladder resumes the same dance
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    expect(t2.frames()[0]?.type).toBe('have');
    t2.receive(HELLO);
    expect(useLive.getState().conn).toBe('live');
  });

  /**
   * B3. A data channel can die while the peer connection carrying it stays
   * healthy — `startPing` closes one itself after two missed pongs — and
   * ICE reports nothing. Setting `conn` was all this used to do, which no
   * longer reaches anybody: the remote gate holds a frozen picture and
   * needs telling that there is something to rebuild.
   */
  test('a close is surfaced to the transport owner', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    let closes = 0;
    c.bindTransport(t, { onClosed: () => { closes += 1; } });
    t.receive(HELLO);
    expect(closes).toBe(0);

    t.close();
    expect(closes).toBe(1);
  });

  test('a ghost transport closing late tells nobody it dropped', () => {
    // The old channel letting go after the ladder replaced it. The owner
    // is mid-session on the new one; it must not hear a drop.
    const c = new Connection('ws://never-opened.invalid/ws');
    const t1 = new FakeTransport();
    const t2 = new FakeTransport();
    let closes = 0;
    const onClosed = () => { closes += 1; };
    c.bindTransport(t1, { onClosed });
    c.bindTransport(t2, { onClosed });

    t1.close();

    expect(closes).toBe(0);
  });
});

/**
 * The feedback sheet's "stuck on Queuing… forever" bug: an act sent to a
 * socket that then drops before its ack arrives had no way back — `acks`
 * was never cleared on close, unlike `queries`. Pre-fix, both assertions
 * below fail: the first because nothing ever calls the handler, the
 * second is unaffected (it exercises the resend path this fix must not
 * break).
 */
describe('an act orphaned by a mid-flight disconnect', () => {
  test('an act already sent fails instead of hanging when the socket drops', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    const acks: unknown[] = [];
    c.act('mic_mute', { on: true }, (ok, why) => acks.push([ok, why]));
    t.close();
    expect(acks).toEqual([[false, 'connection dropped']]);
  });

  test('an act never sent (still queued) is left alone and resends on reconnect', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    t.readyState = WebSocket.CONNECTING;
    c.bindTransport(t);
    const acks: unknown[] = [];
    const rid = c.act('mic_mute', { on: true }, (ok, why) => acks.push([ok, why]));
    t.close();
    expect(acks).toEqual([]);

    const t2 = new FakeTransport();
    c.bindTransport(t2);
    t2.receive(HELLO);
    expect(t2.frames().some((f) => f.type === 'act' && f.rid === rid)).toBe(true);
  });
});

/**
 * Windows sign-in diagnosis: the page's `hello` can land before
 * `_state_wire_account` (or `_state_wire_shell`/commands) has run, and
 * `acts` was never updated again after that first snapshot — so
 * `useWired({acts:[...]})` stayed false for the whole session even once
 * the door was actually wired on the server. A `caps` frame is the fix:
 * `attach_registry` re-broadcasts the full act/query lists to every
 * connected client, and this page must fold them in without a reconnect.
 */
describe('caps frame (windows sign-in diagnosis)', () => {
  test('an act wired in after hello reaches an already-connected page', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    // The hello this page got landed before account wiring finished —
    // exactly the race on the Windows box.
    expect(useWiredStore.getState().acts?.has('account.sign_in')).toBe(false);

    t.receive({
      type: 'caps',
      acts: ['say', 'mic_mute', 'account.sign_in'],
      queries: ['work.list', 'account.status'],
    });

    expect(useWiredStore.getState().acts?.has('account.sign_in')).toBe(true);
    expect(useWiredStore.getState().queries?.has('account.status')).toBe(true);
    // Never drops what the hello already granted.
    expect(useWiredStore.getState().acts?.has('mic_mute')).toBe(true);
    expect(useWiredStore.getState().queries?.has('work.list')).toBe(true);
  });

  test('a query-only caps frame reaches a page whose hello predates the vault (Memory screen)', () => {
    // `_work_boot` attaches the vault's registry (memory.tree, memory.note
    // — MemoryScreen.tsx's `vaultMode` gate) later still than the account
    // doors: after the prerequisites check and onboarding-act publish.
    // A page connected in that window sees the same stale-hello symptom,
    // this time as LegacyMemory rendering instead of VaultMemory.
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    expect(useWiredStore.getState().queries?.has('memory.tree')).toBe(false);
    expect(useWiredStore.getState().queries?.has('memory.note')).toBe(false);

    // No new acts on this one — a query-only caps frame must still merge.
    t.receive({ type: 'caps', queries: ['work.list', 'memory.tree', 'memory.note'] });

    expect(useWiredStore.getState().queries?.has('memory.tree')).toBe(true);
    expect(useWiredStore.getState().queries?.has('memory.note')).toBe(true);
    // acts, untouched by this frame, must not be cleared out.
    expect(useWiredStore.getState().acts?.has('mic_mute')).toBe(true);
  });
});

/**
 * The epoch. Slice versions
 * are per-process counters that restart at 0; the boot id is what tells a
 * page that outlived a session restart that the numbers it holds were
 * issued by a process that no longer exists.
 */
describe('the boot id', () => {
  test('absent on a first connect, echoed on every handshake after a hello', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    expect(t.frames()[0]).not.toHaveProperty('boot');
    t.receive({ ...HELLO, server: { ...HELLO.server, boot: 'aaa' } });
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    expect(t2.frames()[0]).toMatchObject({ boot: 'aaa' });
  });

  test('a hello from a different process drops the versions it did not refresh', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { session: 5, agents: 4 },
      state: { session: { activity: 'listening' }, agents: { agents: { 'a-1': {} } } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
    });
    expect(sliceVersion('agents')).toBe(4);

    // …the session restarts. The new process's `agents` sits at 1, below
    // the 4 we claim, so it withholds the slice. Before the epoch this
    // client kept the dead session's board and re-claimed 4 forever.
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    t2.receive({
      type: 'hello',
      root: { session: 2, agents: 1 },
      state: { session: { activity: 'thinking' } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'bbb' },
    });
    // data survives so the screen keeps painting, but the claim is gone
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': {} });
    expect(sliceVersion('agents')).toBe(-1);
    expect(sliceVersion('session')).toBe(2);

    const t3 = new FakeTransport();
    c.bindTransport(t3);
    const have = t3.frames()[0] as { versions: Record<string, number>; boot: string };
    expect(have.boot).toBe('bbb');
    expect(have.versions.agents).toBeUndefined();
    expect(have.versions.session).toBe(2);
  });

  test('a slice named but withheld at version 0 counts as received; a higher one does not', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { review: 0, permissions: 7 },
      state: {},
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'ccc' },
    });
    // version 0 = never written, so the schema default IS what the server
    // holds and nothing is invented by saying so
    expect(sliceVersion('review')).toBe(0);
    // version 7 = real data we do not have; claiming it would manufacture
    // the stale-forever state this whole change exists to end
    expect(sliceVersion('permissions')).toBe(-1);
  });
});

describe('bindTransport({ fresh })', () => {
  test('without it, a rebind is byte-identical to today', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { agents: 4 },
      state: { agents: { agents: { 'a-1': {} } } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
    });
    const resyncs = useLive.getState().resyncs;
    t.close();
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    const have = t2.frames()[0] as { type: string; versions: Record<string, number>; boot: string };
    expect(have).toMatchObject({ type: 'have', versions: { agents: 4 }, boot: 'aaa' });
    expect(useLive.getState().resyncs).toBe(resyncs);
  });

  test('with it, the `have` claims nothing and the resync key bumps before the frame ships', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { agents: 4 },
      state: { agents: { agents: { 'a-1': {} } } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
    });
    const resyncs = useLive.getState().resyncs;
    t.close();
    const t2 = new FakeTransport();
    c.bindTransport(t2, { fresh: true });
    const have = t2.frames()[0] as { type: string; versions: Record<string, number>; boot: string };
    // the resync key already bumped by the time the frame went out — an
    // ErrorBoundary keyed on it resets before the fresh snapshot lands, not after
    expect(useLive.getState().resyncs).toBe(resyncs + 1);
    expect(have).toMatchObject({ type: 'have', versions: {}, boot: 'aaa' });
    // the boot id itself is untouched by `fresh` — it is not what this option is for
    expect(sliceVersion('agents')).toBe(-1);
  });
});

/**
 * The bind epoch (task D2). It is not a
 * connection state — it is the number a per-connection subscription
 * watches to know it has to register itself with the server again, now
 * that a drop no longer unmounts the app and does that by accident.
 */
describe('bindEpoch', () => {
  test('one bump per transport that comes up, and none for one that never does', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const before = useLive.getState().bindEpoch;

    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    expect(useLive.getState().bindEpoch).toBe(before + 1);

    // a channel handed over before it opens is not a connection yet:
    // anything sent now goes nowhere, so nothing may re-register
    t.close();
    const t2 = new FakeTransport();
    t2.readyState = WebSocket.CONNECTING;
    c.bindTransport(t2, { fresh: true });
    expect(useLive.getState().bindEpoch).toBe(before + 1);

    t2.readyState = WebSocket.OPEN;
    t2.onopen?.(new Event('open'));
    expect(useLive.getState().bindEpoch).toBe(before + 2);
  });

  test('the epoch bumps behind the handshake, never in front of it', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    let sentWhenBumped: string[] = [];
    const unsub = useLive.subscribe(() => { sentWhenBumped = [...t.sent]; });
    c.bindTransport(t);
    unsub();
    // whatever a re-registering subscriber sends, it lands after `have`
    expect((JSON.parse(sentWhenBumped[0]) as { type: string }).type).toBe('have');
  });

  test('a resync is not a rebind — the connection, and everything on it, is the same one', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    const epoch = useLive.getState().bindEpoch;
    c.resync();
    // asking for the state again does not cost an attached shell its
    // attachment, so nothing should be asked for again either
    expect(useLive.getState().bindEpoch).toBe(epoch);
  });
});

describe('resync', () => {
  test('re-sends `have` claiming nothing, and the screen keeps its data', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { agents: 4 },
      state: { agents: { agents: { 'a-1': {} } } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
    });
    const resyncs = useLive.getState().resyncs;
    c.resync();
    const have = t.frames()[1] as { type: string; versions: Record<string, number>; boot: string };
    expect(have).toMatchObject({ type: 'have', versions: {}, boot: 'aaa' });
    // the reset key every route ErrorBoundary watches
    expect(useLive.getState().resyncs).toBe(resyncs + 1);
    // nothing blinks while the fresh snapshot is in flight
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': {} });
    expect(sliceVersion('agents')).toBe(-1);
  });

  test('while disconnected it still drops the versions the reconnect would claim', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { agents: 4 },
      state: { agents: { agents: { 'a-1': {} } } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'aaa' },
    });
    t.close();
    c.resync();
    const t2 = new FakeTransport();
    c.bindTransport(t2);
    expect(t2.frames()[0]).toMatchObject({ type: 'have', versions: {} });
  });
});

/**
 * state-sync T3/T4 — diff patches, gap detection, parts and `follows`.
 *
 * The compatibility order matters and is the reason this lands before the
 * relay ever sends a diff: a client must understand `from` before any
 * server sets it. Against an old server every patch here takes the first
 * branch and the behaviour is byte-identical to what it was.
 */
describe('diff patches (state-sync T3/T4)', () => {
  const agentsHello = (version: number, agents: Record<string, unknown>) => ({
    type: 'hello',
    root: { agents: version },
    state: { agents: { agents, scratchpad: {} } },
    server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-1' },
  });

  const bound = () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    return { c, t };
  };

  test('the have frame announces proto 4', () => {
    const { t } = bound();
    expect(t.frames()[0]).toMatchObject({ type: 'have', proto: 4 });
  });

  test('a from-less patch replaces the slice, exactly as an old server sends', () => {
    const { t } = bound();
    t.receive(agentsHello(4, { 'a-1': { n: 1 } }));
    t.receive({ type: 'patch', slice: 'agents', version: 5,
                data: { agents: { 'a-2': { n: 2 } }, scratchpad: {} } });
    expect(useAgents.getState().data.agents).toEqual({ 'a-2': { n: 2 } });
    expect(sliceVersion('agents')).toBe(5);
  });

  test('a diff whose from we hold applies, and untouched rows keep identity', () => {
    const { t } = bound();
    t.receive(agentsHello(4, { 'a-1': { n: 1 }, 'a-2': { n: 2 } }));
    const before = useAgents.getState().data.agents;
    t.receive({ type: 'patch', slice: 'agents', from: 4, version: 5,
                set: { agents: { 'a-2': { n: 9 } } } });
    const after = useAgents.getState().data.agents;
    expect(after).toEqual({ 'a-1': { n: 1 }, 'a-2': { n: 9 } });
    expect(sliceVersion('agents')).toBe(5);
    // the whole point of a per-entity patch: one row re-renders
    expect(after['a-1']).toBe(before['a-1']);
    expect(after['a-2']).not.toBe(before['a-2']);
  });

  test('a del removes the entity and a version we already hold is dropped', () => {
    const { t } = bound();
    t.receive(agentsHello(4, { 'a-1': { n: 1 }, 'a-2': { n: 2 } }));
    t.receive({ type: 'patch', slice: 'agents', from: 4, version: 5,
                del: { agents: ['a-2'] } });
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': { n: 1 } });
    // a duplicate of a frame we have already applied changes nothing
    t.receive({ type: 'patch', slice: 'agents', from: 4, version: 5,
                del: { agents: ['a-1'] } });
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': { n: 1 } });
    expect(sliceVersion('agents')).toBe(5);
  });

  test('held < from sends exactly one sync and keeps painting the old data', () => {
    const { t } = bound();
    t.receive(agentsHello(4, { 'a-1': { n: 1 } }));
    const sentBefore = t.frames().length;
    t.receive({ type: 'patch', slice: 'agents', from: 9, version: 10,
                set: { agents: { 'a-9': { n: 9 } } } });
    const syncs = t.frames().slice(sentBefore).filter((f) => f.type === 'sync');
    expect(syncs).toEqual([{ type: 'sync', slice: 'agents', have: 4 }]);
    // the screen is behind, not wrong
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': { n: 1 } });
    expect(sliceVersion('agents')).toBe(4);
    expect(useAgents.getState().gap).toBe(true);
    expect(useLive.getState().syncingSlices).toEqual(['agents']);

    // a second gap on the same slice does NOT ask again
    t.receive({ type: 'patch', slice: 'agents', from: 10, version: 11,
                set: { agents: { 'a-9': { n: 10 } } } });
    expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(1);

    // and the answer settles it
    t.receive({ type: 'patch', slice: 'agents', version: 11,
                data: { agents: { 'a-9': { n: 10 } }, scratchpad: {} } });
    expect(useAgents.getState().gap).toBe(false);
    expect(useLive.getState().syncingSlices).toEqual([]);
  });

  test('a list op from an older base is a gap, not a double append', () => {
    // The carve-out design §3.4 does not make: `set`/`del` are idempotent
    // so an older base is harmless, but an append applied to a state that
    // already has the appended item appends it twice.
    const { t } = bound();
    t.receive({
      type: 'hello',
      root: { machine_channel: 7 },
      state: { machine_channel: { lines: ['a', 'b'], cursor: 0, pause_at: 0 } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-1' },
    });
    const before = t.frames().length;
    t.receive({ type: 'patch', slice: 'machine_channel', from: 5, version: 8,
                list: { lines: { drop_head: 0, append: ['c'] } } });
    expect(useMachineChannel.getState().data.lines).toEqual(['a', 'b']);
    expect(t.frames().slice(before)).toEqual(
      [{ type: 'sync', slice: 'machine_channel', have: 7 }]);
  });

  test('a keyed diff from an older base still applies', () => {
    const { t } = bound();
    t.receive(agentsHello(7, { 'a-1': { n: 1 } }));
    t.receive({ type: 'patch', slice: 'agents', from: 5, version: 8,
                set: { agents: { 'a-2': { n: 2 } } } });
    expect(useAgents.getState().data.agents)
      .toEqual({ 'a-1': { n: 1 }, 'a-2': { n: 2 } });
    expect(sliceVersion('agents')).toBe(8);
  });

  test('three parts stage and commit exactly once', () => {
    const { t } = bound();
    t.receive(agentsHello(4, { old: { n: 0 } }));
    const applied: number[] = [];
    const unsub = useAgents.subscribe(() => applied.push(1));
    t.receive({ type: 'patch', slice: 'agents', version: 9, part: 1, parts: 3,
                data: { agents: { 'a-1': { n: 1 } }, scratchpad: {} } });
    expect(useAgents.getState().data.agents).toEqual({ old: { n: 0 } });
    t.receive({ type: 'patch', slice: 'agents', version: 9, part: 2, parts: 3,
                data: { agents: { 'a-2': { n: 2 } } } });
    expect(sliceVersion('agents')).toBe(4);
    t.receive({ type: 'patch', slice: 'agents', version: 9, part: 3, parts: 3,
                data: { agents: { 'a-3': { n: 3 } } } });
    unsub();
    expect(useAgents.getState().data.agents).toEqual({
      'a-1': { n: 1 }, 'a-2': { n: 2 }, 'a-3': { n: 3 } });
    expect(sliceVersion('agents')).toBe(9);
    // the board never painted half a registry
    expect(applied).toHaveLength(1);
  });

  /**
   * projsplit: `ProjectsSlice.projects` is
   * a LIST, so it used to go whole into one frame — 185,743 bytes measured
   * live, one unpaced `channel.send()` that wrecked audio for seconds.
   * `split()` (vori/state/parts.py) now chunks a list by position and tags
   * each part with the index range it covers (`msg.lists`); the client
   * must concatenate those ranges in part order rather than merge or
   * replace, or it silently keeps only the last chunk.
   */
  const projectsHello = (version: number, projects: unknown[]) => ({
    type: 'hello',
    root: { projects: version },
    state: { projects: { products: [], projects, active: '' } },
    server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-1' },
  });

  test('a chunked list field concatenates across parts, in order, and commits once', () => {
    const { t } = bound();
    t.receive(projectsHello(4, [{ slug: 'old' }]));
    const applied: number[] = [];
    const unsub = useProjects.subscribe(() => applied.push(1));
    t.receive({ type: 'patch', slice: 'projects', version: 9, part: 1, parts: 3,
                data: { projects: [{ slug: 'p0' }, { slug: 'p1' }] },
                lists: { projects: { from: 0, to: 2, total: 5 } } });
    // not committed yet — the pre-patch list is still what's held
    expect(useProjects.getState().data.projects).toEqual([{ slug: 'old' }]);
    t.receive({ type: 'patch', slice: 'projects', version: 9, part: 2, parts: 3,
                data: { projects: [{ slug: 'p2' }, { slug: 'p3' }] },
                lists: { projects: { from: 2, to: 4, total: 5 } } });
    expect(sliceVersion('projects')).toBe(4);
    // the last part also carries an ordinary (non-list) field, in the same
    // message as the closing list chunk — the two paths must not interfere
    t.receive({ type: 'patch', slice: 'projects', version: 9, part: 3, parts: 3,
                data: { projects: [{ slug: 'p4' }], active: 'p0' },
                lists: { projects: { from: 4, to: 5, total: 5 } } });
    unsub();
    // RED PROOF: replace the `if (range) { ... }` branch in stagePart()
    // with the old unconditional `staged.data[field] = value`, and this
    // becomes `[{ slug: 'p4' }]` — only the last chunk, not the five-item
    // list. That is the corrupted-screen failure this test exists to catch.
    expect(useProjects.getState().data.projects).toEqual(
      [{ slug: 'p0' }, { slug: 'p1' }, { slug: 'p2' }, { slug: 'p3' }, { slug: 'p4' }]);
    expect(useProjects.getState().data.active).toBe('p0');
    expect(sliceVersion('projects')).toBe(9);
    // the board never painted half a list
    expect(applied).toHaveLength(1);
  });

  test('a part for a newer version mid-sequence supersedes a chunked list in progress', () => {
    const { t } = bound();
    t.receive(projectsHello(4, [{ slug: 'old' }]));
    t.receive({ type: 'patch', slice: 'projects', version: 9, part: 1, parts: 3,
                data: { projects: [{ slug: 'p0' }, { slug: 'p1' }] },
                lists: { projects: { from: 0, to: 2, total: 5 } } });
    // a newer version's own part 1 arrives before version 9 finished — it
    // must drop the version-9 chunks in progress, exactly as a from-less
    // full replacement or a fresh dict-part sequence already does
    // (connection.ts:679: `staged.version !== msg.version` resets `data`).
    t.receive({ type: 'patch', slice: 'projects', version: 11, part: 1, parts: 2,
                data: { projects: [{ slug: 'q0' }] },
                lists: { projects: { from: 0, to: 1, total: 2 } } });
    expect(useProjects.getState().data.projects).toEqual([{ slug: 'old' }]);
    t.receive({ type: 'patch', slice: 'projects', version: 11, part: 2, parts: 2,
                data: { projects: [{ slug: 'q1' }] },
                lists: { projects: { from: 1, to: 2, total: 2 } } });
    // RED PROOF: if the version reset at the top of stagePart() didn't
    // clear `staged.data`, this would be `[{slug:'p0'},{slug:'p1'},{slug:'q1'}]`
    // — a half-old, half-new list, worse than a merely stale one.
    expect(useProjects.getState().data.projects).toEqual([{ slug: 'q0' }, { slug: 'q1' }]);
    expect(sliceVersion('projects')).toBe(11);
  });

  /**
   * The phone-lag regression, diagnosed in. Over a relay the send budget is
   * 24 KB/s, so a ~1 MB slice split at PART_MAX takes ~41 s to arrive —
   * eight times SYNC_RETRY_MS. The retry used to be cleared only by
   * `settle()`, which runs on the LAST part, so a slice that was already
   * streaming in got re-requested about six times per delivery and the
   * relay answered each one with another full copy. Measured live: 4.32 MB
   * offered in a minute against a 1.44 MB/min budget.
   */
  test('parts arriving hold the retry off — a slice being delivered is not re-asked', () => {
    vi.useFakeTimers();
    try {
      const { t } = bound();
      t.receive(agentsHello(4, { 'a-1': { n: 1 } }));
      // a gap opens: exactly one sync goes out
      t.receive({ type: 'patch', slice: 'agents', from: 9, version: 10,
                  set: { agents: { 'a-9': { n: 9 } } } });
      expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(1);

      // the answer streams in as parts, 4 s apart — slower end to end than
      // SYNC_RETRY_MS, but never 5 s without progress
      for (let part = 1; part <= 5; part += 1) {
        vi.advanceTimersByTime(4_000);
        t.receive({ type: 'patch', slice: 'agents', version: 10,
                    part, parts: 6, data: { agents: { [`p-${part}`]: { n: part } } } });
      }
      // 20 s of delivery, four retry periods — and not one extra ask.
      // RED PROOF: drop `this.touchSync(slice)` from stagePart() in
      // connection.ts and this is 4 syncs, not 1.
      expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(1);

      // the last part commits and clears the gap for good
      vi.advanceTimersByTime(4_000);
      t.receive({ type: 'patch', slice: 'agents', version: 10,
                  part: 6, parts: 6, data: { agents: { 'p-6': { n: 6 } } } });
      expect(useAgents.getState().gap).toBe(false);
      vi.advanceTimersByTime(30_000);
      expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });

  test('a delivery that stalls mid-slice is still re-asked', () => {
    // The retry is re-armed by a part, never cancelled by one. A peer that
    // drops halfway through must not leave the slice waiting forever —
    // that would trade a lagging board for a permanently frozen one.
    vi.useFakeTimers();
    try {
      const { t } = bound();
      t.receive(agentsHello(4, { 'a-1': { n: 1 } }));
      t.receive({ type: 'patch', slice: 'agents', from: 9, version: 10,
                  set: { agents: { 'a-9': { n: 9 } } } });
      t.receive({ type: 'patch', slice: 'agents', version: 10, part: 1, parts: 6,
                  data: { agents: { 'p-1': { n: 1 } } } });
      expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(1);
      // ...and then nothing more arrives
      vi.advanceTimersByTime(5_000);
      expect(t.frames().filter((f) => f.type === 'sync')).toHaveLength(2);
      expect(useAgents.getState().gap).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  test('hello + follows is live at once and says syncing until the slices land', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive({
      type: 'hello',
      root: { session: 3, agents: 167 },
      state: { session: { activity: 'listening' } },
      follows: { agents: 167 },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-1' },
    });
    // By design, nothing waits for the state.
    expect(useLive.getState().conn).toBe('live');
    expect(useLive.getState().syncingSlices).toEqual(['agents']);
    // a slice named in `follows` is never marked empty-received — it was
    // withheld on purpose and is on its way
    expect(sliceVersion('agents')).toBe(-1);

    t.receive({ type: 'patch', slice: 'agents', version: 167,
                data: { agents: { 'a-1': {} }, scratchpad: {} } });
    expect(useLive.getState().syncingSlices).toEqual([]);
    expect(sliceVersion('agents')).toBe(167);
  });

  test('a new handshake drops whatever the last one had outstanding', () => {
    const { c, t } = bound();
    t.receive(agentsHello(4, { 'a-1': { n: 1 } }));
    t.receive({ type: 'patch', slice: 'agents', from: 9, version: 10, set: {} });
    expect(useAgents.getState().gap).toBe(true);
    t.receive(agentsHello(11, { 'a-1': { n: 1 } }));
    expect(useAgents.getState().gap).toBe(false);
    expect(useLive.getState().syncingSlices).toEqual([]);
    expect(c).toBeTruthy();
  });
});

/**
 * remote-state-transport design §6.2, build L3 — an oversized `ack`/
 * `result` splits into parts the way a full slice does (`parts.py
 * split_reply()`), and the client stages by `rid`/`id` the way `stagePart`
 * stages by slice: merge as parts arrive, fire the handler once, on the
 * last one, with the joined `data`.
 */
describe('ack/result parts (remote-state-transport design §6.2, build L3)', () => {
  const bound = () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    return { c, t };
  };

  test('three ack parts fire the handler once with the joined data', () => {
    const { c, t } = bound();
    const acks: unknown[] = [];
    const rid = c.act('mic_mute', { on: true }, (ok, why, data) => acks.push([ok, why, data]));

    t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: '', part: 1, parts: 3,
                data: { rows: [{ id: 0 }, { id: 1 }] }, lists: { rows: { from: 0, to: 2, total: 5 } } });
    expect(acks).toEqual([]);            // RED PROOF: the handler must not fire early
    t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: '', part: 2, parts: 3,
                data: { rows: [{ id: 2 }, { id: 3 }] }, lists: { rows: { from: 2, to: 4, total: 5 } } });
    expect(acks).toEqual([]);
    t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: '', part: 3, parts: 3,
                data: { rows: [{ id: 4 }], total: 5 },
                lists: { rows: { from: 4, to: 5, total: 5 } } });

    expect(acks).toEqual([[true, '', {
      rows: [{ id: 0 }, { id: 1 }, { id: 2 }, { id: 3 }, { id: 4 }],
      total: 5,
    }]]);
  });

  test('a query result assembles the same way and resolves once', async () => {
    const { c, t } = bound();
    const p = c.query<{ rows: number[] }>('work.list');
    const [, query] = t.frames();

    t.receive({ type: 'result', id: query.id, ok: true, part: 1, parts: 2,
                data: { rows: [1, 2] }, lists: { rows: { from: 0, to: 2, total: 3 } } });
    t.receive({ type: 'result', id: query.id, ok: true, part: 2, parts: 2,
                data: { rows: [3] }, lists: { rows: { from: 2, to: 3, total: 3 } } });

    await expect(p).resolves.toEqual({ rows: [1, 2, 3] });
  });

  test('a proto-2 server never sends parts, and a whole ack still fires once', () => {
    const { c, t } = bound();
    const acks: unknown[] = [];
    const rid = c.act('mic_mute', { on: true }, (ok, why, data) => acks.push([ok, why, data]));
    t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: 'muted', data: { n: 1 } });
    expect(acks).toEqual([[true, 'muted', { n: 1 }]]);
  });
});

/**
 * state-sync T8/T10 — the control channel, the two reports, and the
 * phone's own liveness window.
 */
describe('the control channel and liveness (state-sync T8/T10)', () => {
  class TwoChannelTransport extends FakeTransport {
    ctl: string[] = [];
    bulkBytes = 0;
    sendControl(data: string): void {
      this.ctl.push(data);
    }
    bytesReceived(): number {
      return this.bulkBytes;
    }
    ctlFrames(): Array<Record<string, unknown>> {
      return this.ctl.map((s) => JSON.parse(s) as Record<string, unknown>);
    }
  }

  test('rx goes out on receipt once 2 KB has arrived, at most one per 50 ms', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws',
                               { pingIntervalMs: 5000, pingMaxMisses: 6 });
      const t = new TwoChannelTransport();
      c.bindTransport(t);
      const rxs = () => t.ctlFrames().filter((f) => f.type === 'rx').map((f) => f.bytes);
      // under 2 KB: nothing to report yet
      t.bulkBytes = 1000;
      t.receive({ type: 'pong', t: 0 });
      expect(rxs()).toEqual([]);
      // over it: reported on that very message, no ping needed
      t.bulkBytes = 3000;
      t.receive({ type: 'pong', t: 0 });
      expect(rxs()).toEqual([3000]);
      // a burst inside 50 ms is held back, not sent per message
      vi.advanceTimersByTime(10);
      t.bulkBytes = 9000;
      t.receive({ type: 'pong', t: 0 });
      t.bulkBytes = 15000;
      t.receive({ type: 'pong', t: 0 });
      expect(rxs()).toEqual([3000]);
      // and the held report goes out, with the latest figure, when 50 ms is up
      vi.advanceTimersByTime(40);
      expect(rxs()).toEqual([3000, 15000]);
      // 1 KB more is under the threshold: stays quiet
      vi.advanceTimersByTime(100);
      t.bulkBytes = 16000;
      t.receive({ type: 'pong', t: 0 });
      vi.advanceTimersByTime(100);
      expect(rxs()).toEqual([3000, 15000]);
    } finally {
      vi.useRealTimers();
    }
  });

  test('the ping rides the control channel, the have does not', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws',
                               { pingIntervalMs: 5000, pingMaxMisses: 6 });
      const t = new TwoChannelTransport();
      c.bindTransport(t);
      // the handshake needs order and delivery: bulk, always
      expect(t.frames().map((f) => f.type)).toEqual(['have']);
      expect(t.ctl).toEqual([]);
      vi.advanceTimersByTime(5000);
      expect(t.ctlFrames().map((f) => f.type)).toContain('ping');
      expect(t.frames().map((f) => f.type)).toEqual(['have']);
    } finally {
      vi.useRealTimers();
    }
  });

  test('a remote transport survives 20 s of silence and dies at 30', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws',
                               { pingIntervalMs: 5000, pingMaxMisses: 6 });
      const t = new TwoChannelTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      // the miss counter arms only once a pong has ever arrived
      vi.advanceTimersByTime(5000);
      t.receive({ type: 'pong', t: 1 });

      vi.advanceTimersByTime(20_000);
      expect(t.closed).toBe(false);   // today's desktop window would be dead
      vi.advanceTimersByTime(15_000);
      expect(t.closed).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  test('the have frame declares client.kind window in the desktop shell, browser outside it', () => {
    const w = window as unknown as { __TAURI__?: unknown };
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    expect(t.frames()[0]).toMatchObject({ type: 'have', client: { kind: 'browser' } });
    w.__TAURI__ = { event: { listen: () => {}, emit: () => {} } };
    try {
      const t2 = new FakeTransport();
      c.bindTransport(t2);
      expect(t2.frames()[0]).toMatchObject({ type: 'have', client: { kind: 'window' } });
    } finally {
      delete w.__TAURI__;
    }
  });

  test('the desktop socket keeps its own 10 s x 2', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      vi.advanceTimersByTime(10_000);
      t.receive({ type: 'pong', t: 1 });
      vi.advanceTimersByTime(30_000);
      expect(t.closed).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  test('rx reports cumulative bulk bytes, and only when they moved', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws',
                               { pingIntervalMs: 5000, pingMaxMisses: 6 });
      const t = new TwoChannelTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      t.bulkBytes = 4096;
      vi.advanceTimersByTime(5000);
      const rx = t.ctlFrames().filter((f) => f.type === 'rx');
      expect(rx).toEqual([{ type: 'rx', bytes: 4096 }]);
      // nothing arrived since: no second report
      vi.advanceTimersByTime(5000);
      expect(t.ctlFrames().filter((f) => f.type === 'rx')).toHaveLength(1);
      t.bulkBytes = 9000;
      vi.advanceTimersByTime(5000);
      expect(t.ctlFrames().filter((f) => f.type === 'rx'))
        .toEqual([{ type: 'rx', bytes: 4096 }, { type: 'rx', bytes: 9000 }]);
    } finally {
      vi.useRealTimers();
    }
  });

  test('the link report carries the pair and the concealment', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new TwoChannelTransport();
    c.bindTransport(t);
    c.reportLink('relay', 0.07);
    // a sample with no concealment figure says so by omission, never 0
    c.reportLink('direct', null);
    expect(t.ctlFrames().filter((f) => f.type === 'link')).toEqual([
      { type: 'link', pair: 'relay', conceal: 0.07 },
      { type: 'link', pair: 'direct' },
    ]);
  });

  test('the link report carries the phone playout lag when it has one (htmlpad 4.5)', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new TwoChannelTransport();
    c.bindTransport(t);
    c.reportLink('direct', null, 0.08349);
    c.reportLink('direct', null, null);
    expect(t.ctlFrames().filter((f) => f.type === 'link')).toEqual([
      { type: 'link', pair: 'direct', j: 0.083 },
      { type: 'link', pair: 'direct' },
    ]);
  });

  test('a transport with no control channel sends everything down one', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws',
                               { pingIntervalMs: 5000, pingMaxMisses: 6 });
      const t = new FakeTransport();     // an old bundle's single channel
      c.bindTransport(t);
      vi.advanceTimersByTime(5000);
      expect(t.frames().map((f) => f.type)).toEqual(['have', 'ping']);
      c.reportLink('relay', 0.5);
      expect(t.frames().map((f) => f.type)).toEqual(['have', 'ping', 'link']);
      expect(t.frames().at(-1)).toMatchObject({ pair: 'relay' });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('setView (remote-state-transport design §5.1, build L4)', () => {
  class CtlTransport extends FakeTransport {
    ctl: string[] = [];
    sendControl(data: string): void {
      this.ctl.push(data);
    }
    ctlFrames(): Array<Record<string, unknown>> {
      return this.ctl.map((s) => JSON.parse(s) as Record<string, unknown>);
    }
  }

  test('declared before any transport is bound, sent once one opens — right after `have`', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    c.setView('agents', 'pi-t17', true);
    const t = new FakeTransport();
    c.bindTransport(t);
    expect(t.frames().map((f) => f.type)).toEqual(['have', 'view']);
    expect(t.frames()[0]).toMatchObject({
      view: { surface: 'agents', entity: 'pi-t17', visible: true } });
    expect(t.frames()[1]).toMatchObject({ surface: 'agents', entity: 'pi-t17', visible: true });
  });

  test('a `have` with no known view omits the field and still works', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    expect(t.frames()[0]).toMatchObject({ type: 'have' });
    expect('view' in t.frames()[0]).toBe(false);
  });

  test('a later call while live sends immediately, on the control channel', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new CtlTransport();
    c.bindTransport(t);
    c.setView('work', 'proj-x', false);
    expect(t.frames().map((f) => f.type)).toEqual(['have']);   // not on the ordered channel
    expect(t.ctlFrames()).toEqual([
      { type: 'view', surface: 'work', entity: 'proj-x', visible: false },
    ]);
  });

  test('a reconnect re-declares the last view right after the new `have`', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('shell', undefined, true);
    c.resync();
    expect(t.frames().map((f) => f.type)).toEqual(['have', 'view', 'have', 'view']);
    expect(t.frames().at(-1)).toMatchObject({ surface: 'shell', visible: true });
  });

  test('no view declared yet: a `have` goes out alone, nothing thrown', () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    expect(() => c.bindTransport(t)).not.toThrow();
    expect(t.frames().map((f) => f.type)).toEqual(['have']);
  });
});

describe('view_latency (remote-state-transport design §8.5, build L5)', () => {
  test('a surface whose slice has not arrived logs ms/from_version once the matching patch settles', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('work', 'proj-x', true);
    t.receive({ type: 'patch', slice: 'projects', version: 1,
                data: { products: [], projects: [], active: 'proj-x' } });
    const log = t.frames().find((f) => f.type === 'clientlog');
    expect(log).toBeTruthy();
    expect(log!.events).toEqual([
      { kind: 'view_latency', surface: 'work', from_version: -1, ms: expect.any(Number) },
    ]);
  });

  test('a surface already caught up logs nothing on the next patch — no manufactured zero', () => {
    resetVersions();
    useProjects.getState().apply({ products: [], projects: [], active: '' }, 2);
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('work', 'proj-x', true);
    t.receive({ type: 'patch', slice: 'projects', from: 2, version: 3, set: {} });
    expect(t.frames().some((f) => f.type === 'clientlog')).toBe(false);
  });

  test('a surface with no tier-2 slices (gate) never arms — no clientlog ever', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('gate', undefined, true);
    t.receive({ type: 'patch', slice: 'session', version: 1, data: {} });
    expect(t.frames().some((f) => f.type === 'clientlog')).toBe(false);
  });

  test('the hello itself completes the measurement for a slice it carries inline', () => {
    resetVersions();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('work', 'proj-x', true);
    t.receive({
      ...HELLO,
      root: { session: 3, projects: 1 },
      state: { session: { activity: 'listening' }, projects: { products: [], projects: [], active: 'proj-x' } },
    });
    const log = t.frames().find((f) => f.type === 'clientlog');
    expect(log).toBeTruthy();
    expect(log!.events).toEqual([
      { kind: 'view_latency', surface: 'work', from_version: -1, ms: expect.any(Number) },
    ]);
  });
});

/**
 * Phone Home payload, option 1: Home's tier-2 set is `machine_channel`,
 * `agents_live` and `streams`. Against an older backend that serves
 * neither projection, the measurement must wait on what Home actually
 * draws then — `agents` and `projects` — rather than on two slices that
 * will never come.
 */
describe('view_latency on Home (phone Home payload, option 1)', () => {
  const unwire = () => useWiredStore.setState({
    ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null, server: null,
  });

  test('a backend with the projections completes Home from the hello alone', () => {
    resetVersions();
    unwire();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('home', undefined, true);
    t.receive({
      ...HELLO,
      // `agents` and `projects` named in root, never sent: they follow at
      // tier 3, and Home must not wait on them
      root: { session: 3, machine_channel: 1, agents_live: 1, streams: 1, agents: 9, projects: 4 },
      state: {
        session: { activity: 'listening' },
        machine_channel: { lines: [], cursor: 0, pause_at: 0 },
        agents_live: { agents: {} },
        streams: { streams: [] },
      },
    });
    const log = t.frames().find((f) => f.type === 'clientlog');
    expect(log?.events).toEqual([
      { kind: 'view_latency', surface: 'home', from_version: -1, ms: expect.any(Number) },
    ]);
  });

  test('an older backend: Home waits on `agents` and `projects`, and completes when both land', () => {
    resetVersions();
    unwire();
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    c.setView('home', undefined, true);
    t.receive({
      ...HELLO,
      root: { session: 3, machine_channel: 1, agents: 2, projects: 2 },
      state: { session: { activity: 'listening' }, machine_channel: { lines: [], cursor: 0, pause_at: 0 } },
      follows: { agents: 2, projects: 2 },
    });
    expect(t.frames().some((f) => f.type === 'clientlog')).toBe(false);
    t.receive({ type: 'patch', slice: 'agents', version: 2, data: { agents: {}, scratchpad: {} } });
    expect(t.frames().some((f) => f.type === 'clientlog')).toBe(false);
    t.receive({ type: 'patch', slice: 'projects', version: 2,
                data: { products: [], projects: [], active: '' } });
    const log = t.frames().find((f) => f.type === 'clientlog');
    expect(log?.events).toEqual([
      { kind: 'view_latency', surface: 'home', from_version: -1, ms: expect.any(Number) },
    ]);
  });
});

/**
 * Build L6's focus, read on the phone: Home's `agents` arrives as ~100 parts
 * at tier 3 and commits only on the last one. The Mac leads part 1 with the
 * view's entity (a task opened from Home), so that record is held the
 * moment its part lands.
 */
describe('the view entity, out of a slice still staging', () => {
  test('part 1 carrying the declared entity is held before the slice commits', () => {
    resetVersions();
    useFocused.setState({ slice: '', key: '', record: null });
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    c.setView('home', 'old-task', true);
    t.receive({ type: 'patch', slice: 'agents', version: 5, part: 1, parts: 3,
                data: { agents: { 'old-task': { label: 'old-task', status: 'finished' } } } });
    expect(sliceVersion('agents')).toBe(-1);
    expect(useFocused.getState()).toMatchObject({
      slice: 'agents', key: 'old-task', record: { label: 'old-task', status: 'finished' } });
  });

  test('a part without the entity holds nothing', () => {
    resetVersions();
    useFocused.setState({ slice: '', key: '', record: null });
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    c.setView('home', 'old-task', true);
    t.receive({ type: 'patch', slice: 'agents', version: 5, part: 1, parts: 3,
                data: { agents: { other: { label: 'other', status: 'queued' } } } });
    expect(useFocused.getState().record).toBe(null);
  });
});

/**
 * Graceful-failure audit §1 #11: nothing on the wire waits forever. A
 * `hello` that never comes closes the socket instead of leaving the loader
 * on "starting vori" for good, and a query/act reply that never comes gets
 * a named timeout instead of hanging the caller.
 */
describe('bounded waits (graceful-failure audit §1 #11)', () => {
  test('a hello that never arrives closes the transport and the desktop socket backs off', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t, { onClosed: () => {} });
      expect(useLive.getState().conn).toBe('syncing');
      vi.advanceTimersByTime(14_999);
      expect(t.closed).toBe(false);
      vi.advanceTimersByTime(1);
      expect(t.closed).toBe(true);
      expect(useLive.getState().conn).toBe('reconnecting');
    } finally {
      vi.useRealTimers();
    }
  });

  test('a hello that does arrive cancels the deadline — no spurious close later', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      vi.advanceTimersByTime(60_000);
      expect(t.closed).toBe(false);
      expect(useLive.getState().conn).toBe('live');
    } finally {
      vi.useRealTimers();
    }
  });

  test('a query with no reply rejects on a named timeout, retriable like `unavailable`', async () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      const p = c.query('work.list');
      const assertion = expect(p).rejects.toMatchObject({ code: 'timeout' });
      vi.advanceTimersByTime(15_000);
      await assertion;
    } finally {
      vi.useRealTimers();
    }
  });

  test('an act with no ack fires its handler on the same named timeout, not left hanging', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      const acks: unknown[] = [];
      c.act('mic_mute', { on: true }, (ok, why) => acks.push([ok, why]));
      vi.advanceTimersByTime(14_999);
      expect(acks).toEqual([]);
      vi.advanceTimersByTime(1);
      expect(acks).toEqual([[false, 'timeout: no reply after 15s']]);
    } finally {
      vi.useRealTimers();
    }
  });

  test('an ack that arrives just under the deadline cancels the timeout — no double-fire', () => {
    vi.useFakeTimers();
    try {
      const c = new Connection('ws://never-opened.invalid/ws');
      const t = new FakeTransport();
      c.bindTransport(t);
      t.receive(HELLO);
      const acks: unknown[] = [];
      const rid = c.act('mic_mute', { on: true }, (ok, why) => acks.push([ok, why]));
      vi.advanceTimersByTime(14_000);
      t.receive({ type: 'ack', act: 'mic_mute', rid, ok: true, why: 'muted' });
      vi.advanceTimersByTime(2_000);
      expect(acks).toEqual([[true, 'muted']]);
    } finally {
      vi.useRealTimers();
    }
  });
});

/**
 * Slice persistence across a reload (remote-state-transport design §9.1,
 * build L7): a page that reloaded is not a fresh boot — it is the same
 * pairing asking again, and it should not have to wait for the world a
 * second time. `persistKey` stands in for `defaultPersistKey()`'s real
 * answer (the pairing credential on the phone, computed from `location`
 * and `localStorage` — not practical to fake convincingly here); every
 * other test in this file constructs `Connection` with none, so none of
 * them touch IndexedDB at all. Real timers throughout: the write side is
 * debounced on purpose (design §9.1's own "written on apply/merge,
 * debounced"), and faking that clock against fake-indexeddb's own
 * scheduling is not worth the fragility for two tests.
 */
describe('slice persistence across a reload (remote-state-transport design §9.1, build L7)', () => {
  test('a fresh Connection over a seeded store claims the seeded versions', async () => {
    resetVersions();
    const key = `l7-round-trip-${Math.random()}`;

    // Yesterday's session: a live connection gets a hello, and the write
    // side persists it in the background.
    const first = new Connection('ws://never-opened.invalid/ws', { persistKey: key });
    const t1 = new FakeTransport();
    first.bindTransport(t1);
    t1.receive({
      type: 'hello',
      root: { agents: 4 },
      state: { agents: { agents: { 'a-1': { n: 1 } }, scratchpad: {} } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-l7' },
    });
    await new Promise((r) => setTimeout(r, 400));   // past the write debounce
    first.stop();

    // This session never happened yet: the in-memory store goes back to
    // -1, the way an actual page reload starts.
    resetVersions();
    expect(sliceVersion('agents')).toBe(-1);

    // The reload: a brand new Connection, same pairing, no hello yet.
    const second = new Connection('ws://never-opened.invalid/ws', { persistKey: key });
    await new Promise((r) => setTimeout(r, 150));   // past the IndexedDB read
    const t2 = new FakeTransport();
    second.bindTransport(t2);
    second.stop();

    const have = t2.frames()[0] as { versions: Record<string, number>; boot?: string };
    expect(have.versions.agents).toBe(4);
    expect(have.boot).toBe('boot-l7');
    expect(useAgents.getState().data.agents).toEqual({ 'a-1': { n: 1 } });
  });

  test('the first `have` waits for the read, and a hydrate report follows it', async () => {
    resetVersions();
    const key = `l7-await-${Math.random()}`;
    const first = new Connection('ws://never-opened.invalid/ws', { persistKey: key });
    const t1 = new FakeTransport();
    first.bindTransport(t1);
    t1.receive({
      type: 'hello', root: { agents: 3 },
      state: { agents: { agents: { 'a-1': { n: 1 } }, scratchpad: {} } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-l7b' },
    });
    await new Promise((r) => setTimeout(r, 400));
    first.stop();
    resetVersions();

    // Bound at once — no pause for the read, which is the race C5 describes.
    const second = new Connection('ws://never-opened.invalid/ws', { persistKey: key });
    second.setView('home', undefined, true);
    const t2 = new FakeTransport();
    second.bindTransport(t2);
    await new Promise((r) => setTimeout(r, 450));
    second.stop();

    const frames = t2.frames();
    const have = frames[0] as { type: string; versions: Record<string, number>; boot?: string; view?: unknown };
    expect(have.type).toBe('have');
    expect(have.versions.agents).toBe(3);
    expect(have.boot).toBe('boot-l7b');
    expect(have.view).toMatchObject({ surface: 'home' });
    const log = frames.find((f) => f.type === 'clientlog') as
      { events: Array<Record<string, unknown>> } | undefined;
    expect(log?.events[0]).toMatchObject({ kind: 'hydrate', boot: 'boot-l7b' });
    expect(log?.events[0].slices).toBeGreaterThan(0);
    expect(typeof log?.events[0].ms).toBe('number');
  });

  test('a different pairing never claims what another pairing persisted', async () => {
    resetVersions();
    const keyA = `l7-pairing-a-${Math.random()}`;
    const keyB = `l7-pairing-b-${Math.random()}`;

    const a = new Connection('ws://never-opened.invalid/ws', { persistKey: keyA });
    const ta = new FakeTransport();
    a.bindTransport(ta);
    ta.receive({
      type: 'hello',
      root: { agents: 9 },
      state: { agents: { agents: { 'a-9': {} }, scratchpad: {} } },
      server: { version: '0.1', commit: 'abc', machine: 'test', boot: 'boot-a' },
    });
    await new Promise((r) => setTimeout(r, 400));
    a.stop();
    resetVersions();

    // A second pairing — a re-pair to a different Mac, or a different
    // phone entirely — reads from its OWN, still-empty database.
    const b = new Connection('ws://never-opened.invalid/ws', { persistKey: keyB });
    await new Promise((r) => setTimeout(r, 150));
    const tb = new FakeTransport();
    b.bindTransport(tb);
    b.stop();

    const have = tb.frames()[0] as { versions: Record<string, number> };
    expect(have.versions.agents).toBeUndefined();
    expect(sliceVersion('agents')).toBe(-1);
  });
});

describe('F8: the phone judges staleness from the age of the last live tick', () => {
  const bind = () => {
    const c = new Connection('ws://never-opened.invalid/ws');
    const t = new FakeTransport();
    c.bindTransport(t);
    t.receive(HELLO);
    return { c, t };
  };

  test('staleSeconds: null until a tick, null within 2 s, whole seconds after', () => {
    expect(staleSeconds(10_000, null)).toBeNull();
    expect(staleSeconds(11_900, 10_000)).toBeNull();
    expect(staleSeconds(12_000, 10_000)).toBeNull();     // the threshold itself
    expect(staleSeconds(14_400, 10_000)).toBe(4);
  });

  test('goes stale after 2 s without a tick, and recovers on the next one', () => {
    vi.useFakeTimers();
    try {
      const { t } = bind();
      t.receive({ type: 'live', behind_s: 0, queued: 0 });
      vi.advanceTimersByTime(1000);
      expect(useLive.getState().staleS).toBeNull();
      vi.advanceTimersByTime(4000);
      expect(useLive.getState().staleS).toBe(5);
      t.receive({ type: 'live', behind_s: 0, queued: 0 });
      expect(useLive.getState().staleS).toBeNull();
      vi.advanceTimersByTime(1000);
      expect(useLive.getState().staleS).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  test('an old backend that never ticks is never stale', () => {
    vi.useFakeTimers();
    try {
      bind();
      vi.advanceTimersByTime(120_000);
      expect(useLive.getState().staleS).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  test('a disconnect clears stale (the badge says reconnecting) and disarms until a new tick', () => {
    vi.useFakeTimers();
    try {
      const { t } = bind();
      t.receive({ type: 'live', behind_s: 0, queued: 0 });
      vi.advanceTimersByTime(5000);
      expect(useLive.getState().staleS).not.toBeNull();
      t.close();
      expect(useLive.getState().conn).toBe('reconnecting');
      expect(useLive.getState().staleS).toBeNull();
      vi.advanceTimersByTime(60_000);
      expect(useLive.getState().staleS).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
