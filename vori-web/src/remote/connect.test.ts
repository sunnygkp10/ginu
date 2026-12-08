/**
 * The cold-open rejoin, told apart three ways (remote PWA §4.1a): the
 * session is live, the session is dead, or the server was never reached.
 * Only the middle one is an answer, and only the last one is worth
 * retrying — a distinction that cost nothing while every connect was a
 * button someone pressed, and decides the whole reopen flow now that the
 * app tries by itself.
 *
 * The device key is mocked: WebCrypto and IndexedDB are device.ts's
 * subject, not this file's, and nothing here turns on the bytes.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('./device', () => ({
  generateDeviceKey: async () => ({ publicKeyJwk: '{"kty":"EC"}', privateKey: {} as CryptoKey }),
  storedDeviceKey: async () => ({} as CryptoKey),
  signNonce: async () => 'c2lnbmF0dXJl',
  clearDeviceKey: async () => {},
}));

const { pairForConnect, postOffer, storedCredential, isRemoteClient } = await import('./connect');

/** The server's one bland refusal (wire-protocol §2.4). */
const BLAND = 'This link is no longer valid.';

const paired = { credential: 'fresh', nonce: 'n2', device_id: 'd1' };

function answers(res: { status: number; body: unknown }) {
  return vi.fn(async () => ({
    ok: res.status >= 200 && res.status < 300,
    status: res.status,
    json: async () => res.body,
  })) as unknown as typeof fetch;
}

function storeCredential() {
  localStorage.setItem('vori.credential', 'stale');
  localStorage.setItem('vori.nonce', 'n1');
  localStorage.setItem('vori.device_id', 'd1');
}

function storeCredentialWithWindow(hoursLeft = 8) {
  storeCredential();
  localStorage.setItem('vori.window_until', String(Date.now() + hoursLeft * 3_600_000));
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('rejoining on a cold open', () => {
  test('live — the server pairs, and the rotated nonce is kept', async () => {
    storeCredential();
    vi.stubGlobal('fetch', answers({ status: 200, body: paired }));

    const outcome = await pairForConnect('');

    expect(outcome.ok).toBe(true);
    expect(storedCredential()).toBe('fresh');
    expect(localStorage.getItem('vori.nonce')).toBe('n2');
  });

  test('dead — the server refuses, and the credential is let go of', async () => {
    storeCredential();
    vi.stubGlobal('fetch', answers({ status: 403, body: { message: BLAND } }));

    const outcome = await pairForConnect('');

    expect(outcome).toMatchObject({ ok: false, refusal: BLAND });
    expect(outcome.ok === false && outcome.unreachable).toBeFalsy();
    expect(storedCredential()).toBeNull();
  });

  test('unreachable — no answer at all: not a refusal, and the credential stays', async () => {
    storeCredential();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));

    const outcome = await pairForConnect('');

    // It resolves rather than throwing — there is no user holding a
    // button to press again on a cold open.
    expect(outcome.ok).toBe(false);
    expect(outcome.ok === false && outcome.unreachable).toBe(true);
    expect(outcome.ok === false && outcome.refusal).not.toBe(BLAND);
    // The session may well still be alive; a tunnel is not an ending.
    expect(storedCredential()).toBe('stale');
  });

  test('a gateway error is the infrastructure talking, not the session', async () => {
    storeCredential();
    vi.stubGlobal('fetch', answers({ status: 502, body: null }));

    const outcome = await pairForConnect('');

    expect(outcome.ok === false && outcome.unreachable).toBe(true);
    expect(storedCredential()).toBe('stale');
  });

  test('nothing stored — refused locally, without asking the server anything', async () => {
    const fetchMock = answers({ status: 200, body: paired });
    vi.stubGlobal('fetch', fetchMock);

    const outcome = await pairForConnect('');

    expect(outcome).toMatchObject({ ok: false, refusal: 'Scan a fresh code from your computer.' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('the consecutive-refusal streak (relay-restart recovery)', () => {
  test('a first and second refusal are kept, inside the window — three overrides it', async () => {
    storeCredentialWithWindow();
    vi.stubGlobal('fetch', answers({ status: 403, body: { message: BLAND } }));

    const first = await pairForConnect('');
    expect(first.ok === false && first.exhausted).toBeFalsy();
    expect(storedCredential()).toBe('stale');

    const second = await pairForConnect('');
    expect(second.ok === false && second.exhausted).toBeFalsy();
    expect(storedCredential()).toBe('stale');

    const third = await pairForConnect('');
    expect(third.ok === false && third.exhausted).toBe(true);
    expect(storedCredential()).toBeNull();
  });

  test('unreachable never advances the streak, however many times it happens', async () => {
    storeCredentialWithWindow();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await pairForConnect('');
    await pairForConnect('');
    await pairForConnect('');

    vi.stubGlobal('fetch', answers({ status: 403, body: { message: BLAND } }));
    const definite = await pairForConnect('');

    // A run of tunnel failures counts for nothing: this is the streak's
    // first definite refusal, not its fourth.
    expect(definite.ok === false && definite.exhausted).toBeFalsy();
    expect(storedCredential()).toBe('stale');
  });

  test('a successful pair resets the streak', async () => {
    storeCredentialWithWindow();
    vi.stubGlobal('fetch', answers({ status: 403, body: { message: BLAND } }));
    await pairForConnect('');
    await pairForConnect('');

    vi.stubGlobal('fetch', answers({ status: 200, body: paired }));
    const ok = await pairForConnect('');
    expect(ok.ok).toBe(true);

    vi.stubGlobal('fetch', answers({ status: 403, body: { message: BLAND } }));
    const r1 = await pairForConnect('');
    const r2 = await pairForConnect('');
    expect(r1.ok === false && r1.exhausted).toBeFalsy();
    expect(r2.ok === false && r2.exhausted).toBeFalsy();
  });
});

describe('isRemoteClient (App.tsx and main.tsx must never disagree)', () => {
  afterEach(() => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('http://localhost:3000/');
  });

  test('localhost is never remote, even with a token in the URL', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('http://localhost:3000/r/sometoken');
    expect(isRemoteClient()).toBe(false);
  });

  test('off localhost with a pairing token in the path is remote', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('https://remote.ginu.ai/r/sometoken');
    expect(isRemoteClient()).toBe(true);
  });

  test('off localhost with a stored credential and no token is remote', () => {
    storeCredential();
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('https://remote.ginu.ai/r');
    expect(isRemoteClient()).toBe(true);
  });

  test('off localhost, bare /r landing with nothing stored is still remote', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('https://remote.ginu.ai/r');
    expect(isRemoteClient()).toBe(true);
  });

  test('off localhost with neither a token, a credential, nor /r is not remote', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('https://remote.ginu.ai/');
    expect(isRemoteClient()).toBe(false);
  });

  test('the remote-connected fixture reads as remote wherever it loads', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('http://localhost:3000/?fixture=remote-connected');
    expect(isRemoteClient()).toBe(true);
  });

  test('any other fixture reads as local, even off localhost', () => {
    (window as unknown as { happyDOM: { setURL(url: string): void } })
      .happyDOM.setURL('https://remote.ginu.ai/r/sometoken?fixture=empty');
    expect(isRemoteClient()).toBe(false);
  });
});

