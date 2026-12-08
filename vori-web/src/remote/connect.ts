/**
 * The connect path (remote-web-ui R2, R3): a port of vori-server
 * `packages/client/src/connect/{api,credential,flow,token}.ts` — which
 * credential to lead with, the pair call, credential custody — plus the
 * one thing that is new, device binding (design §R3, ADR 0010): a first
 * pairing registers this phone's public key, every rejoin signs the nonce
 * the last paired response handed out. The WebRTC establishment that
 * follows a successful pair lives in rtc.ts; this module ends where the
 * SDP work begins.
 *
 * Every function returns either the parsed success body or the server's
 * refusal message VERBATIM — the client adds no detail the server
 * withheld, and invents none either.
 */

import { clearDeviceKey, generateDeviceKey, signNonce, storedDeviceKey } from './device';
import type { AnswerPollResponse, OfferPost, PairRequest, Paired } from './protocol';

export type ApiResult<T> =
  | { ok: true; value: T }
  | {
      ok: false;
      /** `unreachable`: no HTTP response at all — the server was never
       *  asked, so this is not a refusal and nothing has been learned about
       *  the session. A cold open retries this and never retries a refusal. */
      unreachable?: boolean;
      /** `aborted`: the caller ended this request deliberately (see
       *  `pollAnswer`). The server said nothing, so — like `unreachable`,
       *  and for the same reason — this is never a refusal and must never
       *  clear a credential. It is separated from `unreachable` only so a
       *  caller can tell "the network is down" from "we stopped asking". */
      aborted?: boolean;
      refusal: string;
      /** HTTP 429: the relay said stop. A definite back-off, not silence —
       *  retrying inside it only digs the hole deeper. */
      rateLimited?: boolean;
    };

export const RATE_LIMITED = 'Too many attempts from this network. Wait a minute, then tap Reconnect.';

