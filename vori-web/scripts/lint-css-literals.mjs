#!/usr/bin/env node
/**
 * Radius, elevation, weight and disabled opacity are tokens (frontend-arch
 * §5.5.2), so a stylesheet or an inline style may not write them as
 * literals. Over every non-theme .css file and every .tsx/.ts style object:
 *
 *   border-radius   var(--radius-*), 0, 50% or inherit. Nothing else.
 *   box-shadow      var(--shadow-*), var(--elev-*), none, or an edge (`inset ...`, or a
 *                   spread-only ring `0 0 0 Npx ...`) for a selection or focus
 *                   mark, built only from lengths and var() colours.
 *   font-weight     400, 500 or 600 (or normal / inherit).
 *   opacity         inside a `:disabled` rule, var(--disabled-opacity).
 *
 * Literal colours are lint-colors' job, not this one's. A real exception goes
 * in ALLOW below with the reason it is one.
 *
 *   node scripts/lint-css-literals.mjs [--src <dir>]
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = new URL('.', import.meta.url).pathname;

/** file (relative to src/) → exempt declarations and the reason each is one */
export const ALLOW = {
  'index.css': [
    {
      match: /box-shadow:\s*0 0 0 9999px color-mix/,
      reason: "the tour coach mark's spotlight: the shadow is a 9999px spread "
        + "that dims everything outside the highlighted element. It is a scrim, "
        + 'not an elevation, so no --shadow-* role describes it.',
    },
  ],
};

const RADIUS_OK = /^(var\(--radius-[\w-]+\)|0|0px|50%|inherit)$/;
const WEIGHTS_OK = new Set(['400', '500', '600', 'normal', 'inherit']);

/** split on whitespace and `/` that sit outside parentheses */
function tokens(value) {
  const out = [];
  let depth = 0;
  let cur = '';
  for (const ch of value) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (depth === 0 && /[\s/]/.test(ch)) { if (cur) out.push(cur); cur = ''; continue; }
    cur += ch;
  }
  if (cur) out.push(cur);
  return out;
}

/** split on commas outside parentheses */
function commaParts(value) {
  const out = [];
  let depth = 0;
  let cur = '';
  for (const ch of value) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (ch === ',' && depth === 0) { out.push(cur.trim()); cur = ''; continue; }
    cur += ch;
  }
  out.push(cur.trim());
  return out;
}

const LENGTH = /^-?\d*\.?\d+(px|rem|em)?$/;

/** why a value is wrong, or null when it is fine */
export function check(prop, value, disabledRule = false) {
  const v = value.trim().replace(/\s*!important$/, '');
  if (/^border(-\w+){0,2}-radius$/.test(prop)) {
    const bad = tokens(v).find((t) => !RADIUS_OK.test(t));
    return bad ? `radius \`${bad}\` is not a role: use var(--radius-control), var(--radius-sheet), var(--radius-raised), var(--radius-surface) or var(--radius-pill)` : null;
  }
  if (prop === 'box-shadow') {
    if (v === 'none' || v === 'inherit') return null;
    for (const part of commaParts(v)) {
      if (/^var\(--(shadow|elev)-[\w-]+\)$/.test(part)) continue;
      // an edge (inset, or a spread-only ring) is a selection or focus mark,
      // not an elevation: allowed when it is lengths and var() colours alone
      if (/^inset\s/.test(part) || /^0 0 0 \d+px\s/.test(part)) {
        const loose = tokens(part.replace(/^inset\s+/, '')).find((t) => !LENGTH.test(t) && !/^var\(--[\w-]+\)$/.test(t));
        if (!loose) continue;
      }
      return `box-shadow \`${part}\` is not a role: use var(--shadow-*), var(--elev-*), or an inset edge built from var() colours`;
    }
    return null;
  }
  if (prop === 'font-weight') {
    return WEIGHTS_OK.has(v) ? null : `font-weight \`${v}\`: Ginu has two weights, 500 and 600 (400 for body)`;
  }
  if (prop === 'opacity' && disabledRule) {
    return v === 'var(--disabled-opacity)' ? null : '`opacity` in a :disabled rule must be var(--disabled-opacity)';
  }
  return null;
}

