#!/usr/bin/env node
/**
 * Copies vori-site's legal source — the version in force of each policy, from
 * `vori-site/src/legal/{terms,privacy}/v{n}.md` — into onboarding's
 * `src/screens/onboarding/legal/{terms,privacy}.md` and regenerates
 * `legal.json` to match, so the gate never carries a second, hand-typed
 * copy of a legal fact. Tokens are resolved the same way the site itself
 * resolves them (`vori-site/src/lib/legal-tokens.mjs`) — imported
 * directly, not re-implemented, so the two can't quietly diverge.
 *
 * Plain (no flag): writes the copy and the manifest.
 * `--check` (wired into `pnpm lint`): recomputes what the copy should be
 * and fails, naming the file, the moment it disagrees with what's
 * checked in — the same discipline `lint-legal.mjs` already applies
 * between `legal.json` and its own Markdown.
 *
 * A site-relative link (`/guide/...`) is rewritten to an absolute one
 * against the site's own current origin — the beta host, not the apex:
 * this app isn't promoted yet, and a permanent artefact should point at
 * where the site actually lives (design note, permanent-artefacts). The
 * site's `{#id}` heading-anchor syntax is stripped; onboarding's Markdown
 * renderer doesn't understand it, and never needs to — the gate's panel
 * has no in-page navigation to anchor.
 */
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import path from 'node:path';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SITE_ROOT = path.join(HERE, '..', '..', 'vori-site');
const LEGAL_DIR = path.join(HERE, '..', 'src', 'screens', 'onboarding', 'legal');

const toUrl = (p) => pathToFileURL(p).href;
const { resolveBody } = await import(toUrl(path.join(SITE_ROOT, 'src/lib/legal-tokens.mjs')));
const { origin } = await import(toUrl(path.join(SITE_ROOT, 'src/lib/entity.mjs')));

const DOCS = [
  { kind: 'terms', heading: 'Ginu user agreement', file: 'terms.md' },
  { kind: 'privacy', heading: 'Ginu privacy notice', file: 'privacy.md' },
];

function parseSource(raw, kind) {
  const match = raw.match(/^---\n([\s\S]*?)\n---\n([\s\S]*)$/);
  if (!match) throw new Error(`${kind}: missing front matter`);
  // `[ \t]*`, not `\s*`: a blank `effective:` (a draft not yet dated) must not
  // reach across the newline and read the next line as its date.
  const field = (name) => match[1].match(new RegExp(`^${name}:[ \\t]*(.*)$`, 'm'))?.[1]?.trim() || undefined;
  const version = field('version');
  const effective = field('effective') ?? 'null';
  const status = field('status');
  if (!version) throw new Error(`${kind}: missing version in front matter`);
  if (!status) throw new Error(`${kind}: missing status in front matter`);
  return { version, effective, status, body: match[2] };
}

/** The version in force, by the site's own rule (`legal.mjs`): the highest
 *  with an effective date, else the highest draft. A draft above an effective
 *  version is not copied, so the app never asks for acceptance of text the site
 *  does not yet stand behind. */
function versionInForce(kind) {
  const dir = path.join(SITE_ROOT, 'src/legal', kind);
  const versions = readdirSync(dir)
    .filter((name) => /^v\d+\.md$/.test(name))
    .map((name) => ({ name, ...parseSource(readFileSync(path.join(dir, name), 'utf8'), `${kind}/${name}`) }))
    .sort((a, b) => Number(b.version) - Number(a.version));
  if (!versions.length) throw new Error(`${kind}: no source versions found`);
  return versions.find((v) => v.effective !== 'null') ?? versions[0];
}

function render({ kind, heading, file }) {
  const { version, effective, status, body } = versionInForce(kind);
  const resolved = resolveBody(body)
    .replace(/ \{#[^}]+\}/g, '')
    .replace(/\]\(\/(?!\/)/g, `](${origin}/`)
    .trim();
  const content = `---\nversion: ${version}\neffective: ${effective}\n---\n\n# ${heading}\n\n${resolved}\n`;
  return { file, content, version, status };
}

const rendered = DOCS.map(render);
const check = process.argv.includes('--check');
const failures = [];

for (const { file, content } of rendered) {
  const target = path.join(LEGAL_DIR, file);
  if (check) {
    let current = '';
    try {
      current = readFileSync(target, 'utf8');
    } catch {
      failures.push(`${file} is missing`);
      continue;
    }
    if (current !== content) {
      failures.push(`${file} has drifted from vori-site's legal source`);
    }
  } else {
    writeFileSync(target, content);
  }
}

const manifestPath = path.join(LEGAL_DIR, 'legal.json');
const manifest = {
  terms: { version: rendered[0].version, status: rendered[0].status, sha256: sha256Of(rendered[0].content) },
  privacy: { version: rendered[1].version, status: rendered[1].status, sha256: sha256Of(rendered[1].content) },
  disclosure_version: rendered[1].version,
};

function sha256Of(text) {
  return createHash('sha256').update(text).digest('hex');
}

if (check) {
  const currentManifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  if (JSON.stringify(currentManifest) !== JSON.stringify(manifest)) {
    failures.push('legal.json has drifted from vori-site\'s legal source');
  }
} else {
  writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
}

if (failures.length) {
  console.error("sync-legal-source: onboarding's legal copy is out of sync with vori-site\n");
  failures.forEach((f) => console.error(`  - ${f}`));
  console.error('\nRun `node scripts/sync-legal-source.mjs` from vori-web to update it.');
  process.exit(1);
}
console.log(check ? 'sync-legal-source: clean' : 'sync-legal-source: wrote terms.md, privacy.md and legal.json');
