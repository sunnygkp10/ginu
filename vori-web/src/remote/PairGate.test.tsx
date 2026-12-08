/**
 * The entry screen: pins the user-visible contract, not the
 * screen names inside PairGate — a fresh pair never sees the camera before
 * a tap, and a stored credential never needs one at all.
 */
import { StrictMode, useEffect, type ReactNode } from 'react';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';

vi.mock('./connect', () => ({
  tokenFromUrl: vi.fn(() => null),
  storedCredential: vi.fn(() => null),
  pairForConnect: vi.fn(() => new Promise(() => {})), // never resolves in these tests
  clearCredential: vi.fn(),
  insideWindow: vi.fn(() => false),
  isSpentToken: vi.fn(() => false),
  RATE_LIMITED: 'Too many attempts from this network. Wait a minute, then tap Reconnect.',
}));

vi.mock('./uiBundle', () => ({ reloadForBundle: vi.fn(() => false) }));

vi.mock('./rtc', () => ({
  establish: vi.fn(() => new Promise(() => {})),
  holdWakeLock: vi.fn(),
  releaseWakeLock: vi.fn(),
}));

// The ladder itself is reconnect.test.ts's; here it is stubbed, but its
// deps are kept so a test can run ONE attempt by hand — which is how the
// return leg of a drop/return cycle is played without a real peer.
// One begin/stop pair for the whole file, not a fresh one per call: the
// gate builds its driver inside a `useRef(...)` argument, which React
// evaluates on every render (and twice over under StrictMode), so a factory
// that minted new spies would leave the test holding one the component never
// kept. Cleared between tests by `vi.clearAllMocks()`.
type LadderState = { attempt: number; inFlight: boolean; retryAt: number | null };
type LadderDeps = {
  attempt: () => Promise<unknown>;
  onRefused: () => void;
  /** Kept so a test can put the overlay into a WAITING ladder by hand —
   *  which is the only state the "try now" button is drawn in. */
  onState?: (s: LadderState) => void;
};
const ladder = vi.hoisted(() => ({
  deps: null as {
    attempt: () => Promise<unknown>;
    onRefused: () => void;
    onState?: (s: { attempt: number; inFlight: boolean; retryAt: number | null }) => void;
  } | null,
  begin: vi.fn(),
  stop: vi.fn(),
  retryNow: vi.fn(),
}));
vi.mock('./reconnect', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./reconnect')>()),
  createReconnectDriver: (deps: LadderDeps) => {
    ladder.deps = deps;
    return { begin: ladder.begin, stop: ladder.stop, abort: async () => {}, retryNow: ladder.retryNow };
  },
}));

// A real acquisition would call getUserMedia, which jsdom has no answer
// for — irrelevant here, since the grace behaviour lives entirely below
// the mic.
vi.mock('./micHold', () => ({
  ensure: vi.fn(async () => ({ readyState: 'live' }) as unknown as MediaStreamTrack),
  release: vi.fn(),
  track: vi.fn(() => null),
  failure: vi.fn(() => null),
  // A phone by default, which is what the remote client is. The desktop
  // verdict itself is micHold.test.ts's; here it is a switch, so the
  // overlay's ninety-second timer can be driven from either side.
  releasesOnLongFreeze: vi.fn(() => false),
  DESKTOP_MIC_HOLD_MS: 90_000,
}));

// The gate hands a live peer's data channel straight to this; the tests
// below never let a real connection form, so a stub is enough to keep
// `connection.bindTransport` from touching anything real.
vi.mock('../connection/connection', () => ({
  connection: { bindTransport: vi.fn(), act: vi.fn() },
}));

// The two chimes are chime.test.ts's — the synthesis, the rate limit and
// the atomic pair. What matters here is WHEN the gate asks for them.
vi.mock('./chime', () => ({
  dropChime: vi.fn(),
  returnChime: vi.fn(),
  chimeSessionEnded: vi.fn(),
  setMuteBy: vi.fn(),
  nudgeChime: vi.fn(),
}));

// The camera itself is QrScanner.tsx's concern (its own test file covers
// getUserMedia); here only whether the gate ever mounts it matters.
vi.mock('./scanner/LandingScreen', () => ({
  LandingScreen: ({ notice }: { notice: string | null }) => (
    <div data-testid="scanner">scanner open{notice ? ` — ${notice}` : ''}</div>
  ),
}));

import { connection } from '../connection/connection';
import { useLive } from '../store/live';
import { reloadForBundle } from './uiBundle';
import { clearCredential, insideWindow, isSpentToken, pairForConnect, storedCredential, tokenFromUrl } from './connect';
import { chimeSessionEnded, dropChime, returnChime } from './chime';
import * as micHold from './micHold';
import { CHANNEL_REOPEN_MS, FREEZE_GRACE_MS, PairGate } from './PairGate';
import { establish } from './rtc';

// StrictMode, matching main.tsx's real mount: its dev-only double-invoke of
// effects is exactly what caught the auto-advance's first bug (a shared
// unmounted-ref surviving the mount → cleanup → mount rehearsal), so the
// test wrapper has to reproduce it, not a bare render.
function renderGate(child: ReactNode = <div data-testid="app">the app</div>) {
  return render(
    <StrictMode>
      <MemoryRouter>
        <PairGate>{child}</PairGate>
      </MemoryRouter>
    </StrictMode>,
  );
}

/**
 * A child that counts its own mounts — the only way to assert the thing
 * freeze-reconnect.md exists for, because "the app is still on screen" and
 * "the app was never unmounted" look identical from the outside and are not
 * the same fact at all. An unmount and a remount would put the same markup
 * back with every effect re-run, every scroll position gone and an attached
 * shell silently detached.
 */
const mounts = { app: 0 };
function CountingApp() {
  useEffect(() => { mounts.app += 1; }, []);
  return <div data-testid="app">the app</div>;
}

/**
 * Plays the data channel dying, through the very handler the gate handed
 * `bindTransport` — so the test cannot pass by calling something the real
 * `Connection` would never call.
 */
