#!/usr/bin/env node
/**
 * Tokens-only type (frontend-arch §5.5). A literal font size anywhere in
 * src/ fails the build, because a user-facing zoom preference is only
 * possible while every size in the app derives from `--type-base`. One
 * stray `fontSize: 12` is a line of text that refuses to zoom.
 *
 * Caught: a `font-size:` declaration with a unit, a `fontSize` style or
 * config value that is a bare number or a quoted length, and Tailwind
 * arbitrary values (`text-[13px]`). Also caught: `text-xs`/`text-sm`/etc,
 * which no longer exist — the config replaces Tailwind's fontSize scale
 * rather than extending it, so those silently do nothing.
 *
 * Also caught (the gap that let a `.work-design` scope re-declare the whole ramp
 * at 16/18/24/36px unnoticed): a literal length in any `--fs-*` / `--type-*`
 * custom property, ANY declaration of those properties outside `src/index.css`
 * or outside its three sanctioned scopes (`:root`, `.doc-prose`,
 * `.vori-pad-zoom`), a `font-size` whose value is a length, a calc() of one or
 * a size keyword, and a `font:` shorthand that carries a size.
 *
 * The allowlist below is for glyphs sized by geometry rather than by
 * type role: the orbital instrument's SVG labels live in the viewBox's
 * user units, and its nucleus face is measured off the dial radius so it
 * stays inside a circle that zooms with the instrument. Both scale with
 * their diagram, which is the behaviour that matters; neither is text
 * anybody reads a sentence of. Add to it only for the same reason, and
 * say which geometry the number comes from.
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { tokenSets } from './design-tokens.mjs';

const SRC = new URL('../src', import.meta.url).pathname;

/** The six roles, read from tailwind.config.ts rather than retyped — the
 *  same single extraction lint-colors and the save-time surface check use
 *  (design §3.6.5.1). Adding a seventh role to the config would otherwise
 *  leave this script telling people about six. */
const { ROLES } = tokenSets();

const PATTERNS = [
  // font-size: 13px / 0.8rem / 1em  (a var() or inherit is fine)
  /font-size:\s*[-.\d]+(px|rem|em|pt|%)/,
  // Any fontSize at all. A bare number is the obvious case, but
  // `const FS = 7 … fontSize={FS}` is the same hardcode with a name in
  // front of it, so the identifier form has to fail too — which is what
  // makes ALLOW below load-bearing rather than decorative. Lines that
  // resolve through the system are let back in by SOURCED_FROM_TOKEN.
  /fontSize\s*[:=]/,
  // text-[13px] and friends
  /\btext-\[[^\]]*\d/,
  // Tailwind's own scale, which this config deliberately does not define
  /\btext-(xs|sm|base|lg|xl|[2-9]xl)\b/,
];

/** A size that came out of the system is not a hardcode, however it is
 *  spelled — `typeSize(role)` for the library config objects, and a
 *  `var(--fs-*)` reference for the probe in app/type.ts that measures
 *  them. */