async function post<T>(path: string, body: object): Promise<ApiResult<T>> {
  let res: Response;
  try {
    res = await fetch(path, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch {
    // Airplane mode, DNS, a tunnel that went away mid-flight: fetch
    // rejects rather than answering. Left uncaught this threw straight
    // out of pairForConnect, which was survivable only while every
    // connect was a button someone had just pressed and could press
    // again — the cold-open rejoin has nobody to press it.
    return { ok: false, refusal: 'Connection failed.', unreachable: true };
  }
  if (res.ok) return { ok: true, value: (await res.json()) as T };
  // 403 carries the bland refusal body, and it is the ONLY answer about a
  // session this API gives (wire-protocol §2.4).
  if (res.status === 403) {
    const parsed = (await res.json().catch(() => null)) as { message?: string } | null;
    if (parsed?.message) return { ok: false, refusal: parsed.message };
  }
  // 429 is the relay's per-IP limit speaking. It says nothing about the
  // session, so it must not clear a credential, but it is an answer, and
  // every retry loop has to stop on it rather than count it as a tunnel.
  if (res.status === 429) {
    return { ok: false, refusal: RATE_LIMITED, rateLimited: true };
  }
  // Anything else is the infrastructure talking, not the session: a proxy
  // 502 while the tunnel restarts, a 500, a 400. Nothing has been learned
  // about the session, so it counts as no answer — worth retrying, and
  // never a reason to throw away a credential that may still be good.
  return { ok: false, refusal: 'Connection failed.', unreachable: true };
}

export const pair = (body: PairRequest) => post<Paired>('/api/pair', body);

/** `proof` (ADR 0034) is left off the body entirely when there is none,
 *  never sent empty: an empty string fails the relay's schema. */
export const postOffer = (credential: string, sdp: string, proof?: string) =>
  post<{ ok: true }>(
    '/api/signal/offer',
    (proof === undefined ? { credential, sdp } : { credential, sdp, proof }) satisfies OfferPost,
  );

export const disconnect = (credential: string) =>
  post<{ ok: true }>('/api/session/disconnect', { credential });

/**
 * Poll for the Mac's answer: every second, up to 30s (ADR 0004). Gives up
 * with a null rather than deciding anything — retry policy belongs to the
 * reconnect ladder, not the transport.
 * `signal` is that same rule one level down, and it is why the poll is
 * interruptible at all. Thirty seconds is longer than three of
 * the ladder's rungs, so an attempt the ladder has given up on used to keep
 * asking for its answer anyway — and the one thing that must not happen
 * while a fresh offer is in the air is a stale attempt still holding a
 * Mac-side peer open. An abort ends the sleep and the loop together and
 * resolves `aborted`, which is deliberately NOT a refusal: nothing was
 * refused, we simply stopped asking.
 */
export async function pollAnswer(
  credential: string,
  { intervalMs = 1000, attempts = 30, signal }: {
    intervalMs?: number; attempts?: number; signal?: AbortSignal;
  } = {},
): Promise<ApiResult<string | null>> {
  for (let i = 0; i < attempts; i++) {
    if (signal?.aborted) return { ok: false, refusal: 'Aborted.', aborted: true };
    const res = await post<AnswerPollResponse>('/api/signal/answer/poll', { credential });
    if (!res.ok) return res;
    if (res.value.sdp !== null) return { ok: true, value: res.value.sdp };
    await sleep(intervalMs, signal);
  }
  return { ok: true, value: null };
}

/**
 * `setTimeout` that lets go the moment the signal fires. A plain
 * `setTimeout` would mean an aborted poll still sits out the rest of its
 * second before it notices, which is exactly the window a new offer must
 * not have to wait for. No listener is left behind: the `abort` handler
 * clears its own registration by resolving.
 */
function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.resolve();
  if (signal === undefined) return new Promise((r) => setTimeout(r, ms));
  return new Promise((r) => {
    const timer = setTimeout(() => { signal.removeEventListener('abort', onAbort); r(); }, ms);
    function onAbort(): void { clearTimeout(timer); r(); }
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

// ── custody ──────────────────────────────────────────────────────────
// The session credential lives in local storage (spec §4.2) under the same
// key vori-server's landing page reads, so its "Reconnect this device" link
// keeps working; the nonce sits beside it (ADR 0010). The device_id tracks
// which device-key pair this session belongs to. Reconnects use them
// silently; the passcode is never stored beside them; clearing browser
// storage killing the session is an accepted trade.
//
// LOCAL storage and not SESSION storage, and that is the whole point of
// this module surviving a reload: sessionStorage is scoped to one tab's
// lifetime, is not shared with a tab opened fresh, and is dropped when iOS
// reclaims a standalone PWA — so a phone that reloaded would still hold the
// credential (already local) and would have lost the window beside it,
// which is the exact pair we need to arrive together. The window is not
// itself a secret either: it says when to STOP asking, never how to get in.
// The credential remains inert anywhere but this phone, because the rejoin
// is signed by the non-extractable device key in IndexedDB (ADR 0010).
const CREDENTIAL = 'vori.credential';
const NONCE = 'vori.nonce';
const DEVICE_ID = 'vori.device_id';
// When the window this phone was let into runs out — ms since the epoch.
// The remote session's lifetime is owned by the
// window that was opened, not by the presence of a connected peer. The
// server already tells the phone that on every pair and every rejoin
// (`Paired.duration_seconds`: "what actually REMAINS at the moment of
// receipt"); until now nothing wrote it down, so a fresh page had no way to
// tell "the Mac is still holding the room for me" from "that session is
// over" and treated every refusal as the second.
const WINDOW_UNTIL = 'vori.window_until';
// A run of consecutive DEFINITE refusals against the credential above —
// reset on any successful pair, cleared whenever the credential is. Lives
// beside the credential (localStorage, not a React ref) for the same
// reason WINDOW_UNTIL does: a reload must not forget how many times the
// relay has already said no. See DEFINITE_REFUSAL_LIMIT for what it's for.
const REFUSAL_STREAK = 'vori.refusal_streak';
// The pairing token this device already spent. A token works once; a phone
// that re-opens the QR link would otherwise POST the dead token and be told
// `token_used`, while the credential it was issued sits unused beside it.
// Survives clearCredential on purpose: a dead credential does not revive
// the token it came from.
const SPENT_TOKEN = 'vori.spent_token';

export const storedCredential = (): string | null => localStorage.getItem(CREDENTIAL);
const storedNonce = (): string | null => localStorage.getItem(NONCE);
const storedDeviceId = (): string | null => localStorage.getItem(DEVICE_ID);

/** When this phone's window ends, or null if no server ever said. */
export function windowUntil(): number | null {
  const raw = localStorage.getItem(WINDOW_UNTIL);
  if (raw === null) return null;
  const at = Number(raw);
  return Number.isFinite(at) ? at : null;
}

/**
 * Is the Mac still holding the room for this phone? `false` when the window
 * has run out AND when no window is known — an unknown window is not an open
 * one, so a browser carrying a credential from before this existed, or
 * talking to a server that doesn't send `duration_seconds`, degrades to
 * exactly the behaviour it had before rather than to a window of forever.
 */
export function insideWindow(now: number = Date.now()): boolean {
  const until = windowUntil();
  return until !== null && now < until;
}

/**
 * How many consecutive DEFINITE refusals (never `unreachable`, never
 * `local`) against the same credential it takes to stop believing
 * `insideWindow()` and treat the credential as dead outright — a relay
 * restart, most likely, which leaves the window clock reading hours
 * remaining while every rejoin comes back refused. 3 is an ANSWER
 * repeated three times, not silence: a tunnel dying mid-request produces
 * `unreachable`, not a 403, so it can never advance this counter (see
 * `bumpRefusalStreak` below) — this cannot re-introduce the regression
 * (connect.ts:253's own comment) where one bad answer deleted a credential
 * with hours left on it.
 */
export const DEFINITE_REFUSAL_LIMIT = 3;

function refusalStreak(): number {
  const raw = localStorage.getItem(REFUSAL_STREAK);
  const n = raw === null ? 0 : Number(raw);
  return Number.isFinite(n) ? n : 0;
}

/** One more definite refusal against the stored credential. Never called
 *  for `unreachable` — see DEFINITE_REFUSAL_LIMIT's comment for why that
 *  exclusion is load-bearing, not incidental. */
function bumpRefusalStreak(): number {
  const next = refusalStreak() + 1;
  localStorage.setItem(REFUSAL_STREAK, String(next));
  return next;
}

function storePaired(p: Paired): void {
  localStorage.setItem(CREDENTIAL, p.credential);
  localStorage.setItem(NONCE, p.nonce);
  localStorage.setItem(DEVICE_ID, p.device_id);
  // Any successful pair — fresh scan or silent rejoin — proves the
  // credential is good, so whatever run of refusals came before it meant
  // nothing durable. Reset it here rather than at every call site.
  localStorage.removeItem(REFUSAL_STREAK);
  // Guarded, never dereferenced on faith: the UI must tolerate a server
  // older than it is (a Mac and a phone version independently), and a
  // missing or nonsense `duration_seconds` has to leave the window UNSET —
  // writing `Date.now() + NaN` would store a window that is never inside,
  // which reads as "expired" and throws the credential away on the first
  // hiccup. Silence means unknown.
  const seconds = p.duration_seconds;
  if (typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0) {
    localStorage.setItem(WINDOW_UNTIL, String(Date.now() + seconds * 1000));
  }
}

export function clearCredential(): void {
  localStorage.removeItem(CREDENTIAL);
  localStorage.removeItem(NONCE);
  localStorage.removeItem(DEVICE_ID);
  localStorage.removeItem(WINDOW_UNTIL);
  localStorage.removeItem(REFUSAL_STREAK);
  void clearDeviceKey();
}

// ── the token ────────────────────────────────────────────────────────
// The pairing token rides in the QR URL (wire-protocol §2.2):
// https://<subdomain>/r/<token> in production, and ?t=<token> from a dev
// harness. Both forms parse; the path form is the canonical one the Mac's
// QR encodes.
export function tokenFromUrl(url: URL): string | null {
  const fromQuery = url.searchParams.get('t');
  if (fromQuery) return fromQuery;
  const match = /^\/r\/([^/]+)$/.exec(url.pathname);
  return match?.[1] ?? null;
}

/** Did this device already spend this pairing token? */
export const isSpentToken = (token: string | null): boolean =>
  token !== null && token === localStorage.getItem(SPENT_TOKEN);

/** Is this page a remote one at all: a token in the URL, or a credential
 *  from an earlier pairing on this origin. */
export function hasRemoteIntent(): boolean {
  return tokenFromUrl(new URL(location.href)) !== null || storedCredential() !== null;
}

/**
 * Is THIS load of the page a remote client — a phone behind the pairing
 * gate, off localhost with a token or a stored credential, or landing on
 * bare `/r` — or the `remote-connected` fixture, which previews that
 * client's own screen with no real pairing behind it. The one thing every
 * remote-shaped screen in the app (main.tsx's own branch, and anything
 * downstream that needs to know it is on a phone rather than the Mac) has
 * to agree on, so it lives here once rather than as a second copy of
 * main.tsx's boot-time expression that could drift from it.
 */
export function isRemoteClient(): boolean {
  const fixture = __FIXTURES_ENABLED__
    ? new URLSearchParams(location.search).get('fixture')
    : null;
  if (fixture) return fixture === 'remote-connected';
  const local =
    location.hostname === 'localhost' || location.hostname === '127.0.0.1' ||
    location.protocol.startsWith('tauri') || location.hostname === 'tauri.localhost';
  if (local) return false;
  const remoteLanding = /^\/r\/?$/.test(location.pathname);
  return hasRemoteIntent() || remoteLanding;
}

// ── the flow ─────────────────────────────────────────────────────────

export type PairOutcome =
  | { ok: true; paired: Paired }
  | {
      ok: false;
      refusal: string;
      /** no HTTP response — worth another try in a moment */
      unreachable?: boolean;
      /** the server was never asked and never will be: this phone has
       *  nothing to rejoin with. Says nothing about the session, which
       *  may well still be alive on the Mac. */
      local?: boolean;
      /** DEFINITE_REFUSAL_LIMIT consecutive definite refusals against this
       *  credential — the credential has already been cleared, regardless
       *  of what `insideWindow()` says. The caller's one job is to route
       *  to the scanner. */
      exhausted?: boolean;
      /** the relay answered 429 — see ApiResult. */
      rateLimited?: boolean;
    };

/**
 * A fresh token in the URL wins over a stored credential: a rescan means a
 * new session exists and the old credential is already dead server-side.
 * With no token, the stored credential reconnects silently (spec §4.2) —
 * signed by the device key, so only this phone can — and the passcode
 * argument is ignored: it was never stored to compare against.
 */
export async function pairForConnect(passcode: string): Promise<PairOutcome> {
  let token = tokenFromUrl(new URL(location.href));
  if (token && token === localStorage.getItem(SPENT_TOKEN)) {
    // This device spent it. Never POST it again; fall through to the
    // stored credential, or to local guidance if there is none.
    history.replaceState(null, '', location.origin + '/r');
    token = null;
  }
  if (token) {
    // A new key per pairing: the old one belonged to a session that is
    // gone, and the server only ever holds one per session.
    const { publicKeyJwk } = await generateDeviceKey();
    const result = await pair({ token, passcode, public_key: publicKeyJwk });
    if (!result.ok) {
      return {
        ok: false, refusal: result.refusal, unreachable: result.unreachable,
        rateLimited: result.rateLimited,
      };
    }
    storePaired(result.value);
    localStorage.setItem(SPENT_TOKEN, token);
    // The token is spent — leave it in the URL and every reconnect would
    // lead with it, get the token_used refusal, and kill a healthy session.
    // `/r`, not `/`: the remote server's `/` is a static page that knows
    // nothing about rejoining, so a phone that reloaded — a force-quit, iOS
    // reclaiming the standalone app's memory — would land somewhere with no
    // way back into its own live session. `/r` is this app, and the gate
    // picks the credential up from there.
    history.replaceState(null, '', location.origin + '/r');
    return { ok: true, paired: result.value };
  }

  const credential = storedCredential();
  const nonce = storedNonce();
  const deviceId = storedDeviceId();
  if (credential && nonce && deviceId) {
    const key = await storedDeviceKey();
    if (key === null) {
      // The credential survived but the key did not (a wiped IndexedDB):
      // the server would refuse the unsigned rejoin anyway, so say so
      // locally without a round trip and let go of the dead credential.
      clearCredential();
      return { ok: false, refusal: 'Scan a fresh code from your computer.', local: true };
    }
    const result = await pair({
      credential,
      signature: await signNonce(key, nonce),
      device_id: deviceId,
    });
    if (!result.ok && result.rateLimited) {
      // Not a verdict on the credential: keep it, keep the streak, stop.
      return { ok: false, refusal: result.refusal, rateLimited: true };
    }
    if (!result.ok) {
      // Dead credential (server restart, session ended, expiry): drop it so
      // the next attempt doesn't repeat a refusal the server already gave.
      // An unreachable server said nothing of the kind, and a phone in a
      // tunnel that threw its credential away could never rejoin the live
      // session it still has — so only a real answer clears it.
      //
      // And only a real answer arriving AFTER the window has run out. A
      // refusal inside the window is the server disagreeing with the Mac
      // about a session the Mac is still holding — a server restart, a
      // second Mac process that ended the session out from under this one,
      // an expiry counted from the server's own clock while `remote extend`
      // moved ours. Deleting the credential there is what made a refusal
      // PERMANENT: one bad answer and this phone could never rejoin a
      // session that had hours left, whatever happened next. Inside the
      // window we keep it and let the caller decide whether to try again.
      // Unless the window has said "hours left" through DEFINITE_REFUSAL_LIMIT
      // straight refusals — a clock a restarted relay never touched cannot
      // be trusted forever against an answer it keeps repeating. Only a
      // definite refusal counts: `unreachable` means the server was never
      // asked anything, and must never advance this streak, or a phone
      // stuck behind a bad tunnel would throw away a perfectly good
      // credential exactly the way the fix was written to stop.
      const streak = result.unreachable ? refusalStreak() : bumpRefusalStreak();
      const exhausted = !result.unreachable && streak >= DEFINITE_REFUSAL_LIMIT;
      if (exhausted || (!result.unreachable && !insideWindow())) clearCredential();
      return { ok: false, refusal: result.refusal, unreachable: result.unreachable, exhausted };
    }
    // the nonce rotated: the one just signed is spent
    storePaired(result.value);
    return { ok: true, paired: result.value };
  }

  // Client-local guidance, not a server refusal — there was nothing to even
  // ask the server about. Reveals nothing about any session's existence.
  return { ok: false, refusal: 'Scan a fresh code from your computer.', local: true };
}
