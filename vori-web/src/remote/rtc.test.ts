/**
 * The screen wake lock (spec §8.1): a held remote session keeps the phone's
 * screen on, because iOS Safari suspends a backgrounded/locked tab and takes
 * the mic with it. `navigator.wakeLock` isn't in this project's DOM (no real
 * browser runs the suite), so it — like `document` in reconnect.test.ts — is
 * stubbed as one small object with the fields these functions actually
 * touch, not a jsdom/happy-dom shim.
 *
 * The stub tracks one listener per event NAME, not one listener overall —
 * `holdWakeLock` now registers both `visibilitychange` and (once, ever)
 * `pointerdown`, and a single-slot stub would make the second registration
 * clobber the first.
 *
 * `establish()`'s full connect sequence (offer/answer/ICE) is still out of
 * scope for the wake-lock suite above. But freeze-reconnect A2 — the track
 * is now passed in rather than acquired by `establish()` itself — only
 * needs the mic half of that sequence exercised once, to pin the one fact
 * the whole design rests on (Assumption A1): `closePeer()` never touches the
 * track it was handed. A minimal fake `RTCPeerConnection` and a mocked
 * `./connect` (its two network calls) are enough for that, with no real
 * getUserMedia in the loop — the track is a stub built by the test.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { holdWakeLock, iceServersFromTurn, releaseWakeLock } from './rtc';

vi.mock('./connect', () => ({
  postOffer: vi.fn(async () => ({ ok: true, value: { ok: true } })),
  pollAnswer: vi.fn(async () => ({ ok: true, value: 'fake-answer-sdp' })),
}));

// Only the stored key is faked (no IndexedDB here); `signOffer` is the real
// one, so a proof the tests below receive is a real signature.
vi.mock('./device', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./device')>()),
  storedDeviceKey: vi.fn(async () => null),
}));

/** A data channel that can be told to open, and can be listened to — which
 *  `proveConnection` needs, because "established" now means this thing is
 *  open rather than merely created. */
class FakeDataChannel {
  binaryType = '';
  readyState: RTCDataChannelState = 'connecting';
  listeners: Record<string, Set<() => void>> = {};
  addEventListener(name: string, fn: () => void): void {
    (this.listeners[name] ??= new Set()).add(fn);
  }
  removeEventListener(name: string, fn: () => void): void {
    this.listeners[name]?.delete(fn);
  }
  fire(name: string): void {
    for (const fn of this.listeners[name] ?? []) fn();
  }
  open(): void {
    this.readyState = 'open';
    this.fire('open');
  }
}

/**
 * `settles` is the whole point of this fake: a peer that
 * never reaches `connected` is no longer an established session, so a fake
 * that stayed `new` forever would be modelling the FAILURE case. The default
 * connects the moment the answer lands, which is what every working
 * connection in the logs does (~2 s); `settles: false` is the nine-hour
 * lockout — an answer accepted by a path that then carries nothing.
 */
class FakePeerConnection {
  static settles = true;
  /** Every peer built in this test file, so a test can look at the one an
   *  aborted attempt left behind. Cleared by the describe blocks that use it. */
  static instances: FakePeerConnection[] = [];
  iceGatheringState: RTCIceGatheringState = 'complete';
  connectionState: RTCPeerConnectionState = 'new';
  localDescription = { sdp: 'fake-offer-sdp' } as RTCSessionDescription;
  ontrack: ((e: RTCTrackEvent) => void) | null = null;
  oniceconnectionstatechange: (() => void) | null = null;
  onconnectionstatechange: (() => void) | null = null;
  iceConnectionState: RTCIceConnectionState = 'new';
  channel = new FakeDataChannel();
  listeners: Record<string, Set<() => void>> = {};
  constructor(_config: RTCConfiguration) {
    FakePeerConnection.instances.push(this);
  }
  createDataChannel(_label: string): RTCDataChannel {
    return this.channel as unknown as RTCDataChannel;
  }
  addTrack(): void {}
  async createOffer(): Promise<RTCSessionDescriptionInit> {
    return { type: 'offer', sdp: 'fake-offer-sdp' };
  }
  async setLocalDescription(): Promise<void> {}
  async setRemoteDescription(): Promise<void> {
    if (!FakePeerConnection.settles) return;
    this.connectionState = 'connected';
    this.iceConnectionState = 'connected';
    this.channel.open();
    this.onconnectionstatechange?.();
    for (const fn of this.listeners.connectionstatechange ?? []) fn();
  }
  async getStats(): Promise<RTCStatsReport> {
    return new Map() as unknown as RTCStatsReport;
  }
  close(): void {
    this.connectionState = 'closed';
  }
  addEventListener(name: string, fn: () => void): void {
    (this.listeners[name] ??= new Set()).add(fn);
  }
  removeEventListener(name: string, fn: () => void): void {
    this.listeners[name]?.delete(fn);
  }
  fail(): void {
    this.connectionState = 'failed';
    this.onconnectionstatechange?.();
    for (const fn of this.listeners.connectionstatechange ?? []) fn();
  }
}