function channelClosed(): void {
  const calls = vi.mocked(connection.bindTransport).mock.calls;
  const opts = calls.at(-1)?.[1] as { onClosed?: () => void } | undefined;
  if (!opts?.onClosed) throw new Error('the gate bound a transport with no close handler');
  opts.onClosed();
}

/**
 * The fresh state arriving over the rebound channel. `Connection` is stubbed
 * in this file, so the one thing the gate reads from it — `conn` going
 * `live` — is driven by hand. Nothing un-holds a frozen picture before this
 * (D3).
 */
async function stateLanded(): Promise<void> {
  await act(async () => { useLive.getState().setConn('live'); });
}

function fakeSession() {
  return {
    channel: {
      binaryType: '',
      onopen: null,
      onmessage: null,
      onclose: null,
      onerror: null,
      readyState: 'open' as RTCDataChannelState,
      send: vi.fn(),
      close: vi.fn(),
    } as unknown as RTCDataChannel,
    // state-sync T8/T11: the unreliable companion channel, and the peer
    // connection itself — the latter so a dead channel can be replaced on
    // a live peer instead of rebuilding ICE.
    ctl: null,
    pc: {
      connectionState: 'connected' as RTCPeerConnectionState,
      createDataChannel: vi.fn(() => ({
        binaryType: '', readyState: 'open' as RTCDataChannelState,
        onopen: null, onmessage: null, onclose: null, onerror: null,
        send: vi.fn(), close: vi.fn(),
      })),
    } as unknown as RTCPeerConnection,
    closePeer: vi.fn(),
    micTrack: vi.fn(() => ({ readyState: 'live' }) as unknown as MediaStreamTrack),
  };
}

// Drives a stored credential straight to `connected`, the way the entry
// screen's own test does, and hands back the peer's `onConnectionState`
// callback plus the session it belongs to so a test can play a drop and
// check what the session was asked to do. The callback is re-read from
// `establish` on every call, so a test that plays a return drives the NEW
// peer's callback rather than the dead one's.
function stubAGoodPairing() {
  vi.mocked(storedCredential).mockReturnValue('a-real-credential');
  vi.mocked(pairForConnect).mockResolvedValue({ ok: true, paired: {} as never });
  const session = fakeSession();
  const peer = { onConnectionState: (_s: RTCPeerConnectionState) => {} };
  vi.mocked(establish).mockImplementation(async (_paired, _mic, _muted, callbacks) => {
    peer.onConnectionState = callbacks.onConnectionState;
    return { ok: true, session };
  });
  return {
    onConnectionState: (s: RTCPeerConnectionState) => peer.onConnectionState(s),
    session,
  };
}

async function reachConnected(child?: ReactNode) {
  const live = stubAGoodPairing();
  vi.useFakeTimers();
  renderGate(child);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); }); // past the entry beat
  expect(screen.getByTestId('app')).toBeInTheDocument();
  return live;
}

/**
 * The same journey to `connected` on REAL timers, for the tests that tap
 * things: `userEvent` schedules its own work and deadlocks against vitest's
 * fake clock. The entry beat is 400 ms here (no `--dur-arrive` in a test
 * DOM), so `findByTestId` simply waits it out.
 */
async function reachLive(child?: ReactNode) {
  const live = stubAGoodPairing();
  renderGate(child);
  await screen.findByTestId('app');
  return live;
}

describe('PairGate — the entry screen', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('a fresh pair (no stored credential) never opens the scanner before the tap', async () => {
    vi.mocked(storedCredential).mockReturnValue(null);
    renderGate();

    expect(screen.getByRole('button', { name: 'Connect' })).toBeInTheDocument();
    expect(screen.queryByTestId('scanner')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));

    expect(screen.getByTestId('scanner')).toBeInTheDocument();
  });

  test('a stored credential reaches reconnecting on its own, with no tap', async () => {
    vi.mocked(storedCredential).mockReturnValue('a-real-credential');
    vi.useFakeTimers();
    renderGate();

    // The brand screen shows first — the beat has not elapsed yet — and
    // nothing has been asked of the server.
    expect(screen.getByRole('button', { name: 'Connect' })).toBeInTheDocument();
    expect(pairForConnect).not.toHaveBeenCalled();

    // Past the auto-advance beat, with no interaction at all.
    await vi.advanceTimersByTimeAsync(1000);

    expect(pairForConnect).toHaveBeenCalled();
    expect(screen.queryByTestId('scanner')).not.toBeInTheDocument();
  });

  test('tapping Connect on a stored credential skips the wait', async () => {
    vi.mocked(storedCredential).mockReturnValue('a-real-credential');
    renderGate();

    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));

    expect(pairForConnect).toHaveBeenCalled();
    expect(screen.queryByTestId('scanner')).not.toBeInTheDocument();
  });
});

