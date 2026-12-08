/**
 * Reload the page mid-session, and you are still in the same session.
 * That sentence is the whole acceptance test: the remote session's lifetime is
 * owned by the window that was opened, not by a connected peer — and it is
 * what this file pins,
 * deliberately at that altitude rather than at the altitude of which keys
 * are in localStorage. A test that asserted the flags would have stayed
 * green through the regression that prompted the ruling: every piece of the
 * rejoin already existed and was individually correct, and refreshing the
 * phone still ended the session for good, because one refusal deleted the
 * credential.
 *
 * A reload is modelled as what a reload actually is: every module's
 * in-memory state is discarded (`vi.resetModules()` and a fresh import),
 * the URL goes back to what the address bar holds, and NOTHING survives
 * except browser storage. If a future change moves session identity into a
 * module variable, a React ref or a closure, these tests stop passing —
 * which is the point.
 *
 * The device key is mocked, as in connect.test.ts: WebCrypto and IndexedDB
 * are device.ts's subject, and nothing here turns on the bytes.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('./device', () => ({
  generateDeviceKey: async () => ({ publicKeyJwk: '{"kty":"EC"}', privateKey: {} as CryptoKey }),
  storedDeviceKey: async () => ({} as CryptoKey),
  signNonce: async () => 'c2lnbmF0dXJl',
  clearDeviceKey: async () => {},
}));

/** The server's one bland refusal (wire-protocol §2.4). */
const BLAND = 'This link is no longer valid.';

const TOKEN = 'tok-abc';
const PASSCODE = '004321';

/**
 * One session, the way the real server holds one: a token that pairs once,
 * a credential that rejoins as often as it likes, and a window that is the
 * only thing which ever legitimately ends it.
 */
function server({ windowSeconds = 8 * 3600, sendsWindow = true } = {}) {
  const state = {
    /** null once the server has forgotten (a restart, an end) */
    credential: 'cred-1' as string | null,
    nonce: 'n-1',
    rotations: 0,
    /** what a `duration_seconds`-less older server would send */
    sendsWindow,
    windowSeconds,
    /** refuse the next N pair calls, then behave */
    refuseNext: 0,
    /** throw on the next N pair calls — a tunnel, not an answer */
    silentNext: 0,
    pairs: 0,
  };

  const paired = () => {
    state.rotations += 1;
    state.nonce = `n-${state.rotations + 1}`;
    const body: Record<string, unknown> = {
      type: 'paired',
      credential: state.credential,
      turn: null,
      nonce: state.nonce,
      device_id: 'dev-1',
    };
    if (state.sendsWindow) body.duration_seconds = state.windowSeconds;
    return { status: 200, body };
  };

  const fetchImpl = vi.fn(async (path: string, init: { body: string }) => {
    const req = JSON.parse(init.body) as Record<string, string>;
    if (path !== '/api/pair') throw new Error(`unexpected ${path}`);
    state.pairs += 1;
    if (state.silentNext > 0) {
      state.silentNext -= 1;
      throw new TypeError('Failed to fetch');
    }
    const refuse = () => ({
      ok: false,
      status: 403,
      json: async () => ({ message: BLAND }),
    });
    if (state.refuseNext > 0) {
      state.refuseNext -= 1;
      return refuse();
    }
    if (state.credential === null) return refuse();
    const good =
      req.token !== undefined
        ? req.token === TOKEN && req.passcode === PASSCODE
        : req.credential === state.credential && req.signature !== undefined;
    if (!good) return refuse();
    const res = paired();
    return { ok: true, status: res.status, json: async () => res.body };
  });

  return { state, fetchImpl: fetchImpl as unknown as typeof fetch };
}

/** Open the app at the QR's URL. */
function openAtToken(): void {
  history.replaceState(null, '', `/r/${TOKEN}`);
}

/**
 * A page reload. Storage survives; nothing else does — which is exactly
 * what killed the connection before this work, and exactly what has to be
 * enough now.
 */
async function reload() {
  vi.resetModules();
  history.replaceState(null, '', '/r');
  return import('./connect');
}