function fakeTrack(): MediaStreamTrack {
  return { readyState: 'live', enabled: true } as MediaStreamTrack;
}

const fakePaired = {
  type: 'paired' as const,
  credential: 'a-credential',
  duration_seconds: 60,
  turn: null,
  nonce: 'a-nonce',
  device_id: 'a-device',
};

describe('establish() and the mic it is handed (freeze-reconnect A2)', () => {
  beforeEach(() => {
    FakePeerConnection.settles = true;
    vi.stubGlobal('RTCPeerConnection', FakePeerConnection);
  });

  afterEach(() => {
    releaseWakeLock();
    vi.unstubAllGlobals();
  });

  /**
   * THE LOCKOUT. `establish()` resolved `ok` as soon
   * as the answer had been accepted — before ICE had sent a packet — so the
   * reconnect ladder called `stop()` on a connection that then failed 63 s
   * later. The phone posted no offer after that; the Mac answered an empty
   * room.
   *
   * The user-visible claim, stated as a person would: a phone whose network
   * is not actually carrying anything must not report itself connected. It
   * must come back saying it failed, so the thing that retries can retry.
   */
  test('an answer that never turns into a connection is a failure, not a session', async () => {
    const { establish } = await import('./rtc');
    FakePeerConnection.settles = false;

    const outcome = await establish(fakePaired, fakeTrack(), false,
      { onConnectionState: () => {} }, { proveTimeoutMs: 30 });

    expect(outcome.ok).toBe(false);
    if (outcome.ok) return;
    // `failed`, never `refused`: `refused` throws the credential away, and
    // a credential lost to a bad minute of network can only be replaced by
    // scanning a QR code off the Mac the user is trying to reach.
    expect(outcome.reason).toBe('failed');
  });

  test('a connection that comes up IS a session', async () => {
    const { establish } = await import('./rtc');

    const outcome = await establish(fakePaired, fakeTrack(), false,
      { onConnectionState: () => {} }, { proveTimeoutMs: 30 });

    expect(outcome.ok).toBe(true);
    if (!outcome.ok) return;
    expect(outcome.session.channel.readyState).toBe('open');
  });

  test('closePeer() tears down the connection but leaves the track live (Assumption A1)', async () => {
    const { establish } = await import('./rtc');
    const track = fakeTrack();

    const outcome = await establish(fakePaired, track, false, { onConnectionState: () => {} });

    expect(outcome.ok).toBe(true);
    if (!outcome.ok) return;
    outcome.session.closePeer();
    expect(track.readyState).toBe('live');
  });

  test('a track already muted stays muted — closePeer() never re-enables it', async () => {
    const { establish } = await import('./rtc');
    const track = fakeTrack();

    const outcome = await establish(fakePaired, track, true, { onConnectionState: () => {} });

    expect(outcome.ok).toBe(true);
    if (!outcome.ok) return;
    expect(track.enabled).toBe(false);
    outcome.session.closePeer();
    expect(track.enabled).toBe(false);
  });
});