describe('PairGate — the passcode form (task A, the other half)', () => {
  // Its own block so the token mock is torn down here and nowhere else:
  // `tokenFromUrl` is read on every render, so a value left set would put
  // every later test in this file on the `home` screen. `clearAllMocks`
  // resets calls, not implementations.
  afterEach(() => {
    vi.mocked(tokenFromUrl).mockReturnValue(null);
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('offers the same escape the disconnected screen does', async () => {
    // `home` is reached with a token in the URL — a QR whose passcode
    // nobody has to hand — or after a refusal that did not route to
    // `disconnected`. Before this, the only affordance was a Connect that
    // repeats the call that just failed. The escape is unconditional, not
    // something an error has to earn.
    vi.mocked(tokenFromUrl).mockReturnValue('a-token');
    renderGate();

    expect(screen.getByRole('button', { name: 'Connect' })).toBeInTheDocument();
    const scanAgain = screen.getByRole('button', { name: 'Scan a new code' });
    expect(scanAgain).toBeInTheDocument();

    await userEvent.click(scanAgain);

    expect(clearCredential).toHaveBeenCalled();
    expect(screen.getByTestId('scanner')).toBeInTheDocument();
  });

  test('manual pairing keeps the connect control mounted with pending feedback', async () => {
    vi.mocked(tokenFromUrl).mockReturnValue('a-token');
    vi.mocked(storedCredential).mockReturnValue(null);
    vi.mocked(pairForConnect).mockImplementationOnce(() => new Promise(() => {}));
    renderGate();
    const connect = screen.getByRole('button', { name: 'Connect' });
    await act(async () => { fireEvent.submit(connect.closest('form')!); });
    expect(pairForConnect).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Connect' })).toBe(connect);
    expect(connect).toHaveAttribute('aria-busy', 'true');
    expect(connect).toBeDisabled();
  });
});

describe('PairGate — the disconnected grace (design §3.2)', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('disconnected → connected inside the grace leaves no trace', async () => {
    const { onConnectionState, session } = await reachConnected();

    onConnectionState('disconnected');
    await vi.advanceTimersByTimeAsync(FREEZE_GRACE_MS - 100);
    onConnectionState('connected');
    await vi.advanceTimersByTimeAsync(FREEZE_GRACE_MS);

    // No commit: the peer was never closed and the app never left screen.
    expect(session.closePeer).not.toHaveBeenCalled();
    expect(screen.getByTestId('app')).toBeInTheDocument();
    // And the picture, which DID hold on the way past (§3.2), has let go
    // again — nobody was told anything.
    expect(screen.queryByText('RECONNECTING')).not.toBeInTheDocument();
  });

  test('disconnected past the grace commits: the rebuild starts', async () => {
    const { onConnectionState, session } = await reachConnected();

    onConnectionState('disconnected');
    await vi.advanceTimersByTimeAsync(FREEZE_GRACE_MS + 100);

    expect(session.closePeer).toHaveBeenCalledTimes(1);
    // The peer is gone and the app is not: it is held, under the overlay.
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });

  test('failed skips the grace entirely', async () => {
    const { onConnectionState, session } = await reachConnected();

    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    expect(session.closePeer).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('app')).toBeInTheDocument();
  });

  test('the picture holds the INSTANT disconnected arrives, before any rebuild', async () => {
    const { onConnectionState, session } = await reachConnected();

    onConnectionState('disconnected');
    await vi.advanceTimersByTimeAsync(0);

    // Held on screen already — the screen is never a second ahead of the
    // truth in the direction of looking alive (§3.2) …
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
    // … while underneath, nothing has been given up on yet.
    expect(session.closePeer).not.toHaveBeenCalled();
  });
});

