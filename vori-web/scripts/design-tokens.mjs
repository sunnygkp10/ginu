#!/usr/bin/env node
/**
 * The design-token vocabulary, extracted ONCE (Extensions design §3.6.5.1:
 * "one list, defined once, used three ways").
 *
 * `tailwind.config.ts` stays the source of truth for colours and type
 * roles, and `src/index.css` for the motion tokens — nothing is retyped
 * here. This module is the single place that reads them, and it has three
 * consumers:
 *
 *   1. `lint-colors.mjs`  — build-time: a colour utility must name a token
 *   2. `lint-type.mjs`    — build-time: no font size that isn't a role
 *   3. `vori/extensions/surfaces_check.py` — save-time: the same two rules
 *      applied to a surface's HTML and CSS, plus the network and
 *      interaction rules (Extensions task 21)
 *
 * Python cannot import an ES module, and shelling out to node on every
 * surface save would be both slow and a hard dependency on the frontend
 * toolchain being installed. So this file also emits `design-tokens.json`
 * beside `tailwind.config.ts`, which the Python checker reads directly.
 * That file is generated, committed, and never hand-edited:
 *
 *     node scripts/design-tokens.mjs           # regenerate
 *     node scripts/design-tokens.mjs --check   # fail if stale (in `pnpm lint`)
 *
 * A stale JSON is the one drift this arrangement can still have, so it is
 * closed from both ends: `--check` runs in `pnpm lint`, and
 * `scripts/test_extensions_surface_check.py` re-reads the two source files
 * itself and asserts the checker's live behaviour agrees with them.
 */

import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = new URL('..', import.meta.url).pathname;
export const CONFIG_PATH = join(ROOT, 'tailwind.config.ts');
export const CSS_PATH = join(ROOT, 'src', 'index.css');
export const JSON_PATH = join(ROOT, 'design-tokens.json');

/** The text between the braces of the first `{` at or after `startIndex`. */
function extractBraceBlock(text, startIndex) {
  let depth = 0;
  let start = -1;
  for (let i = startIndex; i < text.length; i++) {
    if (text[i] === '{') {
      if (depth === 0) start = i + 1;
      depth++;
    } else if (text[i] === '}') {
      depth--;
      if (depth === 0) return text.slice(start, i);
    }
  }
  throw new Error('design-tokens: unbalanced braces');
}

function blockOf(configSrc, label) {
  const at = configSrc.indexOf(`${label}: {`);
  if (at === -1) {
    throw new Error(`design-tokens: no '${label}' block in tailwind.config.ts`);
  }
  return extractBraceBlock(configSrc, at);
}

/**
 * Read the vocabulary out of the two source files.
 *
 * Keys are matched only at the start of a line, which is what keeps the
 * `lineHeight`/`letterSpacing` keys nested inside a fontSize entry from
 * reading as type roles.
 */