/** Poll until `pred` holds, or give up. Real timers here, so this is a short
 *  spin rather than a fake-clock advance — the assertions below are about
 *  ordering, not elapsed time. */
async function until(pred: () => boolean): Promise<void> {
  for (let i = 0; i < 100 && !pred(); i += 1) await new Promise((r) => setTimeout(r, 1));
  if (!pred()) throw new Error('condition never held');
}

/**
 * THE ICE STORM — the half of it that lives inside one attempt.
 *
 * `~/.vori/remote-log.jsonl` holds ten consecutive cycles of a fresh offer
 * every ~21 s, each one `peer_superseded` at a Mac still `connecting`, none
 * of them ever reaching `connected`. The ladder posted the offers; nothing
 * below it was ever told to stop. Thirty seconds of answer poll and twenty
 * of prove is longer than the gap between two rungs, so an attempt the
 * ladder had already replaced went on holding a Mac-side peer open while
 * its successor posted an offer to the same Mac — and the Mac supersedes on
 * a new offer, so the pair we closed was the one that might have connected.
 *
 * The driver now guarantees one attempt at a time (reconnect.test.ts); this
 * is the other end of the same promise: when the ladder DOES hand an
 * attempt its signal, the attempt closes its peer at once and says
 * `aborted`, rather than finishing into a connection nobody is waiting for.
 */
describe('an attempt the ladder has given up on', () => {
  beforeEach(() => {
    FakePeerConnection.settles = true;
    FakePeerConnection.instances = [];
    vi.stubGlobal('RTCPeerConnection', FakePeerConnection);
  });

  afterEach(() => {
    releaseWakeLock();
    vi.unstubAllGlobals();
  });

  test('abort mid-handshake ends the attempt at once and closes its peer', async () => {
    const { establish } = await import('./rtc');
    // An answer that never turns into a connection: the attempt is sitting
    // in `proveConnection` when the ladder gives it up, which is where the
    // live ones sat too.
    FakePeerConnection.settles = false;
    const controller = new AbortController();

    const pending = establish(
      fakePaired, fakeTrack(), false, { onConnectionState: () => {} },
      { proveTimeoutMs: 60_000, signal: controller.signal },
    );
    await until(() => FakePeerConnection.instances.length === 1);
    const peer = FakePeerConnection.instances[0]!;
    expect(peer.connectionState).not.toBe('closed');

    controller.abort();
    const outcome = await pending;

    expect(outcome.ok).toBe(false);
    if (outcome.ok) return;
    // `aborted`, not `failed`. It is not a fact about the network — the
    // ladder backs off from those — and it must never be read as the server
    // refusing, which would clear a credential that is still good.
    expect(outcome.reason).toBe('aborted');
    // Closed NOW, not one 60 s timeout from now. Those are exactly the
    // seconds in which a fresh offer and this peer would both be live at
    // the same Mac.
    expect(peer.connectionState).toBe('closed');
  });

  test('a signal that has already fired builds no peer, so no offer is posted', async () => {
    const { establish } = await import('./rtc');
    const controller = new AbortController();
    controller.abort();

    const outcome = await establish(
      fakePaired, fakeTrack(), false, { onConnectionState: () => {} },
      { signal: controller.signal },
    );

    expect(outcome.ok).toBe(false);
    if (outcome.ok) return;
    expect(outcome.reason).toBe('aborted');
    expect(FakePeerConnection.instances).toHaveLength(0);
  });
});

/**
 * ADR 0034 (Astra H1): the offer is signed with the device key over the
 * nonce this attempt's pair/rejoin returned — and an attempt the ladder has
 * abandoned, whose offer the relay refuses because a newer rejoin rotated
 * the nonce under it, must come back `aborted`, never `refused` (which ends
 * the ladder).
 */
