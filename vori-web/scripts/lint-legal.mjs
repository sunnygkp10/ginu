#!/usr/bin/env node
/**
 * Stale-check for src/screens/onboarding/legal/legal.json (onboarding
 * design §2.2, same discipline as lint-info-panel-content.mjs for help
 * copy): the manifest's hashes are what the shell's `firstrun.rs` trusts
 * when it decides an acceptance is worth recording, so a manifest that
 * has drifted from the Markdown it describes is worse than none — it
 * would let a build record an acceptance of text nobody saw. This
 * recomputes both hashes from the shipped files and fails the build the
 * moment they disagree.
 *
 * It also refuses a release build (`VORI_RELEASE=1`) that still ships a
 * fixture version, or a real version whose website source is still a
 * draft (`status` in the manifest, carried over from vori-site's own
 * front matter by `sync-legal-source.mjs`) — the manifest is the one
 * place that can tell the difference between "the site doesn't exist
 * yet", "we shipped the placeholder by mistake" and "this was never
 * reviewed and made effective" (contracts.md: onboarding must reject a
 * draft or an absent effective date).
 */

import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const LEGAL_DIR = new URL('../src/screens/onboarding/legal', import.meta.url).pathname;
const LEGAL_JSON = join(LEGAL_DIR, 'legal.json');

const manifest = JSON.parse(readFileSync(LEGAL_JSON, 'utf8'));

function sha256(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

const failures = [];

for (const [key, file] of [['terms', 'terms.md'], ['privacy', 'privacy.md']]) {
  const entry = manifest[key];
  if (!entry) {
    failures.push(`legal.json is missing "${key}"`);
    continue;
  }
  const actual = sha256(join(LEGAL_DIR, file));
  if (entry.sha256 !== actual) {
    failures.push(
      `legal.json's "${key}".sha256 (${entry.sha256}) does not match ${file} (${actual}) — recompute it`,
    );
  }
}

if (process.env.VORI_RELEASE === '1') {
  for (const key of ['terms', 'privacy']) {
    const entry = manifest[key] ?? {};
    if ((entry.version ?? '').startsWith('0-fixture')) {
      failures.push(`VORI_RELEASE=1 but legal.json's "${key}".version is still a fixture ("${entry.version}")`);
    } else if (entry.status && entry.status !== 'effective') {
      failures.push(`VORI_RELEASE=1 but legal.json's "${key}".status is "${entry.status}", not "effective"`);
    }
  }
}

if (failures.length) {
  console.error('lint-legal: legal.json is out of sync with the shipped agreement\n');
  failures.forEach((f) => console.error(`  - ${f}`));
  process.exit(1);
}
console.log('lint-legal: clean');
