/**
 * What a scanned QR payload has to become before it is worth navigating
 * to (remote PWA §4.3). The Mac's QR encodes the whole URL —
 * `https://remote.vori.dev/r/<token>` (controller.py's `pairing_url`) —
 * so this is mostly a URL parse; the rule exists because a camera can
 * hand back anything at all, including someone else's QR code on the
 * same wall.
 *
 * There is exactly one token parser in this app and it is
 * `tokenFromUrl` in connect.ts, which already knows both the `/r/<token>`
 * path form and the `?t=<token>` dev-harness form. This file normalises
 * a scanned string into something that parser can read and refuses
 * everything else; it does not re-implement it.
 */

import { tokenFromUrl } from '../connect';

/** `secrets.token_urlsafe` (lifecycle.py) — URL-safe base64, nothing else. */
const BARE_TOKEN = /^[A-Za-z0-9_-]+$/;

/**
 * The token a scan is worth acting on, or null for anything else — a
 * different site's QR, a wifi code, a URL of ours with no token in it.
 * Null means keep the camera running; it is never a reason to navigate.
 */
export function tokenFromScan(scanned: string): string | null {
  const text = scanned.trim();
  if (!text) return null;

  let url: URL;
  try {
    url = new URL(text);
  } catch {
    // Not a URL: a hand-typed deep link during development is the only
    // thing that ever takes this branch — the QR always carries the URL.
    return BARE_TOKEN.test(text) ? text : null;
  }

  // A trailing slash is the one shape `tokenFromUrl`'s path form doesn't
  // accept, and it costs a normalisation rather than a second regex.
  url.pathname = url.pathname.replace(/\/+$/, '');
  const token = tokenFromUrl(url);
  return token && BARE_TOKEN.test(token) ? token : null;
}

/**
 * Act on a scan, or say it wasn't one worth acting on (the scanner's
 * `onDecoded` contract).
 *
 * The move to `/r/<token>` is a REAL navigation, not a route push:
 * main.tsx decides remote-vs-local once, at boot, before React mounts
 * (main.tsx:33-44), so a client-side push would land the token in the
 * URL of an app that has already decided it has no token. A full load
 * of a same-origin, in-scope URL stays inside the installed app on iOS —
 * it is leaving the origin, not reloading, that drops you into Safari —
 * so this takes exactly the path a Camera-app scan already takes, from a
 * cold boot, through code that did not change.
 *
 * `replace`, not `assign`: the landing page is where a back gesture
 * should go, and it is where the gate sends anyone whose pairing fails
 * anyway.
 */
export function acceptScan(scanned: string): boolean {
  const token = tokenFromScan(scanned);
  if (token === null) return false;
  location.replace(`${location.origin}/r/${token}`);
  return true;
}