describe('the offer carries a proof of possession', () => {
  beforeEach(() => {
    FakePeerConnection.settles = true;
    FakePeerConnection.instances = [];
    vi.stubGlobal('RTCPeerConnection', FakePeerConnection);
  });

  afterEach(async () => {
    releaseWakeLock();
    vi.unstubAllGlobals();
    const { postOffer } = await import('./connect');
    const { storedDeviceKey } = await import('./device');
    vi.mocked(postOffer).mockReset();
    vi.mocked(postOffer).mockImplementation(async () => ({ ok: true, value: { ok: true } }));
    vi.mocked(storedDeviceKey).mockReset();
    vi.mocked(storedDeviceKey).mockImplementation(async () => null);
  });

  test('signed over the paired nonce and the exact SDP posted', async () => {
    const { establish } = await import('./rtc');
    const { postOffer } = await import('./connect');
    const { storedDeviceKey } = await import('./device');
    const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, false, [
      'sign', 'verify',
    ]);
    vi.mocked(storedDeviceKey).mockResolvedValue(pair.privateKey);
    vi.mocked(postOffer).mockClear();

    const outcome = await establish(fakePaired, fakeTrack(), false, { onConnectionState: () => {} });
    expect(outcome.ok).toBe(true);

    const [credential, sdp, proof] = vi.mocked(postOffer).mock.calls[0]!;
    expect(credential).toBe('a-credential');
    expect(sdp).toBe('fake-offer-sdp');
    expect(proof).toBeTypeOf('string');
    const digest = new Uint8Array(
      await crypto.subtle.digest('SHA-256', new TextEncoder().encode('fake-offer-sdp')),
    );
    const hex = [...digest].map((b) => b.toString(16).padStart(2, '0')).join('');
    const sig = Uint8Array.from(atob(proof!), (c) => c.charCodeAt(0));
    const signed = new TextEncoder().encode(`vori-offer-v1\na-nonce\n${hex}`);
    expect(await crypto.subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, pair.publicKey, sig, signed))
      .toBe(true);
  });

  test('no stored key: the offer is posted unsigned, exactly as before, rather than failing', async () => {
    const { establish } = await import('./rtc');
    const { postOffer } = await import('./connect');
    vi.mocked(postOffer).mockClear();

    const outcome = await establish(fakePaired, fakeTrack(), false, { onConnectionState: () => {} });
    expect(outcome.ok).toBe(true);
    expect(vi.mocked(postOffer).mock.calls[0]![2]).toBeUndefined();
  });

  test('an offer refused while the ladder was abandoning the attempt is `aborted`, not `refused`', async () => {
    const { establish } = await import('./rtc');
    const { postOffer } = await import('./connect');
    const controller = new AbortController();
    // The newer attempt's rejoin rotated the nonce and the ladder aborted
    // this one while its offer was in flight; the relay refuses the stale
    // proof with the bland 403.
    vi.mocked(postOffer).mockImplementationOnce(async () => {
      controller.abort();
      return { ok: false, refusal: 'This link is no longer valid.' };
    });

    const outcome = await establish(fakePaired, fakeTrack(), false, { onConnectionState: () => {} },
      { signal: controller.signal });
    expect(outcome.ok).toBe(false);
    if (outcome.ok) return;
    expect(outcome.reason).toBe('aborted');
  });

  test('the same refusal on a live attempt is still `refused`', async () => {
    const { establish } = await import('./rtc');
    const { postOffer } = await import('./connect');
    vi.mocked(postOffer).mockImplementationOnce(async () => (
      { ok: false, refusal: 'This link is no longer valid.' }
    ));

    const outcome = await establish(fakePaired, fakeTrack(), false, { onConnectionState: () => {} },
      { signal: new AbortController().signal });
    expect(outcome.ok).toBe(false);
    if (outcome.ok) return;
    expect(outcome.reason).toBe('refused');
  });
});

const fakeDocument = {
  visibilityState: 'visible' as DocumentVisibilityState,
  addEventListener: (name: string, fn: () => void) => {
    fakeDocument.listeners[name] = fn;
  },
  removeEventListener: (name: string) => {
    delete fakeDocument.listeners[name];
  },
  listeners: {} as Record<string, (() => void) | undefined>,
};