describe('PairGate — the freeze (design §3.1)', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  /**
   * THE REGRESSION GUARD FOR THE WHOLE FREEZE-RECONNECT DESIGN.
   *
   * If this test ever fails, the defect the note was written for is back: a
   * dropped remote connection tore the session down, unmounted the app,
   * swapped in a reconnect screen and rebuilt everything from scratch — in a
   * car, with the microphone released for the two-odd seconds of the rebuild
   * and the radio taking it. Every other test here checks a detail of the
   * freeze; this one checks that there is a freeze at all.
   *
   * It counts the child's OWN mounts rather than looking for its markup on
   * screen, because a teardown-and-remount puts the same markup back and is
   * indistinguishable from the outside.
   *
   * Do not relax this to "the app is still in the document". Do not delete
   * it because a refactor made it inconvenient — a refactor that makes this
   * inconvenient is the refactor this is here to catch.
   */
  test('THE REGRESSION GUARD: a drop and a return never unmount the app', async () => {
    mounts.app = 0;
    const { onConnectionState, session } = await reachConnected(<CountingApp />);
    const mountedOnce = mounts.app;
    expect(mountedOnce).toBeGreaterThan(0);

    // The drop.
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    expect(session.closePeer).toHaveBeenCalledTimes(1);   // the peer went
    expect(mounts.app).toBe(mountedOnce);                 // the app did not
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();

    // The return: one ladder attempt, run by hand where the real driver
    // would have run it, and then the fresh state landing — which is what
    // the picture actually waits for (D3), not the channel opening.
    await ladder.deps!.attempt();
    await stateLanded();
    await vi.advanceTimersByTimeAsync(1000);

    expect(mounts.app).toBe(mountedOnce);
    expect(screen.queryByText('RECONNECTING')).not.toBeInTheDocument();
    expect(screen.getByTestId('app')).toBeInTheDocument();
  });

  test('a drop with the mic already ended still starts the ladder', async () => {
    // The case the deleted `micHeld` signal used to end a session on: the
    // car radio (or a phone call) has the microphone at the moment the peer
    // dies. That is a reason to keep asking for it back, never a reason to
    // stop trying to reconnect.
    const { onConnectionState, session } = await reachConnected();
    session.micTrack.mockReturnValue({ readyState: 'ended' } as unknown as MediaStreamTrack);

    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    expect(ladder.begin).toHaveBeenCalledTimes(1);
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });

  test('twenty consecutive failures still leave a twenty-first to make', async () => {
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    // Every attempt from here fails to build a peer at all — the tunnel
    // case. There is no attempt count at which this turns into an ending.
    vi.mocked(establish).mockResolvedValue({ ok: false, reason: 'failed' });
    const outcomes: unknown[] = [];
    for (let i = 0; i < 21; i++) outcomes.push(await ladder.deps!.attempt());

    expect(outcomes).toEqual(Array(21).fill('failed'));
    // Still held, still the app, and nobody has been sent to a screen that
    // says this is over.
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument();
  });

  test('a wait the user is watching can be collapsed with one tap', async () => {
    // The held picture used to offer exactly one control, and
    // it ended the session. So somebody who had walked out of the lift and
    // KNEW the network was back had two choices: watch up to thirty
    // seconds of countdown, or throw the session away. The button is the
    // third, and it is wired straight to the ladder.
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    // The ladder reports a rung being waited out — 26s still to run.
    act(() => {
      ladder.deps!.onState?.({ attempt: 3, inFlight: false, retryAt: Date.now() + 26_000 });
    });
    expect(screen.getByText('attempt 4 in 26s')).toBeInTheDocument();

    // Counted from before the tap: reaching `connected` stands the
    // previous ladder down, so a bare "never called" would be asserting
    // the journey here rather than the tap.
    const stops = ladder.stop.mock.calls.length;

    // `fireEvent`, not `userEvent`: this describe runs on fake timers
    // (`reachConnected`), and userEvent's pointer sequence waits on real
    // ones. The tap itself is a plain click either way.
    fireEvent.click(screen.getByRole('button', { name: 'Try now' }));
    expect(ladder.retryNow).toHaveBeenCalledTimes(1);
    // And it hurries the ladder rather than ending anything: the app is
    // still mounted underneath, the picture is still held, and nothing
    // stood the ladder down.
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
    expect(ladder.stop.mock.calls).toHaveLength(stops);
  });

  test('no tap to offer while an attempt is already in the air', async () => {
    // `retryNow()` is a no-op against a running attempt, so drawing the
    // button there would be a live control on a screen where everything
    // else is inert that nonetheless did nothing.
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    act(() => {
      ladder.deps!.onState?.({ attempt: 3, inFlight: true, retryAt: null });
    });
    expect(screen.getByText('attempt 4 — trying now')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Try now' })).not.toBeInTheDocument();
  });

  /**
   * What B3 used to do here, and why it stopped (state-sync T11).
   *
   * The case ICE cannot see: the peer connection is up and the channel on
   * it is dead — which is what `Connection.startPing` produces when pongs
   * go missing. B3 treated it as a drop, which meant `closePeer()`: ICE,
   * the TURN allocation and both audio tracks, then ~37 s of rebuilding.
   * And the close was usually self-inflicted — the pongs were behind a
   * megabyte of state in SCTP's outbound queue.
   *
   * DCEP replaces a channel on a live association with no renegotiation,
   * so that is what happens first now. The peer is untouched; nothing
   * freezes; nothing chimes.
   */
  test('a dead channel on a live peer is replaced, not dropped', async () => {
    const { session } = await reachConnected();

    channelClosed();
    await vi.advanceTimersByTimeAsync(0);

    expect(session.pc.createDataChannel).toHaveBeenCalledWith('vori');
    expect(session.pc.createDataChannel).toHaveBeenCalledWith(
      'vori-ctl', { ordered: false, maxRetransmits: 0 });
    expect(vi.mocked(connection.bindTransport).mock.calls.at(-1)?.[1])
      .toMatchObject({ fresh: false });
    expect(ladder.begin).not.toHaveBeenCalled();
    expect(session.closePeer).not.toHaveBeenCalled();
    expect(screen.queryByText('RECONNECTING')).not.toBeInTheDocument();

    // …and the replacement opening is the end of it: the deadline passes
    // with nothing to commit.
    await vi.advanceTimersByTimeAsync(CHANNEL_REOPEN_MS + 100);
    expect(ladder.begin).not.toHaveBeenCalled();
    expect(session.closePeer).not.toHaveBeenCalled();
  });

  /**
   * state-sync T13 (f53aa308): every channel today is opened by the phone —
   * the Mac only ever closes one and waits out T11's reopen above. This is
   * the other half of that finding: a channel the Mac DID open must not be
   * silently lost. Nothing in this app exercises that today
   * (`reopen_bulk_channel` deliberately still doesn't call `createDataChannel`
   * on its side), so this proves the receiving end of a path nothing yet
   * walks — through `pc.ondatachannel`, the exact same `bindTransport` call
   * a phone-opened channel gets, and a message actually carried across it.
   */
  test('a channel the Mac opens is received and routed like a phone-opened one', async () => {
    const { session } = await reachConnected();
    const before = vi.mocked(connection.bindTransport).mock.calls.length;

    const ondatachannel = session.pc.ondatachannel;
    expect(ondatachannel).toBeTruthy();

    const incoming = {
      label: 'vori',
      binaryType: '',
      onopen: null, onmessage: null, onclose: null, onerror: null,
      readyState: 'open' as RTCDataChannelState,
      send: vi.fn(),
      close: vi.fn(),
    } as unknown as RTCDataChannel;
    ondatachannel!.call(session.pc, { channel: incoming } as RTCDataChannelEvent);

    const calls = vi.mocked(connection.bindTransport).mock.calls;
    expect(calls.length).toBe(before + 1);

    // Not just bound — a message sent on the Mac-opened channel has to
    // actually reach the same place a phone-opened one's does.
    const [transport] = calls.at(-1)!;
    const received: unknown[] = [];
    transport.onmessage = (ev: MessageEvent) => received.push(ev.data);
    (incoming.onmessage as ((ev: MessageEvent) => void) | null)?.(
      { data: 'hello-from-the-mac' } as MessageEvent);
    expect(received).toEqual(['hello-from-the-mac']);
  });

  test('a replacement that never opens is a drop, on the old path', async () => {
    const { session } = await reachConnected();
    // The channel comes back `connecting` and stays there — a pc that is
    // nominally connected but carrying nothing.
    vi.mocked(session.pc.createDataChannel).mockReturnValue({
      binaryType: '', readyState: 'connecting' as RTCDataChannelState,
      onopen: null, onmessage: null, onclose: null, onerror: null,
      send: vi.fn(), close: vi.fn(),
    } as unknown as RTCDataChannel);

    channelClosed();
    await vi.advanceTimersByTimeAsync(0);
    expect(ladder.begin).not.toHaveBeenCalled();   // still hoping

    await vi.advanceTimersByTimeAsync(CHANNEL_REOPEN_MS + 100);
    expect(ladder.begin).toHaveBeenCalledTimes(1);
    expect(session.closePeer).toHaveBeenCalledTimes(1);
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });

  test('a dead channel on a peer ICE has given up on is a drop at once', async () => {
    const { session } = await reachConnected();
    Object.defineProperty(session.pc, 'connectionState', { value: 'failed' });

    channelClosed();
    await vi.advanceTimersByTimeAsync(0);

    expect(session.pc.createDataChannel).not.toHaveBeenCalled();
    expect(ladder.begin).toHaveBeenCalledTimes(1);
    expect(session.closePeer).toHaveBeenCalledTimes(1);

    // A second close event off the same dead channel changes nothing.
    channelClosed();
    await vi.advanceTimersByTimeAsync(0);
    expect(ladder.begin).toHaveBeenCalledTimes(1);
  });

  test('a channel close caused by our OWN closePeer starts no second ladder', async () => {
    const { onConnectionState, session } = await reachConnected();
    // What a real teardown does: closing the peer takes the data channel
    // with it, and `Connection` reports that close like any other.
    session.closePeer.mockImplementation(() => { channelClosed(); });

    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    expect(session.closePeer).toHaveBeenCalledTimes(1);
    expect(ladder.begin).toHaveBeenCalledTimes(1); // one drop, one ladder
  });

  test('the elapsed count ticks once a second and stops on unfreeze', async () => {
    const { onConnectionState } = await reachConnected();

    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    expect(screen.getByText('0:00')).toBeInTheDocument();

    await vi.advanceTimersByTimeAsync(1000);
    expect(screen.getByText('0:01')).toBeInTheDocument();
    await vi.advanceTimersByTimeAsync(2000);
    expect(screen.getByText('0:03')).toBeInTheDocument();

    // Back, and the count stops with the freeze rather than running on
    // under an overlay that is only fading out.
    await ladder.deps!.attempt();
    await stateLanded();
    await vi.advanceTimersByTimeAsync(5000);
    expect(screen.queryByText('0:08')).not.toBeInTheDocument();
  });
});