const lineOf = (text, index) => text.slice(0, index).split('\n').length;

function blank(m) { return m.replace(/[^\n]/g, ' '); }

/** [{ line, text, why }] for one stylesheet */
export function scanCss(text) {
  const clean = text.replace(/\/\*[\s\S]*?\*\//g, blank);
  const hits = [];
  for (const block of clean.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
    const selector = block[1].trim();
    const disabledRule = commaParts(selector).some((s) => /:disabled$/.test(s));
    const bodyStart = block.index + block[0].indexOf('{') + 1;
    let offset = 0;
    for (const decl of block[2].split(';')) {
      const at = bodyStart + offset;
      offset += decl.length + 1;
      const m = decl.match(/^\s*([\w-]+)\s*:\s*([\s\S]+)$/);
      if (!m) continue;
      const why = check(m[1].toLowerCase(), m[2], disabledRule);
      if (why) {
        hits.push({ line: lineOf(clean, at + decl.search(/\S/)), text: `${m[1]}: ${m[2].trim()}`, why });
      }
    }
  }
  return hits;
}

const CAMEL = { borderRadius: 'border-radius', boxShadow: 'box-shadow', fontWeight: 'font-weight' };

/** [{ line, text, why }] for one .ts/.tsx file: every style-object key */
export function scanTs(text) {
  const clean = text
    .replace(/\/\*[\s\S]*?\*\//g, blank)
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, (m, pre) => pre);
  const hits = [];
  for (const m of clean.matchAll(/\b(borderRadius|boxShadow|fontWeight)\s*:\s*([^,}\n]+)/g)) {
    const prop = CAMEL[m[1]];
    const raw = m[2].trim();
    let why = null;
    // every literal in the expression must be a role: strings and bare numbers
    const expr = raw.replace(/[!=]==?\s*('[^']*'|"[^"]*")/g, '');
    const literals = [...expr.matchAll(/'([^']*)'|"([^"]*)"|`([^`]*)`|(?<![\w.])(-?\d+\.?\d*)(?![\w.])/g)]
      .map((l) => l[1] ?? l[2] ?? l[3] ?? l[4]);
    for (const lit of literals) {
      // a bare number in JS is px for radius and a plain weight for fontWeight
      const css = prop === 'border-radius' && /^\d/.test(lit) && lit !== '0' ? `${lit}px` : lit;
      const w = check(prop, css);
      if (w) { why = w; break; }
    }
    if (why) hits.push({ line: lineOf(clean, m.index), text: `${m[1]}: ${raw}`, why });
  }
  return hits;
}

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (entry === 'themes') continue;
      walk(path, out);
      continue;
    }
    if (/\.test\.tsx?$/.test(entry) || !/\.(css|tsx?)$/.test(entry)) continue;
    out.push(path);
  }
  return out;
}

/** every failure under src, as printable lines, allowlist applied */
export function scanTree(src) {
  const failures = [];
  for (const path of walk(src)) {
    const rel = relative(src, path).split(sep).join('/');
    const allow = ALLOW[rel] ?? [];
    const text = readFileSync(path, 'utf8');
    const hits = path.endsWith('.css') ? scanCss(text) : scanTs(text);
    for (const h of hits) {
      const decl = `${h.text.split(':')[0]}: ${h.text.slice(h.text.indexOf(':') + 1).trim()}`;
      if (allow.some((a) => a.match.test(decl))) continue;
      failures.push(`${rel}:${h.line}  ${h.text.slice(0, 90)}  — ${h.why}`);
    }
  }
  return failures;
}

function main() {
  const args = process.argv.slice(2);
  const i = args.indexOf('--src');
  const src = i >= 0 ? args[i + 1] : join(HERE, '../src');
  const failures = scanTree(src);
  if (failures.length) {
    console.error('lint-css-literals: radius, shadow, weight and disabled opacity are tokens (frontend-arch §5.5.2):');
    for (const f of failures) console.error('  ' + f);
    process.exit(1);
  }
  console.log('lint-css-literals: clean');
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) main();