function fireVisibilityChange(): void {
  fakeDocument.listeners.visibilitychange?.();
}

function firePointerDown(): void {
  fakeDocument.listeners.pointerdown?.();
}

function fakeSentinel() {
  return { release: vi.fn(async () => {}) };
}

beforeEach(() => {
  fakeDocument.visibilityState = 'visible';
  fakeDocument.listeners = {};
  vi.stubGlobal('document', fakeDocument);
});

afterEach(() => {
  releaseWakeLock();
  vi.unstubAllGlobals();
});

describe('unsupported browsers', () => {
  test('holding the lock degrades silently with no navigator.wakeLock at all', async () => {
    vi.stubGlobal('navigator', {});
    expect(() => holdWakeLock()).not.toThrow();
    await Promise.resolve();
  });
});

describe('a supported browser', () => {
  test('acquires a screen lock the moment the session is held', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();

    expect(request).toHaveBeenCalledWith('screen');
  });

  test('a rejecting request() is swallowed, not thrown', async () => {
    const request = vi.fn(async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });
    vi.stubGlobal('navigator', { wakeLock: { request } });

    expect(() => holdWakeLock()).not.toThrow();
    await Promise.resolve();
    // Nothing left listening on a lock that never landed.
    fireVisibilityChange();
    await Promise.resolve();
    expect(request).toHaveBeenCalledTimes(2); // initial attempt + one reacquire
  });

  test('releasing lets go of the sentinel and stops listening for it', async () => {
    const sentinel = fakeSentinel();
    const request = vi.fn(async () => sentinel);
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    releaseWakeLock();
    await Promise.resolve();

    expect(sentinel.release).toHaveBeenCalledTimes(1);
    expect(fakeDocument.listeners.visibilitychange).toBeUndefined();
  });

  test('re-acquires on visibilitychange while the session is still held', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    expect(request).toHaveBeenCalledTimes(1);

    // The lock is auto-dropped by the browser on backgrounding; the page
    // never sees a visibilitychange for THAT, only for the return to
    // foreground — which is the moment this must reacquire.
    fireVisibilityChange();
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(2);
  });

  test('a visibilitychange to hidden never re-acquires', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    fakeDocument.visibilityState = 'hidden';
    fireVisibilityChange();
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(1);
  });

  test('once released, a visibilitychange never reacquires — no session, no lock', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    releaseWakeLock();
    fireVisibilityChange(); // the listener is gone, but nothing should call in anyway
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(1);
  });
});

describe('the no-tap fallback (reconnect ladder, cold-open rejoin)', () => {
  test('the phone\'s next touch retries a request that landed with no lock held', async () => {
    // The shape of the bug this whole fix is for: `holdWakeLock()` reached
    // with no user gesture behind it (no `document.addEventListener` call
    // for a click ever ran), so the first request has nothing to spend.
    const request = vi.fn(async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    expect(request).toHaveBeenCalledTimes(1);

    firePointerDown(); // the user's first touch since — real activation now
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(2);
  });

  test('a pointerdown does not re-request once a lock is already held', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    expect(request).toHaveBeenCalledTimes(1);

    firePointerDown();
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(1); // already held — nothing to retry
  });

  test('a pointerdown after release asks for nothing — no session wants the screen', async () => {
    const request = vi.fn(async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });
    vi.stubGlobal('navigator', { wakeLock: { request } });

    holdWakeLock();
    await Promise.resolve();
    releaseWakeLock();
    firePointerDown();
    await Promise.resolve();

    expect(request).toHaveBeenCalledTimes(1); // the initial attempt only
  });
});

