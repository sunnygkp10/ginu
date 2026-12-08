/**
 * The offer's proof of possession (ADR 0034, Astra H1), checked against
 * real WebCrypto — the bytes ARE the subject here, because the one failure
 * that matters is the phone and the relay disagreeing about what was
 * signed: once the relay enforces, that refuses every phone's offer.
 *
 * The verifying side below rebuilds the message by hand rather than calling
 * `offerProofMessage`, so a change to that helper cannot quietly change
 * both sides at once. vori-server's offer-proof-vector test checks a proof
 * made by this exact function against the relay's own verifier.
 */
import { createHash } from 'node:crypto';
import { describe, expect, test } from 'vitest';
import { signNonce, signOffer } from './device';
import vector from './offer-proof-vector.json';
import { offerProofMessage } from './protocol';

const SIGN = { name: 'ECDSA', hash: 'SHA-256' } as const;

async function keyPair(): Promise<CryptoKeyPair> {
  return crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify']);
}

function verifies(pub: CryptoKey, text: string, b64: string): Promise<boolean> {
  const sig = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  return crypto.subtle.verify(SIGN, pub, sig, new TextEncoder().encode(text));
}

const sdp = 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\n';
const sdpHex = createHash('sha256').update(sdp, 'utf8').digest('hex');

describe('signOffer (ADR 0034)', () => {
  test('signs exactly "vori-offer-v1\\n" + nonce + "\\n" + sha256hex(sdp)', async () => {
    const { privateKey, publicKey } = await keyPair();
    const proof = await signOffer(privateKey, 'the-nonce', sdp);
    expect(await verifies(publicKey, `vori-offer-v1\nthe-nonce\n${sdpHex}`, proof)).toBe(true);
  });

  test('the signature is raw r||s (64 bytes), which is what the relay verifies as ieee-p1363', async () => {
    const { privateKey } = await keyPair();
    const proof = await signOffer(privateKey, 'n', sdp);
    expect(atob(proof)).toHaveLength(64);
  });

  test('bound to the SDP and the nonce: neither can be swapped under the same proof', async () => {
    const { privateKey, publicKey } = await keyPair();
    const proof = await signOffer(privateKey, 'the-nonce', sdp);
    const otherHex = createHash('sha256').update('another sdp', 'utf8').digest('hex');
    expect(await verifies(publicKey, `vori-offer-v1\nthe-nonce\n${otherHex}`, proof)).toBe(false);
    expect(await verifies(publicKey, `vori-offer-v1\nother-nonce\n${sdpHex}`, proof)).toBe(false);
  });

  test('domain-separated from the rejoin signature over the same nonce', async () => {
    const { privateKey, publicKey } = await keyPair();
    const rejoin = await signNonce(privateKey, 'the-nonce');
    const offer = await signOffer(privateKey, 'the-nonce', sdp);
    expect(await verifies(publicKey, 'the-nonce', offer)).toBe(false);
    expect(await verifies(publicKey, `vori-offer-v1\nthe-nonce\n${sdpHex}`, rejoin)).toBe(false);
  });
});

/**
 * The golden vector, shared with vori-server byte for byte
 * (packages/server/src/client-contract/fixtures/offer-proof-vector.json):
 * made once by `signOffer` above, verified there by the relay's own code.
 * This side checks that today's `offerProofMessage` still names the bytes
 * it was signed over — change the format here and this goes red before a
 * phone ever meets an enforcing relay.
 */
test('the shared golden vector still verifies against this client’s message format', async () => {
  const v = vector as { public_key: JsonWebKey; nonce: string; sdp: string; proof: string };
  const pub = await crypto.subtle.importKey('jwk', v.public_key, { name: 'ECDSA', namedCurve: 'P-256' },
    false, ['verify']);
  const hex = createHash('sha256').update(v.sdp, 'utf8').digest('hex');
  expect(await verifies(pub, offerProofMessage(v.nonce, hex), v.proof)).toBe(true);
});