// ADR 0034: the proof rides the offer body when there is one, and is left
// off entirely when there is not — an empty string would fail the relay's
// schema rather than read as "no proof".
describe('postOffer', () => {
  const bodyOf = (fetchMock: typeof fetch) =>
    JSON.parse((vi.mocked(fetchMock).mock.calls[0]![1] as RequestInit).body as string);

  test('carries the proof', async () => {
    const fetchMock = answers({ status: 200, body: { ok: true } });
    vi.stubGlobal('fetch', fetchMock);
    await postOffer('cred', 'SDP', 'cHJvb2Y=');
    expect(bodyOf(fetchMock)).toEqual({ credential: 'cred', sdp: 'SDP', proof: 'cHJvb2Y=' });
  });

  test('without one, the field is absent, not empty', async () => {
    const fetchMock = answers({ status: 200, body: { ok: true } });
    vi.stubGlobal('fetch', fetchMock);
    await postOffer('cred', 'SDP');
    expect(bodyOf(fetchMock)).toEqual({ credential: 'cred', sdp: 'SDP' });
  });
});

describe('a spent pairing token (the QR re-scan)', () => {
  function atUrl(path: string) {
    history.replaceState(null, '', path);
  }
  afterEach(() => atUrl('/'));

  test('a successful pair remembers the token it spent', async () => {
    atUrl('/r/tok1');
    vi.stubGlobal('fetch', answers({ status: 200, body: paired }));
    await pairForConnect('123456');
    expect(localStorage.getItem('vori.spent_token')).toBe('tok1');
  });

  test('re-opening the spent token rejoins with the stored credential and POSTs no token', async () => {
    atUrl('/r/tok1');
    localStorage.setItem('vori.spent_token', 'tok1');
    storeCredentialWithWindow();
    const fetchMock = answers({ status: 200, body: paired });
    vi.stubGlobal('fetch', fetchMock);

    const outcome = await pairForConnect('');

    expect(outcome.ok).toBe(true);
    const body = JSON.parse((fetchMock as unknown as { mock: { calls: [string, { body: string }][] } }).mock.calls[0][1].body);
    expect(body.credential).toBe('stale');
    expect(body.token).toBeUndefined();
    expect(location.pathname).toBe('/r');
  });

  test('a spent token with nothing stored is refused locally, never POSTed', async () => {
    atUrl('/r/tok1');
    localStorage.setItem('vori.spent_token', 'tok1');
    const fetchMock = answers({ status: 200, body: paired });
    vi.stubGlobal('fetch', fetchMock);

    const outcome = await pairForConnect('123456');

    expect(outcome).toMatchObject({ ok: false, local: true });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test('a different token is still a fresh scan', async () => {
    atUrl('/r/tok2');
    localStorage.setItem('vori.spent_token', 'tok1');
    storeCredentialWithWindow();
    const fetchMock = answers({ status: 200, body: paired });
    vi.stubGlobal('fetch', fetchMock);
    await pairForConnect('123456');
    const body = JSON.parse((fetchMock as unknown as { mock: { calls: [string, { body: string }][] } }).mock.calls[0][1].body);
    expect(body.token).toBe('tok2');
  });
});

describe('429 is a definite back-off', () => {
  test('rejoin: flagged rateLimited, not unreachable, and the credential and streak survive', async () => {
    storeCredentialWithWindow();
    vi.stubGlobal('fetch', answers({ status: 429, body: null }));

    const outcome = await pairForConnect('');

    expect(outcome).toMatchObject({ ok: false, rateLimited: true });
    expect(outcome.ok === false && outcome.unreachable).toBeFalsy();
    expect(storedCredential()).toBe('stale');
    expect(localStorage.getItem('vori.refusal_streak')).toBeNull();
  });

  test('token pair: flagged rateLimited too', async () => {
    history.replaceState(null, '', '/r/tok9');
    vi.stubGlobal('fetch', answers({ status: 429, body: null }));
    const outcome = await pairForConnect('123456');
    expect(outcome).toMatchObject({ ok: false, rateLimited: true });
    history.replaceState(null, '', '/');
  });
});