/**
 * Coming back (§4.6, D3). The channel opening is not the session being
 * back: until the snapshot lands, the app under the overlay is still
 * painting the state it had before the drop, and letting go of the picture
 * there would put a live-looking screen over a stale one — the very thing
 * the freeze exists to prevent, one layer in.
 */
describe('PairGate — the picture un-holds on live, not on channel-open', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('the overlay is still up at syncing, and clears on live', async () => {
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    // The ladder gets a peer back and binds the channel …
    await ladder.deps!.attempt();
    await act(async () => { useLive.getState().setConn('syncing'); });
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();

    // … and the picture holds until the state itself is back. The extra
    // second is the overlay's own exit fade: it outlives the freeze by
    // exactly that much, on purpose.
    await act(async () => { useLive.getState().setConn('live'); });
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.queryByText('RECONNECTING')).not.toBeInTheDocument();
    expect(screen.getByTestId('app')).toBeInTheDocument();
  });

  /**
   * THE LOCKOUT — the PairGate half.
   * The phone stopped sending offers and sent none again until it was
   * force-quit. The Mac kept answering an empty room until the session
   * expired. The app was in the foreground the whole time, so it was never iOS
   *
   * The mechanism, in two halves that need each other: `establish()`
   * reported success at the answer, so the ladder stopped; and the peer it
   * had reported success for then failed sixty seconds later onto a gate
   * that was still `frozen` awaiting its snapshot — which the old
   * `liveSession()` read as "already committed, this is a late echo" and
   * discarded. Nothing was left that could try again.
   * Stated the way the user would: when the connection I just got back dies
   * again, the phone has to keep trying. It must never need a force-quit.
   */
  test('a peer that dies before the snapshot lands still starts the ladder', async () => {
    const { onConnectionState } = await reachConnected();

    onConnectionState('failed');                    // the first drop
    await vi.advanceTimersByTimeAsync(0);
    expect(ladder.begin).toHaveBeenCalledTimes(1);

    // The ladder gets a peer back. The picture stays held — the snapshot
    // has not arrived, so there is deliberately no `live` here (D3).
    await ladder.deps!.attempt();
    await act(async () => { useLive.getState().setConn('syncing'); });
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();

    // And THAT peer dies too, in the window before the state came back.
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);

    expect(ladder.begin).toHaveBeenCalledTimes(2);
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });

  /**
   * The inverse of what this test used to assert, and the reason is
   * state-sync T6. D1 made a rebind claim nothing, because a patch made
   * no statement about what it had been computed from and so a relay
   * bookkeeping error across a gap would have been tolerated in silence.
   * A patch now carries `from`: a claim that turns out to be wrong is
   * detected and repaired with one `sync` for one slice, and the 1.45 MB
   * the old belt cost every single reconnect was — measured over 125
   * same-boot claims — buying a median of zero missed `agents` versions.
   */
  test('a rebind claims the versions it holds, on every path', async () => {
    const { onConnectionState } = await reachConnected();
    expect(vi.mocked(connection.bindTransport).mock.calls[0]?.[1])
      .toMatchObject({ fresh: false });

    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    await ladder.deps!.attempt();

    expect(vi.mocked(connection.bindTransport).mock.calls.at(-1)?.[1])
      .toMatchObject({ fresh: false });
  });

  test('a healed blip inside the grace never waits for a sync', async () => {
    // Nothing was rebuilt, so there is no fresh state to wait for: the
    // state layer was live the whole time and the picture simply lets go.
    const { onConnectionState } = await reachConnected();
    await act(async () => { useLive.getState().setConn('live'); });

    onConnectionState('disconnected');
    await vi.advanceTimersByTimeAsync(0);
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();

    onConnectionState('connected');
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(screen.queryByText('RECONNECTING')).not.toBeInTheDocument();
  });
});

/**
 * The ladder has exactly two ways out and neither is a clock (§4.5): the user
 * ends it, or the server refuses a rejoin after this phone's window has
 * run out. Everything here is about the second one — the only bounded
 * ending in a design that otherwise retries forever.
 */
