/**
 * The phone's half of vori-server's HTTP wire protocol (its
 * `packages/protocol/src/http.ts`, wire-protocol §2 as amended by ADR 0004
 * and ADR 0010), as plain types. Ported rather than imported: the two repos
 * share no package machinery (design assumption 1), the protocol is frozen
 * by this project's own scope, and the phone never validates the server's
 * bodies with a schema — it reads them. Keep this file in step with that
 * one by hand; the field names are the contract.
 */

/** §2.4 — the one refusal, byte-identical across every path. */
export const REFUSAL_MESSAGE = 'This link is no longer valid.';

export interface TurnCredentials {
  urls: string[];
  username: string;
  password: string;
}

/** First pairing (§2.2): token + passcode + the device's public key, a
 *  JSON-encoded JWK (ADR 0010). Optional device_name sent on first pairing
 *  for server-side display. */
export interface PairWithToken {
  token: string;
  passcode: string;
  public_key: string;
  /** optional: a human-readable name for this device, e.g. "My iPhone" */
  device_name?: string;
}

/** Every reconnect (§2.3): the stored credential and a signature over the
 *  nonce the last paired response handed out (ADR 0010). device_id identifies
 *  which device-key pair this rejoin belongs to. */
export interface PairWithCredential {
  credential: string;
  signature: string;
  /** the device_id from the Paired response at first pairing, sent again on
   *  rejoin to identify this device-key pair to the server. */
  device_id: string;
}

export type PairRequest = PairWithToken | PairWithCredential;

export interface Paired {
  type: 'paired';
  credential: string;
  /** what actually REMAINS at the moment of receipt (§2.3) */
  duration_seconds: number;
  /** the id of the phone bundle the relay serves this session's Mac. Absent
   *  from a relay that predates bundle versioning. */
  ui_bundle?: string;
  turn: TurnCredentials | null;
  /** the next rejoin's challenge — stored beside the credential */
  nonce: string;
  /** device binding (ADR 0010): a stable identifier for this device-key pair,
   *  assigned by the server at first pairing and reused on rejoins. */
  device_id: string;
  /** optional display name for the device, e.g. "iPhone 15 Pro" or "Safari on Mac" */
  device_name?: string;
}

export interface AnswerPollResponse {
  sdp: string | null;
}

/** ADR 0034 (Astra H1): the offer carries the device key's signature over
 *  these exact bytes — the domain prefix, the nonce the preceding `paired`
 *  returned, and the hex SHA-256 of the SDP. The prefix is what stops a
 *  rejoin signature (over the bare nonce) standing in for an offer proof.
 *  Must match vori-server's `offerProofMessage` byte for byte; the golden
 *  vector in device.test.ts and the server's offer-proof-vector test pin it. */
export const OFFER_PROOF_DOMAIN = 'vori-offer-v1';

export function offerProofMessage(nonce: string, sdpSha256Hex: string): string {
  return `${OFFER_PROOF_DOMAIN}\n${nonce}\n${sdpSha256Hex}`;
}

export interface OfferPost {
  credential: string;
  sdp: string;
  /** absent only when this device has no key to sign with (a wiped
   *  IndexedDB) — the relay accepts that under `observe`, 400s it under
   *  `enforce` */
  proof?: string;
}
