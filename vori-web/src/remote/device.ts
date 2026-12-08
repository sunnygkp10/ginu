/**
 * The device key (remote-web-ui R3, ADR 0010): what makes the session
 * credential worthless anywhere but this phone. Generated once at first
 * pairing with WebCrypto — ECDSA P-256, the private half NON-EXTRACTABLE,
 * which is the whole argument: the browser will not hand those bits to
 * script, devtools or an attacker, so a credential copied off the device or
 * captured in transit cannot produce the signature a rejoin needs.
 *
 * A non-extractable CryptoKey cannot go in localStorage (strings only). It
 * goes in IndexedDB, which stores the object by structured clone while the
 * browser still refuses to let script read the raw key out of it. A wiped
 * IndexedDB — private browsing, "clear site data" — loses the key exactly
 * the way clearing localStorage already loses the credential: same accepted
 * trade, same recovery (scan a fresh code), nothing new to explain.
 */

import { offerProofMessage } from './protocol';

const DB = 'vori.remote';
const STORE = 'device';
const KEY_ID = 'key';

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

function tx<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return openDb().then(
    (db) =>
      new Promise<T>((resolve, reject) => {
        const t = db.transaction(STORE, mode);
        const req = run(t.objectStore(STORE));
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
        t.oncomplete = () => db.close();
      }),
  );
}

const ALGO = { name: 'ECDSA', namedCurve: 'P-256' } as const;
const SIGN = { name: 'ECDSA', hash: 'SHA-256' } as const;

/** A fresh pair for this pairing. Only the public half ever leaves. */
export async function generateDeviceKey(): Promise<{ publicKeyJwk: string; privateKey: CryptoKey }> {
  const pair = await crypto.subtle.generateKey(ALGO, false, ['sign']);
  const jwk = await crypto.subtle.exportKey('jwk', pair.publicKey);
  // key_ops/ext are WebCrypto's own bookkeeping, not part of the key
  const { kty, crv, x, y } = jwk;
  await tx('readwrite', (s) => s.put(pair.privateKey, KEY_ID));
  return { publicKeyJwk: JSON.stringify({ kty, crv, x, y }), privateKey: pair.privateKey };
}

/** The key this device paired with, or null when nothing (or a wiped
 *  store) is there. */
export async function storedDeviceKey(): Promise<CryptoKey | null> {
  try {
    const key = await tx<CryptoKey | undefined>('readonly', (s) => s.get(KEY_ID));
    return key ?? null;
  } catch {
    return null;
  }
}

export async function clearDeviceKey(): Promise<void> {
  try {
    await tx('readwrite', (s) => s.delete(KEY_ID));
  } catch {
    /* nothing to clear */
  }
}

/** ECDSA P-256 over SHA-256 of the nonce's UTF-8 bytes, in the raw r||s
 *  form WebCrypto emits (IEEE P1363), base64 — what the server verifies
 *  with `dsaEncoding: 'ieee-p1363'` (wire-protocol §2.3). */
export async function signNonce(key: CryptoKey, nonce: string): Promise<string> {
  return signText(key, nonce);
}

/** The offer's proof of possession (ADR 0034, Astra H1): the same key, over
 *  `offerProofMessage(nonce, sha256hex(sdp))`. Without it a copied
 *  credential alone could hand the Mac someone else's SDP; with it the
 *  offer is bound to this device, this nonce and this exact SDP. */
export async function signOffer(key: CryptoKey, nonce: string, sdp: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(sdp));
  let hex = '';
  for (const b of new Uint8Array(digest)) hex += b.toString(16).padStart(2, '0');
  return signText(key, offerProofMessage(nonce, hex));
}

async function signText(key: CryptoKey, text: string): Promise<string> {
  const sig = await crypto.subtle.sign(SIGN, key, new TextEncoder().encode(text));
  let bin = '';
  for (const b of new Uint8Array(sig)) bin += String.fromCharCode(b);
  return btoa(bin);
}