describe('PairGate — the two endings that are not timeouts (design §4.5)', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  /** A drop, then one ladder attempt against the refusal under test. */
  async function attemptAfterDrop(refusal: {
    refusal: string; unreachable?: boolean; local?: boolean; exhausted?: boolean;
  }): Promise<unknown> {
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    vi.mocked(pairForConnect).mockResolvedValue({ ok: false, ...refusal });
    return ladder.deps!.attempt();
  }

  const DEAD = { refusal: 'This link is no longer valid.' };

  test('a definite refusal INSIDE the window keeps retrying, holding the picture', async () => {
    vi.mocked(insideWindow).mockReturnValue(true);

    // 'failed', not 'refused': the driver stops on a refusal, and this is
    // the server disagreeing with a Mac that is still holding the session.
    expect(await attemptAfterDrop(DEAD)).toBe('failed');
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });

  test('a definite refusal OUTSIDE the window ends it, and says ended', async () => {
    vi.mocked(insideWindow).mockReturnValue(false);

    expect(await attemptAfterDrop(DEAD)).toBe('refused');

    // The driver stops itself on a refusal and reports it; this is what the
    // gate does when it does.
    await act(async () => { ladder.deps!.onRefused(); });

    expect(screen.getByText('Session ended')).toBeInTheDocument();
    expect(screen.getByText(/That session has ended/)).toBeInTheDocument();
    expect(micHold.release).toHaveBeenCalled();
  });

  test('exhausted (task B) ends it even INSIDE the window, straight to the scanner', async () => {
    // The whole point of the counter: a window that still says hours left
    // must not keep the ladder retrying forever against a credential
    // connect.ts has already thrown away.
    vi.mocked(insideWindow).mockReturnValue(true);

    expect(await attemptAfterDrop({ ...DEAD, exhausted: true })).toBe('refused');

    await act(async () => { ladder.deps!.onRefused(); });

    // Not the disconnected screen's dead end — straight to the camera,
    // with wording that names the likely cause.
    expect(screen.queryByText('Session ended')).not.toBeInTheDocument();
    expect(screen.getByTestId('scanner')).toBeInTheDocument();
    expect(screen.getByText(/connection to your computer was reset/)).toBeInTheDocument();
  });

  test('a refusal at the OFFER stage ends it outside the window too', async () => {
    // The server can say no after the pairing succeeded — the offer POST is
    // a second door onto the same fact. Outside the window it is the same
    // ending; inside it, the same patience.
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    vi.mocked(establish).mockResolvedValue({
      ok: false, reason: 'refused', refusal: 'This link is no longer valid.',
    });

    vi.mocked(insideWindow).mockReturnValue(true);
    expect(await ladder.deps!.attempt()).toBe('failed');

    vi.mocked(insideWindow).mockReturnValue(false);
    expect(await ladder.deps!.attempt()).toBe('refused');
  });

  test('unreachable never ends it — inside the window or outside it', async () => {
    // The tunnel. The server said nothing about any session, because it was
    // never reached; that is what the retrying is for.
    for (const inside of [true, false]) {
      vi.mocked(insideWindow).mockReturnValue(inside);
      expect(await attemptAfterDrop({ refusal: 'offline', unreachable: true })).toBe('failed');
      cleanup();
      vi.clearAllMocks();
    }
  });

  test('task A: disconnected always offers a second way out, beside Reconnect', async () => {
    // Real timers, not attemptAfterDrop's fake ones: userEvent below
    // schedules its own work and deadlocks against vitest's fake clock
    // (reachLive's own comment explains why it exists).
    vi.mocked(insideWindow).mockReturnValue(false);
    const { onConnectionState } = await reachLive();
    act(() => onConnectionState('failed'));
    vi.mocked(pairForConnect).mockResolvedValue({ ok: false, ...DEAD });
    expect(await ladder.deps!.attempt()).toBe('refused');
    await act(async () => { ladder.deps!.onRefused(); });

    // Landed on the dead end this task exists to remove — both buttons
    // must be there, Reconnect first (still primary).
    expect(screen.getByRole('button', { name: 'Reconnect' })).toBeInTheDocument();
    const scanAgain = screen.getByRole('button', { name: 'Scan a new code' });
    expect(scanAgain).toBeInTheDocument();

    await userEvent.click(scanAgain);

    expect(clearCredential).toHaveBeenCalled();
    expect(screen.getByTestId('scanner')).toBeInTheDocument();
  });

  test('a mic denied mid-freeze holds the picture instead of asking for a passcode', async () => {
    // The desktop mic release (F1), or the car radio holding the device: a
    // freeze must not become the passcode form because one attempt could
    // not open a microphone.
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    vi.mocked(micHold.ensure).mockResolvedValue(null);
    const outcome = await ladder.deps!.attempt();
    // Restored before the assertions, so a failure here cannot leave the
    // next test running without a microphone.
    vi.mocked(micHold.ensure).mockResolvedValue({ readyState: 'live' } as unknown as MediaStreamTrack);

    expect(outcome).toBe('failed');
    expect(screen.getByTestId('app')).toBeInTheDocument();
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });
});

/**
 * Frozen means inert (§4.6, C4). A held picture that can still be tapped is
 * a picture that lies: the tap either does nothing visible or quietly queues
 * an act against a session that cannot hear it.
 */
describe('PairGate — the frozen app is inert', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  function TappableApp({ onTap }: { onTap: () => void }) {
    return (
      <div data-testid="app">
        <button type="button" onClick={onTap}>tap me</button>
      </div>
    );
  }

  /** The wrapper the gate puts around the app — found through the child, so
   *  the test never assumes where in the tree it is. */
  function appWrapper(): HTMLElement {
    const el = screen.getByTestId('app').parentElement;
    if (!el) throw new Error('the app has no wrapper to make inert');
    return el;
  }

  test('a tap on the app while frozen reaches nothing', async () => {
    const onTap = vi.fn();
    const { onConnectionState } = await reachLive(<TappableApp onTap={onTap} />);
    const user = userEvent.setup();

    // Live first: the same tap works, so what follows is the freeze doing
    // it rather than the fixture never having worked.
    await user.click(screen.getByText('tap me'));
    expect(onTap).toHaveBeenCalledTimes(1);
    expect(appWrapper()).not.toHaveAttribute('inert');

    act(() => onConnectionState('failed'));

    // `inert` is what a browser acts on — no taps, no focus, no typing, for
    // the whole subtree — and neither happy-dom nor jsdom implements it, so
    // it is asserted as the attribute it is. `pointer-events: none` is the
    // half user-event can actually enforce, and it does.
    expect(appWrapper()).toHaveAttribute('inert');
    expect(appWrapper().style.pointerEvents).toBe('none');
    await expect(user.click(screen.getByText('tap me'))).rejects.toThrow(/pointer-events/i);
    expect(onTap).toHaveBeenCalledTimes(1);
  });

  test('End session on the overlay works while everything else is dead', async () => {
    const { onConnectionState } = await reachLive();
    const user = userEvent.setup();

    act(() => onConnectionState('failed'));

    await user.click(screen.getByRole('button', { name: 'End session' }));
    // asks first: nothing ends until `confirm` is typed
    expect(connection.act).not.toHaveBeenCalledWith('remote_disconnect', {}, expect.any(Function));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(connection.act).not.toHaveBeenCalledWith('remote_disconnect', {}, expect.any(Function));
    await user.click(screen.getByRole('button', { name: 'End session' }));
    await user.type(screen.getByRole('textbox'), 'confirm');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Disconnect' }));

    expect(connection.act).toHaveBeenCalledWith('remote_disconnect', {}, expect.any(Function));
    expect(screen.getByText('Session ended')).toBeInTheDocument();
  });

  test('unfreezing gives the app back', async () => {
    const { onConnectionState } = await reachConnected();

    onConnectionState('disconnected');
    await vi.advanceTimersByTimeAsync(0);
    expect(appWrapper()).toHaveAttribute('inert');

    onConnectionState('connected');
    await vi.advanceTimersByTimeAsync(0);
    expect(appWrapper()).not.toHaveAttribute('inert');
    expect(appWrapper().style.pointerEvents).toBe('');
  });
});

