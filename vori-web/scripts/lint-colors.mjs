#!/usr/bin/env node
/**
 * Tokens-only colours (frontend-arch §5.5): a literal colour anywhere in
 * src/ outside themes/ fails the build. Hex, rgb(), hsl() all count.
 *
 * Second pass, added after `bg-bg-sunken`/`bg-bg-raised` shipped and
 * compiled to nothing (Tailwind silently drops a utility naming a token it
 * doesn't recognise — no build error, just a missing background): any
 * `{prefix}-{token}` colour utility (bg-, border-, ring-, fill-, stroke-,
 * outline-, divide-, caret-, accent-, decoration-, plus text- for text
 * colour) must name a real key from tailwind.config.ts's `colors` map, a
 * real type role (text- doubles as the font-size scale), or one of
 * Tailwind's own non-colour suffixes for that utility (`border-b`,
 * `outline-none`, `ring-2`, …). Anything else fails the build exactly the
 * way lint-type already fails an unknown font size.
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { tokenSets } from './design-tokens.mjs';

const ROOT = new URL('..', import.meta.url).pathname;
const SRC = join(ROOT, 'src');
const PATTERN = /#[0-9a-fA-F]{3,8}\b|(?<![-\w])rgba?\(|(?<![-\w])hsla?\(/;

// -- the token/role vocabulary, read from the config so this list can never
//    drift out of sync with it. The extraction itself lives in
//    design-tokens.mjs, because the save-time surface check (Extensions
//    task 21) enforces these same two lists from Python and there may only
//    be one of them (design §3.6.5.1) ------------------------------------

const { TOKENS, ROLES, RADII, SHADOWS } = tokenSets();

// Tailwind's own non-colour-scale `text-*` utilities (alignment, wrap,
// overflow) — text- resolves against fontSize OR colour, so these are the
// third bucket that keeps this check from flagging ordinary layout classes.
const TEXT_KEYWORDS = new Set([
  'left', 'center', 'right', 'justify', 'start', 'end',
  'ellipsis', 'clip', 'wrap', 'nowrap', 'balance', 'pretty',
]);

// Suffixes each prefix takes that are style/width/side keywords, not a
// colour — Tailwind overloads these prefixes the same way it overloads
// text-. Kept narrow and per-prefix rather than one shared list, so a typo
// in one utility's suffix can't hide behind another's vocabulary.
const NON_COLOR_SUFFIX = {
  border: /^(0|2|4|8|collapse|separate|dashed|dotted|solid|double|hidden|none|[btlrxyse](-(0|2|4|8))?)$/,
  divide: /^(0|2|4|8|reverse|dashed|dotted|solid|double|none|[xy](-(0|2|4|8|reverse))?)$/,
  outline: /^(none|dashed|dotted|double|solid|hidden|0|1|2|4|8|offset-(0|1|2|4|8))$/,
  ring: /^(0|1|2|4|8|inset|offset-(0|1|2|4|8))$/,
  decoration: /^(solid|dashed|dotted|double|wavy|auto|from-font|0|1|2|4|8)$/,
  fill: /^none$/,
  stroke: /^(none|0|1|2)$/,
  accent: /^auto$/,
};

// from-/via-/to- (gradient stops) are deliberately excluded: those three
// words collide constantly with ordinary hyphenated prose and identifiers
// ("push-to-talk", "click-to-open"), and nothing in this app uses a
// gradient utility today — the false-positive cost outweighs the coverage.
const COLOR_PREFIXES = [
  'bg', 'border', 'ring', 'fill', 'stroke', 'outline',
  'divide', 'caret', 'accent', 'decoration', 'text',
];

function isValidSuffix(prefix, rawSuffix) {
  const suffix = rawSuffix.replace(/\/\d+$/, ''); // strip opacity, e.g. bg-fg/50
  if (suffix.startsWith('[')) return true;        // arbitrary values: out of scope here
  if (suffix === 'transparent' || suffix === 'current') return true;
  if (prefix === 'text') {
    return TOKENS.has(suffix) || ROLES.has(suffix) || TEXT_KEYWORDS.has(suffix);
  }
  if (NON_COLOR_SUFFIX[prefix]?.test(suffix)) return true;
  return TOKENS.has(suffix);
}

/** Every `variant:…:prefix-suffix` token on a line, colour prefixes only —
 *  `var(--…)` is stripped first, since CSS-in-JS colour values (`style={{
 *  color: 'var(--border-strong)' }}`) are not Tailwind classes and would
 *  otherwise false-positive on this exact check. */
function colorTokensOnLine(line) {
  // Arbitrary-value brackets (`bg-[color-mix(…)]`) are out of scope too; drop
  // them whole so the tokenizer does not read the bare `bg-` left in front.
  const cleaned = line.replace(/[\w:-]+-\[[^\]\s]*\]/g, ' ').replace(/var\(--[\w-]+\)/g, '');
  const words = cleaned.match(/[\w:/-]+/g) ?? [];
  const found = [];
  for (const word of words) {
    const last = word.split(':').pop();
    for (const prefix of COLOR_PREFIXES) {
      if (last.startsWith(prefix + '-')) {
        found.push({ prefix, suffix: last.slice(prefix.length + 1), word });
        break;
      }
    }
  }
  return found;
}


// -- radius and shadow utilities ---------------------------------------------
// `rounded-lg` and `shadow-xl` compile under Tailwind's defaults only if the
// config still has them; Ginu's config replaces borderRadius outright, so a
// `rounded-lg` or a bare `rounded` compiles to NOTHING (a dead class), and
// `extend.boxShadow` leaves Tailwind's own `shadow-lg` live and off-token.
const RADIUS_SIDES = new Set(['t', 'r', 'b', 'l', 'tl', 'tr', 'br', 'bl', 's', 'e', 'ss', 'se', 'ee', 'es']);