export function readTokens() {
  const configSrc = readFileSync(CONFIG_PATH, 'utf8');

  // colours: `bg: 'var(--bg)'`, `'fg-muted': 'var(--fg-muted)'`,
  //          `transparent: 'transparent'`
  const colors = {};
  const colorsBlock = blockOf(configSrc, 'colors');
  for (const m of colorsBlock.matchAll(
    /(?:^|\n)[ \t]*(?:'([\w-]+)'|([\w-]+))\s*:\s*'([^']*)'/g)) {
    colors[m[1] ?? m[2]] = m[3];
  }

  // type roles: `label: ['var(--fs-label)', { … }]`
  const typeRoles = {};
  const fontSizeBlock = blockOf(configSrc, 'fontSize');
  for (const m of fontSizeBlock.matchAll(
    /(?:^|\n)[ \t]*([\w-]+)\s*:\s*\[\s*'([^']*)'/g)) {
    typeRoles[m[1]] = m[2];
  }

  // radii and shadows: the keys of `borderRadius` and of `extend.boxShadow`.
  // `boxShadow` sits under `extend`, so Tailwind's own `shadow-lg` still
  // compiles; the manifest lists only Ginu's keys, which is what lets the
  // lint call anything else off-token.
  const keyed = (label) => {
    const out = {};
    for (const m of blockOf(configSrc, label).matchAll(
      /(?:^|\n)[ \t]*(?:'([\w-]+)'|([\w-]+))\s*:\s*'([^']*)'/g)) {
      out[m[1] ?? m[2]] = m[3];
    }
    return out;
  };
  const radii = keyed('borderRadius');
  const shadows = keyed('boxShadow');

  // motion: every `--dur-*` and `--ease-*` custom property index.css
  // declares. These are the only durations and easings that exist anywhere
  // — a surface writing a raw `200ms` is refused for the same reason a
  // component is.
  const cssSrc = readFileSync(CSS_PATH, 'utf8');
  const durations = [];
  const easings = [];
  const durationValues = {};
  for (const m of cssSrc.matchAll(/(--(?:dur|ease)-[\w-]+)\s*:\s*([^;]*);/g)) {
    const bucket = m[1].startsWith('--dur-') ? durations : easings;
    if (!bucket.includes(m[1])) bucket.push(m[1]);
    // the value as first declared, so a rule can bound a token's length
    // (a page's motion is refused past 2 s — htmlpad design §7.1)
    if (m[1].startsWith('--dur-') && !(m[1] in durationValues)) durationValues[m[1]] = m[2].trim();
  }

  // spacing: the `--space-*` custom properties index.css declares
  const spacing = [];
  for (const m of cssSrc.matchAll(/(--space-[\w-]+)\s*:/g)) {
    if (!spacing.includes(m[1])) spacing.push(m[1]);
  }

  // document colours: the `--doc-*` contract block (index.css, "DOCUMENT
  // TOKENS"), the ONLY colours a scratchpad page may name (htmlpad design).
  // Read from the first `.doc-scope` block, which declares exactly the
  // documented tokens; the `@supports` block below it only redefines them (and
  // its private `--doc-tint` is not part of it).
  const docColors = [];
  const docAt = cssSrc.indexOf('.doc-scope,');
  if (docAt !== -1) {
    for (const m of extractBraceBlock(cssSrc, docAt).matchAll(/(--doc-[\w-]+)\s*:/g)) {
      if (!docColors.includes(m[1])) docColors.push(m[1]);
    }
  }

  // document faces: the `--font-*` custom properties index.css declares
  const fonts = [];
  for (const m of cssSrc.matchAll(/(--font-[\w-]+)\s*:/g)) {
    if (!fonts.includes(m[1])) fonts.push(m[1]);
  }

  if (!Object.keys(colors).length) throw new Error('design-tokens: no colours found');
  if (!docColors.length) throw new Error('design-tokens: no --doc-* colours found');
  if (!fonts.length) throw new Error('design-tokens: no --font-* faces found');
  if (!Object.keys(typeRoles).length) throw new Error('design-tokens: no type roles found');
  if (!Object.keys(radii).length) throw new Error('design-tokens: no radii found');
  if (!Object.keys(shadows).length) throw new Error('design-tokens: no shadows found');
  if (!spacing.length) throw new Error('design-tokens: no spacing tokens found');
  if (!durations.length || !easings.length) throw new Error('design-tokens: no motion tokens found');

  return { colors, typeRoles, radii, shadows, spacing, durations, durationValues, easings, docColors, fonts };
}

/** The Sets `lint-colors.mjs` checks utility suffixes against. */
export function tokenSets() {
  const { colors, typeRoles, radii, shadows } = readTokens();
  return {
    TOKENS: new Set(Object.keys(colors)),
    ROLES: new Set(Object.keys(typeRoles)),
    RADII: new Set(Object.keys(radii)),
    SHADOWS: new Set(Object.keys(shadows)),
  };
}

function serialise() {
  const tokens = readTokens();
  return JSON.stringify({
    _generated:
      'GENERATED — do not edit. Run `node vori-web/scripts/design-tokens.mjs` '
      + 'after changing the colours, the type roles, the radii, the shadows, the spacing, the motion tokens, '
      + 'the --doc-* document colours or the --font-* faces.',
    sources: ['vori-web/tailwind.config.ts', 'vori-web/src/index.css'],
    ...tokens,
  }, null, 2) + '\n';
}

// -- CLI -------------------------------------------------------------------

const invokedDirectly = process.argv[1]
  && import.meta.url === new URL(`file://${process.argv[1]}`).href;

if (invokedDirectly) {
  const wanted = serialise();
  if (process.argv.includes('--check')) {
    let current = '';
    try {
      current = readFileSync(JSON_PATH, 'utf8');
    } catch {
      current = '';
    }
    if (current !== wanted) {
      console.error(
        'design-tokens.json is stale — tailwind.config.ts or index.css moved '
        + 'without it.\n  fix: node vori-web/scripts/design-tokens.mjs');
      process.exit(1);
    }
    const { colors, typeRoles, radii, shadows, spacing, durations, easings } = readTokens();
    console.log(
      `design-tokens: current (${Object.keys(colors).length} colours, `
      + `${Object.keys(typeRoles).length} type roles, ${Object.keys(radii).length} radii, `
      + `${Object.keys(shadows).length} shadows, ${spacing.length} spacing steps, ${durations.length} durations, `
      + `${easings.length} easings)`);
  } else {
    writeFileSync(JSON_PATH, wanted);
    console.log(`design-tokens: wrote ${JSON_PATH}`);
  }
}
