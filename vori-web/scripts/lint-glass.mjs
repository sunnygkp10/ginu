#!/usr/bin/env node
/**
 * Frosted glass is one rule in one file (design-system redesign §4.5): a
 * `backdrop-filter` may be written only in src/glass.css, where it sits inside
 * the @supports block and is switched by `data-glass`. Anywhere else in src/
 * (a stylesheet, a class, an inline style, a config object) it fails, so a
 * component can never frost itself outside `Sheet level="overlay"`.
 *
 * Two older, deliberate uses are listed in ALLOW with the reason each is not glass.
 *
 *   node scripts/lint-glass.mjs [--src <dir>]
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = new URL('.', import.meta.url).pathname;

/** file (relative to src/) → declarations exempt and why */
export const ALLOW = {
  'app/glass.ts': [{ match: /CSS\.supports\(/, reason: 'feature detection: asking whether the engine can blur, not blurring' }],
  'glass.css': [{ match: /./, reason: 'the one glass rule' }],
  'index.css': [
    { match: /blur\(3px\)/, reason: 'the modal scrim softens the page behind it; it is a dim, not a see-through panel' },
    { match: /blur\(18px\) saturate\(1\.25\)/, reason: "the scratchpad's document card, an existing pad surface that is not an overlay" },
  ],
};

const BACKDROP = /(?:-webkit-)?backdrop-?filter|backdropFilter|backdrop-blur|backdrop-saturate/;

export function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) { if (name !== 'node_modules') walk(p, out); }
    else if (/\.(css|tsx?|mjs)$/.test(name) && !/\.test\.[tj]sx?$/.test(name)) out.push(p);
  }
  return out;
}

export function check(srcDir) {
  const problems = [];
  for (const file of walk(srcDir)) {
    const rel = relative(srcDir, file).split(sep).join('/');
    if (rel.startsWith('themes/')) continue;
    const allow = ALLOW[rel] ?? [];
    readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
      if (!BACKDROP.test(line)) return;
      const trimmed = line.trim();
      if (/^(\/\/|\/?\*)/.test(trimmed)) return; // a comment that names it
      if (allow.some((a) => a.match.test(line))) return;
      problems.push(`${rel}:${i + 1}: ${trimmed}`);
    });
  }
  return problems;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const at = process.argv.indexOf('--src');
  const src = at > 0 ? process.argv[at + 1] : join(HERE, '..', 'src');
  const problems = check(src);
  if (problems.length) {
    console.error('lint-glass: backdrop-filter outside src/glass.css:\n' + problems.map((p) => '  ' + p).join('\n'));
    console.error('Frost an overlay by rendering <Sheet level="overlay">; glass.css does the rest.');
    process.exit(1);
  }
  console.log('lint-glass: ok');
}
