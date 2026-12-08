#!/usr/bin/env node
/**
 * `text-label` is the uppercase role (frontend-arch §5.5.1): a class string
 * that sets it must also set `uppercase`. The exceptions are the components
 * that decide casing for everyone else: Tag (and Count, beside it) and
 * NavBadge.
 *
 * About 250 strings broke this rule before the lint existed, and fixing each
 * is a visible change (add `uppercase`, or grow the text to `text-body`), so
 * the rule runs as a RATCHET against scripts/lint-label.baseline.json, a
 * per-file count of the strings still breaking it:
 *
 *   - a file whose count rises, or a file not in the baseline that has any,
 *     fails the build, and the offending lines are named;
 *   - a file whose count falls prints a reminder to lower the baseline
 *     (`node scripts/lint-label.mjs --update`); it does not fail.
 *
 * Burning the baseline down to zero is a separate job. The count may never
 * grow in the meantime.
 *
 * What counts as a class string: any quoted string or template literal in a
 * .ts/.tsx file (comments stripped, tests skipped) holding a `text-label`
 * token, bare or behind a variant (`md:text-label`). It is a scan, not a
 * parser: a template whose `${}` branch holds `uppercase` passes as a whole.
 */

import { readFileSync, readdirSync, statSync, writeFileSync, existsSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = new URL('.', import.meta.url).pathname;

/** Files that decide casing for everyone else. Paths relative to src/. */
export const EXEMPT = new Set(['components/Tag.tsx', 'components/NavBadge.tsx']);

const STRING = /"(?:[^"\\]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`/g;

function stripComments(text) {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, ' '))
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, (m, pre) => pre);
}

function hasLabel(str) {
  return str.split(/\s+/).some((t) => t === 'text-label' || t.endsWith(':text-label'));
}
function hasUppercase(str) {
  return str.split(/\s+/).some((t) => t === 'uppercase' || t.endsWith(':uppercase'));
}

/** The 1-based lines of every class string with `text-label` and no `uppercase`. */
export function scan(text) {
  const clean = stripComments(text);
  const hits = [];
  for (const m of clean.matchAll(STRING)) {
    const body = m[0].slice(1, -1);
    if (!hasLabel(body) || hasUppercase(body)) continue;
    hits.push(clean.slice(0, m.index).split('\n').length);
  }
  return hits;
}

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) { walk(path, out); continue; }
    if (!/\.tsx?$/.test(entry) || /\.test\.tsx?$/.test(entry)) continue;
    out.push(path);
  }
  return out;
}

/** file (relative to src/) → offending lines, files with none omitted */
export function scanTree(src) {
  const found = {};
  for (const path of walk(src)) {
    const rel = relative(src, path);
    if (EXEMPT.has(rel)) continue;
    const hits = scan(readFileSync(path, 'utf8'));
    if (hits.length) found[rel] = hits;
  }
  return found;
}

/** { failures, shrunk } for a scan against a baseline of file → count */
export function compare(found, baseline) {
  const failures = [];
  const shrunk = [];
  for (const [file, lines] of Object.entries(found)) {
    const allowed = baseline[file];
    if (allowed === undefined) {
      failures.push(`${file}: new file with ${lines.length} text-label string(s) lacking uppercase (line ${lines.join(', ')})`);
    } else if (lines.length > allowed) {
      failures.push(`${file}: ${lines.length} text-label string(s) lacking uppercase, baseline allows ${allowed} (lines ${lines.join(', ')})`);
    } else if (lines.length < allowed) {
      shrunk.push(`${file}: ${allowed} -> ${lines.length}`);
    }
  }
  for (const [file, allowed] of Object.entries(baseline)) {
    if (!(file in found) && allowed > 0) shrunk.push(`${file}: ${allowed} -> 0`);
  }
  return { failures, shrunk };
}

function main() {
  const args = process.argv.slice(2);
  const opt = (name, fallback) => {
    const i = args.indexOf(name);
    return i >= 0 ? args[i + 1] : fallback;
  };
  const src = opt('--src', join(HERE, '../src'));
  const baselinePath = opt('--baseline', join(HERE, 'lint-label.baseline.json'));
  const found = scanTree(src);

  if (args.includes('--update')) {
    const counts = Object.fromEntries(Object.entries(found).map(([f, l]) => [f, l.length]).sort(([a], [b]) => a.localeCompare(b)));
    writeFileSync(baselinePath, JSON.stringify(counts, null, 2) + '\n');
    console.log(`lint-label: baseline written, ${Object.keys(counts).length} files, ${Object.values(counts).reduce((a, b) => a + b, 0)} strings`);
    return;
  }

  const baseline = existsSync(baselinePath) ? JSON.parse(readFileSync(baselinePath, 'utf8')) : {};
  const { failures, shrunk } = compare(found, baseline);
  if (failures.length) {
    console.error('lint-label: `text-label` is the uppercase role. Add `uppercase`, or use `text-body`.');
    for (const f of failures) console.error('  ' + f);
    process.exit(1);
  }
  if (shrunk.length) {
    console.log('lint-label: fewer offenders than the baseline. Lower it: node scripts/lint-label.mjs --update');
    for (const s of shrunk) console.log('  ' + s);
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) main();