describe('the diagnostic line', () => {
  test('reports a grant, and that activation was present', async () => {
    const request = vi.fn(async () => fakeSentinel());
    vi.stubGlobal('navigator', { wakeLock: { request }, userActivation: { isActive: true } });
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});

    holdWakeLock();
    await Promise.resolve();

    expect(log).toHaveBeenCalledWith(expect.stringContaining('granted'));
    expect(log).toHaveBeenCalledWith(expect.stringContaining('activation=true'));
    log.mockRestore();
  });

  test('reports a denial, and that activation was absent — the reconnect-path case', async () => {
    const request = vi.fn(async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });
    vi.stubGlobal('navigator', { wakeLock: { request }, userActivation: { isActive: false } });
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});

    holdWakeLock();
    await Promise.resolve();

    expect(log).toHaveBeenCalledWith(expect.stringContaining('denied'));
    expect(log).toHaveBeenCalledWith(expect.stringContaining('activation=false'));
    log.mockRestore();
  });
});

describe('iceServersFromTurn', () => {
  test('no turn credential: no servers', () => {
    expect(iceServersFromTurn(null)).toEqual([]);
  });

  test('empty urls list: no servers', () => {
    expect(iceServersFromTurn({ urls: [], username: 'u', password: 'p' })).toEqual([]);
  });

  test('urls with surrounding whitespace still match their scheme', () => {
    // The server splits VORI_TURN_URLS on ',' without trimming, and
    // /etc/vori/env is a file humans edit. One space after the comma used
    // to make the turn: url match neither filter and disappear silently,
    // leaving the phone with no relay and no error to explain it.
    const turn = {
      urls: ['stun:example.com:3478', ' turn:example.com:3478'],
      username: 'u',
      password: 'p',
    };

    const servers = iceServersFromTurn(turn);

    expect(servers).toHaveLength(2);
    expect(servers).toContainEqual({
      urls: ['turn:example.com:3478'],
      username: 'u',
      credential: 'p',
    });
  });

  test('turn-only urls (today\'s shape): one entry, credentials attached, unchanged', () => {
    const turn = { urls: ['turn:example.com:3478'], username: 'u', password: 'p' };

    expect(iceServersFromTurn(turn)).toEqual([
      { urls: ['turn:example.com:3478'], username: 'u', credential: 'p' },
    ]);
  });

  test('stun+turn urls (netswitch): two entries, credentials ONLY on the turn one', () => {
    const turn = {
      urls: ['stun:example.com:3478', 'turn:example.com:3478'],
      username: 'u',
      password: 'p',
    };

    const servers = iceServersFromTurn(turn);

    expect(servers).toHaveLength(2);
    const stunServer = servers.find((s) => (s.urls as string[]).some((u) => u.startsWith('stun:')));
    const turnServer = servers.find((s) => (s.urls as string[]).some((u) => u.startsWith('turn:')));
    expect(stunServer).toEqual({ urls: ['stun:example.com:3478'] });
    expect(stunServer).not.toHaveProperty('username');
    expect(stunServer).not.toHaveProperty('credential');
    expect(turnServer).toEqual({
      urls: ['turn:example.com:3478'],
      username: 'u',
      credential: 'p',
    });
  });
});

describe('flushPeerStats (F9)', () => {
  // The trail used to leave only on the next connection's open, so a peer
  // that stayed up logged no peer_client_stats rows at all.
  test('an open channel gets the recorded stats now, and the buffer empties', async () => {
    const { flushPeerStats } = await import('./rtc');
    const { drainPeerStates, recordPeerState } = await import('./postmortem');
    drainPeerStates();
    recordPeerState('connected', 'connected');
    const sent: string[] = [];
    flushPeerStats({ readyState: 'open', send: (d: string) => void sent.push(d) } as never);
    expect(sent).toHaveLength(1);
    const msg = JSON.parse(sent[0]);
    expect(msg.type).toBe('clientlog');
    expect(msg.events[0].kind).toBe('state');
    expect(drainPeerStates()).toEqual([]);
  });

  test('a channel that is not open keeps the trail for the reconnect drain', async () => {
    const { flushPeerStats } = await import('./rtc');
    const { drainPeerStates, recordPeerState } = await import('./postmortem');
    drainPeerStates();
    recordPeerState('failed', 'failed');
    const send = vi.fn();
    flushPeerStats({ readyState: 'closing', send } as never);
    expect(send).not.toHaveBeenCalled();
    expect(drainPeerStates()).toHaveLength(1);
  });
});
