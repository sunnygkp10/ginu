/**
 * The page kit is an inline script, and a `srcdoc` frame inherits its
 * creator's CSP. The shipped Mac app's policy (`tauri.conf.json`) has
 * `script-src 'self'`, which refuses an inline script however its own
 * nonce reads: the kit never ran, so pointing and narration silently never
 * handshook. The app policy admits the kit by sha256 hash, so the hash must
 * move whenever KIT_JS does — this test is the only thing that notices.
 */
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, test } from 'vitest';
import { KIT_JS } from './kitScript';

const CONF = resolve(__dirname, '../../../vori-desktop/src-tauri/tauri.conf.json');

function directive(csp: string, name: string): string[] {
  const d = csp.split(';').map((s) => s.trim()).find((s) => s.startsWith(`${name} `));
  return d ? d.split(/\s+/).slice(1) : [];
}

const csp: string = JSON.parse(readFileSync(CONF, 'utf8')).app.security.csp;

test('the Tauri CSP admits exactly the current kit script by hash', () => {
  const hash = `'sha256-${createHash('sha256').update(KIT_JS, 'utf8').digest('base64')}'`;
  const scripts = directive(csp, 'script-src');
  expect(
    scripts,
    `KIT_JS changed: set script-src in vori-desktop/src-tauri/tauri.conf.json to include ${hash}`,
  ).toContain(hash);
  // one kit hash only: a stale one is dead weight in the policy
  expect(scripts.filter((s) => s.startsWith("'sha256-"))).toEqual([hash]);
});

test('the Tauri CSP never falls back to unsafe-inline for scripts', () => {
  expect(directive(csp, 'script-src')).not.toContain("'unsafe-inline'");
});

test('inline <style> blocks in the frame stay allowed by the app policy', () => {
  // the frame writes inline <style> (tokens, kit CSS); a nonce or hash in
  // style-src would make browsers ignore 'unsafe-inline' and refuse them
  const styles = directive(csp, 'style-src');
  expect(styles).toContain("'unsafe-inline'");
  expect(styles.filter((s) => /^'(nonce|sha)/.test(s))).toEqual([]);
});