/**
 * The two chimes (§4.7, E3). They are the only sounds Ginu makes anywhere,
 * and they earn that by being rare and by meaning exactly one thing each:
 * falling when the picture is held for real, rising when it lets go.
 */
describe('PairGate — the drop and return chimes', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('a blip that heals inside the grace is silent', async () => {
    const { onConnectionState } = await reachConnected();

    onConnectionState('disconnected');
    await act(async () => { await vi.advanceTimersByTimeAsync(FREEZE_GRACE_MS - 100); });
    onConnectionState('connected');
    await act(async () => { await vi.advanceTimersByTimeAsync(FREEZE_GRACE_MS); });

    // The picture held and let go again; nothing was ever announced.
    expect(dropChime).not.toHaveBeenCalled();
    expect(returnChime).not.toHaveBeenCalled();
  });

  test('a real drop and return chime exactly twice, in that order', async () => {
    const { onConnectionState } = await reachConnected();

    onConnectionState('failed');
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(dropChime).toHaveBeenCalledTimes(1);
    expect(returnChime).not.toHaveBeenCalled(); // not at the drop

    await ladder.deps!.attempt();
    // The channel is open here, and that is NOT the moment: the rising tone
    // is a promise the screen cannot keep until the state is back.
    expect(returnChime).not.toHaveBeenCalled();

    await stateLanded();
    expect(returnChime).toHaveBeenCalledTimes(1);
    expect(dropChime).toHaveBeenCalledTimes(1);
  });

  test('ending it yourself chimes nothing', async () => {
    const { onConnectionState } = await reachLive();
    const user = userEvent.setup();
    act(() => onConnectionState('failed'));
    vi.mocked(dropChime).mockClear();

    await user.click(screen.getByRole('button', { name: 'End session' }));
    await user.type(screen.getByRole('textbox'), 'confirm');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Disconnect' }));

    expect(dropChime).not.toHaveBeenCalled();
    expect(returnChime).not.toHaveBeenCalled();
    // …and the pair the drop left outstanding is cleared, so the next
    // session cannot open with a rising tone belonging to this one.
    expect(chimeSessionEnded).toHaveBeenCalled();
  });
});

/**
 * The desktop mic hold (§4.3, F1). The platform verdict is micHold's own —
 * asserted there against stubbed pointer queries — and what is asserted
 * here is the only thing a person sees of it: on a phone the microphone is
 * never taken away by a clock, and on a desktop tab it goes back after
 * ninety seconds with a way to take it again.
 */
describe('PairGate — the microphone through a long freeze', () => {
  afterEach(() => {
    vi.mocked(micHold.releasesOnLongFreeze).mockReturnValue(false);
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('a phone holds it for as long as the freeze lasts', async () => {
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    vi.mocked(micHold.release).mockClear();

    // Half an hour in a tunnel, and nothing has taken the microphone.
    await act(async () => { await vi.advanceTimersByTimeAsync(30 * 60_000); });

    expect(micHold.release).not.toHaveBeenCalled();
    expect(screen.getByText(/the mic is still yours/)).toBeInTheDocument();
  });

  test('a desktop tab gives it back at ninety seconds, and offers it back', async () => {
    vi.mocked(micHold.releasesOnLongFreeze).mockReturnValue(true);
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    vi.mocked(micHold.release).mockClear();

    // A minute in: an ordinary drop is long over, and the mic never moved.
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(micHold.release).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    expect(micHold.release).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/microphone was released/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Take the microphone back' })).toBeInTheDocument();
    // The ladder is untouched by any of this — F1 moves the mic and
    // nothing else.
    expect(screen.getByText('RECONNECTING')).toBeInTheDocument();
  });
});

describe('PairGate — the native-host handoff (remote-android bug, 2026-09-26)', () => {
  // `isNativeIOSShell()` reads `'__voriNative' in window` — the same bridge
  // marker NativeMicScript.swift and PageBridge.kt's prelude both install —
  // so a test stands in for either native shell by setting it directly,
  // exactly as AccountRow.test.tsx already does for this same predicate.
  function enterNativeShell() {
    const postMessage = vi.fn();
    (window as unknown as { __voriNative: unknown }).__voriNative = {};
    (window as unknown as { webkit: unknown }).webkit = {
      messageHandlers: { voriNative: { postMessage } },
    };
    return postMessage;
  }

  afterEach(() => {
    delete (window as unknown as { __voriNative?: unknown }).__voriNative;
    delete (window as unknown as { webkit?: unknown }).webkit;
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  test('never mounts its own scanner inside a native shell', async () => {
    const postMessage = enterNativeShell();
    vi.mocked(storedCredential).mockReturnValue(null);
    renderGate();

    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));

    // The black box this bug report is about: no scanner, ever, in here.
    expect(screen.queryByTestId('scanner')).not.toBeInTheDocument();
    expect(postMessage).toHaveBeenCalledWith({ type: 'needsrescan' });
  });

  test('a browser with no native bridge is untouched', async () => {
    vi.mocked(storedCredential).mockReturnValue(null);
    renderGate();

    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));

    expect(screen.getByTestId('scanner')).toBeInTheDocument();
  });

  test('the "Scan a new code" escape hands off to native too', async () => {
    const postMessage = enterNativeShell();
    vi.mocked(tokenFromUrl).mockReturnValue('a-token');
    renderGate();

    await userEvent.click(screen.getByRole('button', { name: 'Scan a new code' }));

    expect(clearCredential).toHaveBeenCalled();
    expect(screen.queryByTestId('scanner')).not.toBeInTheDocument();
    expect(postMessage).toHaveBeenCalledWith({ type: 'needsrescan' });
    vi.mocked(tokenFromUrl).mockReturnValue(null);
  });
});