/** Is this whole class token (variants already stripped) a bad radius or shadow? */
function badRadiusShadow(cls) {
  if (cls.includes('[')) return null; // arbitrary values: out of scope, as for colour
  if (cls === 'rounded') return 'bare rounded compiles to nothing; use rounded-sm';
  if (cls === 'shadow') return 'bare shadow is Tailwind\'s default; use a shadow-elev-* level';
  let m = /^rounded-(.+)$/.exec(cls);
  if (m) {
    const parts = m[1].split('-');
    const key = parts.length > 1 && RADIUS_SIDES.has(parts[0]) ? parts.slice(1).join('-') : m[1];
    if (!RADII.has(key)) return `no '${key}' radius in tailwind.config.ts`;
    return null;
  }
  m = /^shadow-(.+)$/.exec(cls);
  if (m) {
    if (m[1] === 'none' || SHADOWS.has(m[1])) return null;
    return `no '${m[1]}' shadow in tailwind.config.ts`;
  }
  return null;
}

/** Failures on one line of (comment-stripped) source. Only string and
 *  template literal contents are read, so a variable called `rounded` in
 *  code is never a class. `drop-shadow-*` never matches: the class token
 *  must START with rounded/shadow once its variants are removed. */
export function radiusShadowFailures(line) {
  const out = [];
  const literal = /(["'`])((?:\\.|(?!\1).)*)\1/g;
  for (const lit of line.matchAll(literal)) {
    // a template literal's `${...}` is code, not class text
    const body = lit[2].replace(/\$\{[^}]*\}/g, ' ');
    for (const word of body.split(/\s+/)) {
      if (!word) continue;
      const cls = word.split(':').pop();
      if (!/^(rounded|shadow)(-|$)/.test(cls)) continue;
      const why = badRadiusShadow(cls);
      if (why) out.push({ word, why });
    }
  }
  return out;
}

/** Blank out `//` and `/* … *\/` comments, newlines and everything else
 *  preserved, so line numbers stay accurate. Prose like "the separator is
 *  border-strong" reads as a Tailwind class to a word-shaped regex; a
 *  comment can never compile to a utility, so it is not this check's
 *  business. The literal-colour PATTERN check above deliberately keeps
 *  scanning raw lines — unrelated, unchanged behaviour. */
export function stripComments(text) {
  let out = '';
  let i = 0;
  let inBlock = false;
  while (i < text.length) {
    if (inBlock) {
      const end = text.indexOf('*/', i);
      if (end === -1) { out += text.slice(i).replace(/[^\n]/g, ' '); break; }
      out += text.slice(i, end + 2).replace(/[^\n]/g, ' ');
      i = end + 2;
      inBlock = false;
      continue;
    }
    const blockStart = text.indexOf('/*', i);
    const lineStart = text.indexOf('//', i);
    if (blockStart === -1 && lineStart === -1) { out += text.slice(i); break; }
    if (lineStart !== -1 && (blockStart === -1 || lineStart < blockStart)) {
      const nl = text.indexOf('\n', lineStart);
      out += text.slice(i, lineStart);
      if (nl === -1) { out += text.slice(lineStart).replace(/[^\n]/g, ' '); break; }
      out += text.slice(lineStart, nl).replace(/[^\n]/g, ' ');
      i = nl;
      continue;
    }
    out += text.slice(i, blockStart);
    i = blockStart;
    inBlock = true;
  }
  return out;
}

const literalFailures = [];
const tokenFailures = [];

function walk(dir) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (relative(SRC, path) === 'themes') continue;
      walk(path);
      continue;
    }
    if (!/\.(tsx?|css)$/.test(entry)) continue;
    const rel = relative(SRC, path);
    const text = readFileSync(path, 'utf8');
    const lines = text.split('\n');
    lines.forEach((line, i) => {
      if (PATTERN.test(line)) {
        literalFailures.push(`${rel}:${i + 1}  ${line.trim().slice(0, 90)}`);
      }
    });
    // Tailwind utility strings live in component code, not hand-written
    // CSS (no @apply anywhere in this app) — .css files are skipped here
    // so real CSS property names like `outline-color:`/`border-color:`
    // never get read as a `outline-`/`border-` Tailwind utility.
    if (!/\.tsx?$/.test(entry)) continue;
    const cleanedLines = stripComments(text).split('\n');
    cleanedLines.forEach((line, i) => {
      for (const { prefix, suffix, word } of colorTokensOnLine(line)) {
        if (!isValidSuffix(prefix, suffix)) {
          tokenFailures.push(`${rel}:${i + 1}  '${word}' — no '${suffix}' token in tailwind.config.ts`);
        }
      }
      for (const { word, why } of radiusShadowFailures(line)) {
        tokenFailures.push(`${rel}:${i + 1}  '${word}' — ${why}`);
      }
    });
  }
}

const invokedDirectly = process.argv[1]
  && import.meta.url === new URL(`file://${process.argv[1]}`).href;

if (invokedDirectly) {
  main();
}

function main() {
  walk(SRC);

  if (literalFailures.length || tokenFailures.length) {
    if (literalFailures.length) {
      console.error('literal colours outside src/themes/ (use theme variables):');
      for (const f of literalFailures) console.error('  ' + f);
    }
    if (tokenFailures.length) {
      console.error('colour utilities naming a token that does not exist (compiles to nothing):');
      for (const f of tokenFailures) console.error('  ' + f);
    }
    process.exit(1);
  }
  console.log(`lint-colors: clean (${TOKENS.size} tokens, ${ROLES.size} type roles)`);
}