beforeEach(() => {
  localStorage.clear();
  history.replaceState(null, '', '/');
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe('refresh the page mid-session', () => {
  test('you are still in the same session, and nobody is asked for a passcode', async () => {
    const { state, fetchImpl } = server();
    vi.stubGlobal('fetch', fetchImpl);

    openAtToken();
    const first = await (await import('./connect')).pairForConnect(PASSCODE);
    expect(first.ok).toBe(true);

    const after = await reload();

    // The page that just loaded knows it belongs somewhere: it does not
    // show a landing screen, and it does not need the passcode — which is
    // on the Mac, not in this phone or this person's memory.
    expect(after.hasRemoteIntent()).toBe(true);
    const rejoined = await after.pairForConnect('');
    expect(rejoined.ok).toBe(true);
    expect(rejoined.ok && rejoined.paired.credential).toBe(state.credential);
    // Signed, not merely presented: the credential alone is worthless.
    expect(state.pairs).toBe(2);
  });

  test('and again, and again — a refresh is not a budget', async () => {
    const { fetchImpl } = server();
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    await (await import('./connect')).pairForConnect(PASSCODE);

    for (let i = 0; i < 5; i++) {
      const after = await reload();
      expect((await after.pairForConnect('')).ok).toBe(true);
    }
  });

  test('a refusal on the way back in does not end the session', async () => {
    // The regression this whole change exists for. The server answers one
    // rejoin with its bland no — a restart, an end posted by a second Mac
    // process, an expiry counted from a clock that had drifted — and the
    // phone used to delete the only thing that could ever get it back in.
    // One bad answer, and a session with hours left was over for this
    // device permanently.
    const { state, fetchImpl } = server();
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    await (await import('./connect')).pairForConnect(PASSCODE);

    const after = await reload();
    state.refuseNext = 1;
    const refused = await after.pairForConnect('');
    expect(refused).toMatchObject({ ok: false, refusal: BLAND });

    // Still in the session as far as this phone is concerned — the Mac is
    // holding the window, and the way back in is still in hand.
    expect(after.insideWindow()).toBe(true);
    expect((await after.pairForConnect('')).ok).toBe(true);
  });

  test('a tunnel is not an ending either', async () => {
    const { state, fetchImpl } = server();
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    await (await import('./connect')).pairForConnect(PASSCODE);

    const after = await reload();
    state.silentNext = 3;
    for (let i = 0; i < 3; i++) {
      expect(await after.pairForConnect('')).toMatchObject({ ok: false, unreachable: true });
    }
    expect((await after.pairForConnect('')).ok).toBe(true);
  });
});

describe('the window, and only the window, ends it', () => {
  test('past the window a refusal is final, and the phone lets go', async () => {
    const { state, fetchImpl } = server({ windowSeconds: 60 });
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    await (await import('./connect')).pairForConnect(PASSCODE);

    const after = await reload();
    expect(after.insideWindow()).toBe(true);

    // An hour later. The window that was opened is the thing that ran out.
    const later = Date.now() + 3600_000;
    expect(after.insideWindow(later)).toBe(false);

    vi.setSystemTime(later);
    state.credential = null; // the server let go when the window did
    const refused = await after.pairForConnect('');
    expect(refused).toMatchObject({ ok: false, refusal: BLAND });
    expect(after.storedCredential()).toBeNull();
    expect(after.hasRemoteIntent()).toBe(false);
    vi.useRealTimers();
  });

  test('the window travels with the credential, and every rejoin renews it', async () => {
    const { fetchImpl } = server({ windowSeconds: 3600 });
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    const mod = await import('./connect');
    await mod.pairForConnect(PASSCODE);
    const atPair = mod.windowUntil();
    expect(atPair).not.toBeNull();

    // `duration_seconds` is what REMAINS at the moment of receipt, so a
    // rejoin thirty minutes in reports thirty minutes, and the stored
    // window must follow it down rather than ratchet up.
    const after = await reload();
    vi.setSystemTime(Date.now() + 1800_000);
    await after.pairForConnect('');
    expect(after.windowUntil()!).toBeGreaterThan(atPair!);
    vi.useRealTimers();
  });
});

describe('a Mac older than this phone', () => {
  test("no window in the pair response means no window — and the old behaviour, exactly", async () => {
    // Frontend must tolerate an older backend: a server that never learned
    // to send `duration_seconds` must not leave this phone holding a
    // window of NaN (never inside, so instantly "expired") or a window of
    // forever (never lets go). Unknown degrades to what shipped before.
    const { state, fetchImpl } = server({ sendsWindow: false });
    vi.stubGlobal('fetch', fetchImpl);
    openAtToken();
    await (await import('./connect')).pairForConnect(PASSCODE);

    const after = await reload();
    expect(after.windowUntil()).toBeNull();
    expect(after.insideWindow()).toBe(false);

    // The rejoin itself still works — a reload is survivable without a
    // window; it is only the REFUSAL that loses the benefit of the doubt.
    expect((await after.pairForConnect('')).ok).toBe(true);

    state.refuseNext = 1;
    await after.pairForConnect('');
    expect(after.storedCredential()).toBeNull();
  });
});