describe('PairGate — the microphone, said plainly (pairoffer fix)', () => {
  afterEach(() => {
    vi.mocked(tokenFromUrl).mockReturnValue(null);
    vi.mocked(storedCredential).mockReturnValue(null);
    vi.mocked(isSpentToken).mockReturnValue(false);
    vi.mocked(micHold.ensure).mockResolvedValue({ readyState: 'live' } as unknown as MediaStreamTrack);
    vi.mocked(micHold.failure).mockReturnValue(null);
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  async function tapConnectWithMic(failure: 'refused' | 'unavailable' | 'busy') {
    vi.mocked(tokenFromUrl).mockReturnValue('a-token');
    vi.mocked(micHold.ensure).mockResolvedValue(null);
    vi.mocked(micHold.failure).mockReturnValue(failure);
    renderGate();
    const connect = screen.getByRole('button', { name: 'Connect' });
    await act(async () => { fireEvent.submit(connect.closest('form')!); });
  }

  test('one plain line says why the mic is needed, before any tap', () => {
    vi.mocked(tokenFromUrl).mockReturnValue('a-token');
    renderGate();
    expect(screen.getByText(/needs your microphone so you can talk to your computer/)).toBeInTheDocument();
  });

  test('refused: names iPhone Safari and Android Chrome, stays off Connect-silently', async () => {
    await tapConnectWithMic('refused');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/blocked/);
    expect(alert.textContent).toMatch(/iPhone Safari/);
    expect(alert.textContent).toMatch(/Android Chrome/);
  });

  test('unavailable: says to open it in Safari or Chrome, not how to allow it', async () => {
    await tapConnectWithMic('unavailable');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/Open the link in Safari/);
    expect(alert.textContent).not.toMatch(/blocked/);
  });

  test('busy: says another app has the microphone', async () => {
    await tapConnectWithMic('busy');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/Another app is using the microphone/);
  });

  test('the mic is asked for BEFORE the pair, so a refusal never spends the token', async () => {
    await tapConnectWithMic('refused');
    await screen.findByRole('alert');
    expect(pairForConnect).not.toHaveBeenCalled();
  });

  test('a spent token with a stored credential asks for no passcode', () => {
    vi.mocked(tokenFromUrl).mockReturnValue('spent');
    vi.mocked(storedCredential).mockReturnValue('cred');
    vi.mocked(isSpentToken).mockReturnValue(true);
    renderGate();
    expect(screen.getByRole('button', { name: 'Connect' })).toBeEnabled();
    expect(screen.getByText(/saved pairing/)).toBeInTheDocument();
  });
});

describe('PairGate — 429 ends the retry loops', () => {
  afterEach(() => {
    vi.mocked(storedCredential).mockReturnValue(null);
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  const LIMITED = { ok: false as const, refusal: 'Too many attempts from this network. Wait a minute, then tap Reconnect.', rateLimited: true };

  test('the ladder refuses on 429 even inside the window, and says wait, not ended', async () => {
    vi.mocked(insideWindow).mockReturnValue(true);
    const { onConnectionState } = await reachConnected();
    onConnectionState('failed');
    await vi.advanceTimersByTimeAsync(0);
    vi.mocked(pairForConnect).mockResolvedValue(LIMITED);

    expect(await ladder.deps!.attempt()).toBe('refused');
    vi.mocked(micHold.release).mockClear();
    await act(async () => { ladder.deps!.onRefused(); });

    expect(screen.getByText(/Wait a minute/)).toBeInTheDocument();
    expect(screen.queryByText('Session ended')).not.toBeInTheDocument();
    expect(micHold.release).toHaveBeenCalled();
  });

  test('the cold open stops after one 429 instead of looping', async () => {
    vi.mocked(storedCredential).mockReturnValue('a-real-credential');
    vi.mocked(insideWindow).mockReturnValue(true);
    vi.mocked(pairForConnect).mockResolvedValue(LIMITED);
    vi.useFakeTimers();
    renderGate();
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000); });

    expect(pairForConnect).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/Wait a minute/)).toBeInTheDocument();
  });
});

/** docs/design/remote-ui-versioning.md D2: the post-pair bundle check. */
describe('PairGate — a page that is not the relay\'s bundle for this Mac', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
    vi.mocked(reloadForBundle).mockReturnValue(false);
  });

  test('hands the paired answer to the bundle check', async () => {
    vi.mocked(storedCredential).mockReturnValue('a-real-credential');
    vi.mocked(pairForConnect).mockResolvedValue({ ok: true, paired: { ui_bundle: '0.4.0' } as never });
    vi.useFakeTimers();
    renderGate();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(reloadForBundle).toHaveBeenCalledWith({ ui_bundle: '0.4.0' });
    expect(establish).toHaveBeenCalled();
  });

  test('when the check reloads the page, no peer is built', async () => {
    vi.mocked(reloadForBundle).mockReturnValue(true);
    vi.mocked(storedCredential).mockReturnValue('a-real-credential');
    vi.mocked(pairForConnect).mockResolvedValue({ ok: true, paired: { ui_bundle: '0.3.4' } as never });
    vi.useFakeTimers();
    renderGate();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(reloadForBundle).toHaveBeenCalled();
    expect(establish).not.toHaveBeenCalled();
  });
});