const SOURCED_FROM_TOKEN = /typeSize\(|var\(--fs-/;

/** file → the exempt lines, with the geometry each number comes from */
const ALLOW = {
  'components/Orbital.tsx': {
    reason: "SVG label type in the instrument's own zooming viewBox: the "
      + "size is the real `text-label` role (typeSize('label'), read once "
      + 'into tagFsPx), converted into the instrument\'s user units via '
      + 'u() so the rendered pixel size stays fixed while the diagram '
      + 'around it grows or shrinks — the opposite of a hardcode.',
    match: /fontSize=\{u\(tagFsPx\)\}/,
  },
  'components/Face.tsx': {
    reason: "the face's geometry escape hatch: Orbital sizes the nucleus "
      + 'face off the dial radius to keep it inside a circle that zooms. '
      + 'Every other caller passes a role instead.',
    match: /fontSize: px,/,
  },
  'components/GinuLockup.tsx': {
    reason: "the beta badge is logo artwork, sized by the approved mock's "
      + 'geometry (8px at scale 1) rather than by a reading role; it still '
      + 'multiplies --type-scale, so it zooms with everything else.',
    match: /fontSize: 'calc\(6\.4px \* var\(--type-scale\)\)'/,
  },
};

/** The only file that may define the ramp, and the only scopes in it. */
const RAMP_FILE = 'index.css';
const RAMP_SCOPES = new Set([':root', '.doc-prose', '.vori-pad-zoom']);
const RAMP_PROP = /^--(fs-[a-z]+|type-[a-z]+)$/;
const LENGTH = /\d(px|rem|em|pt|%|vw|vh|vmin|vmax|ch|ex|cm|mm|in|pc|cqw|cqh)\b|\d\s*%/;
const SIZE_KEYWORD = /\b(xx-small|x-small|small|medium|large|x-large|xx-large|xxx-large|smaller|larger)\b/;

/** Blank comments out, keeping newlines so line numbers survive. */
function stripComments(text) {
  return text.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '));
}

/**
 * CSS pass: walk declarations with the enclosing selector, so a custom
 * property is judged by where it is declared, not just what it says.
 */
export function scanCss(rel, text) {
  const out = [];
  const src = stripComments(text);
  const stack = [];
  let buf = '';
  let line = 1;
  let declLine = 1;
  const decl = (raw, ln) => {
    const m = raw.match(/^\s*([-\w]+)\s*:\s*([\s\S]*?)\s*$/);
    if (!m) return;
    const [, prop, value] = m;
    const scope = stack.length ? stack[stack.length - 1] : '';
    const at = (why) => out.push(`${rel}:${ln}  ${prop}: ${value.replace(/\s+/g, ' ').slice(0, 70)}  — ${why}`);
    if (RAMP_PROP.test(prop)) {
      if (rel !== RAMP_FILE) return at('the type ramp is defined only in src/index.css');
      if (!RAMP_SCOPES.has(scope)) return at(`re-declared in "${scope}"; only ${[...RAMP_SCOPES].join(', ')} may`);
      if (prop !== '--type-base' && LENGTH.test(value)) return at('a role is derived from --type-base, never a length');
      return;
    }
    if (prop === 'font-size') {
      if (LENGTH.test(value) || SIZE_KEYWORD.test(value)) at('use a type role, var(--fs-*)');
    } else if (prop === 'font') {
      const head = value.split(/\s*,\s*/)[0];
      if (LENGTH.test(head) || SIZE_KEYWORD.test(head)) at('a font shorthand must not carry a size');
    }
  };
  for (const ch of src) {
    if (ch === '\n') line++;
    if (ch === '{') {
      stack.push(buf.trim().replace(/\s+/g, ' '));
      buf = '';
      declLine = line;
    } else if (ch === '}') {
      decl(buf, declLine);
      stack.pop();
      buf = '';
      declLine = line;
    } else if (ch === ';') {
      decl(buf, declLine);
      buf = '';
      declLine = line;
    } else {
      if (!buf.trim() && ch.trim()) declLine = line;
      buf += ch;
    }
  }
  return out;
}

/** TS/TSX pass: the line patterns above plus ramp properties set inline. */
export function scanSource(rel, text) {
  const out = [];
  const allow = ALLOW[rel];
  text.split('\n').forEach((line, i) => {
    const hit = PATTERNS.some((p) => p.test(line))
      || /['"`]--(fs-[a-z]+|type-(base|ratio))['"`]?\s*:/.test(line)
      || /\bfont-size\s*:\s*[^;'"`]*(\d(px|rem|em|pt|%)|\b(small|medium|large|smaller|larger)\b)/.test(line)
      || /\bfont-size=/.test(line);
    if (!hit) return;
    if (SOURCED_FROM_TOKEN.test(line)) return;
    if (allow?.match.test(line)) return;
    out.push(`${rel}:${i + 1}  ${line.trim().slice(0, 90)}`);
  });
  return out;
}

export function scanTree(src) {
  const failures = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir)) {
      const path = join(dir, entry);
      if (statSync(path).isDirectory()) { walk(path); continue; }
      if (!/\.(tsx?|css|jsx?|mjs|html|svg)$/.test(entry)) continue;
      const rel = relative(src, path);
      const text = readFileSync(path, 'utf8');
      failures.push(...(rel.endsWith('.css') ? scanCss(rel, text) : scanSource(rel, text)));
    }
  };
  walk(src);
  return failures;
}

function main() {
  const i = process.argv.indexOf('--src');
  const failures = scanTree(i > 0 ? process.argv[i + 1] : SRC);
  if (failures.length) {
    console.error('hardcoded font sizes in src/ (use a type role — frontend-arch §5.5):');
    for (const f of failures) console.error('  ' + f);
    console.error('\n  roles: ' + [...ROLES].map((r) => `text-${r}`).join(' · '));
    console.error('  a library that needs a number: typeSize(role) from src/app/type.ts');
    process.exit(1);
  }
  console.log('lint-type: clean');
}

if (process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href) main();
