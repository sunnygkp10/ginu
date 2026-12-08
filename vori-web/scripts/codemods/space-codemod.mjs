#!/usr/bin/env node
/**
 * Phase 12 codemod: rewrite Tailwind's numeric spacing steps to the named
 * --space-* scale (frontend-arch §5.5.4).
 *
 *   node scripts/codemods/space-codemod.mjs gap   # gap, gap-x, gap-y, space-x, space-y
 *   node scripts/codemods/space-codemod.mjs pm    # padding, margin, scroll-padding, negative margins
 *   node scripts/codemods/space-codemod.mjs snap  # 2.5 / 3.5 / 7 / 10+ (the user's snap rules)
 *   add --dry to only print counts, --dir=<folder under src> to limit a run
 *
 * Variant prefixes are kept (`md:gap-3` -> `md:gap-md`). `0` and `px` are
 * already legal and untouched; arbitrary values are reported, never rewritten.
 */
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { GAP_FAMILIES, PM_FAMILIES, RE, SCALE } from './space-utils.mjs';

const SRC = new URL('../../src', import.meta.url).pathname;
const mode = process.argv[2];
const dry = process.argv.includes('--dry');
// --dir=screens limits a run to src/screens (the snap lands one top-level folder per commit)
const only = process.argv.find((a) => a.startsWith('--dir='))?.slice(6);

// snap: 10px -> 8 (sm) inside a control or chip,
// 12 (md) between blocks; 14px -> 12 (md) in a gap, 16 (lg) as container
// padding. Padding on a control is the common case, so: p* -> sm / lg,
// gap/space/m* -> md. 28px -> 2xl; 40px and up -> 3xl.
const SNAP_PM = { '2.5': 'sm', '3.5': 'lg', '7': '2xl', '10': '3xl', '12': '3xl', '16': '3xl', '20': '3xl', '24': '3xl' };
const SNAP_GAP = { '2.5': 'md', '3.5': 'md', '7': '2xl', '10': '3xl', '12': '3xl', '16': '3xl', '20': '3xl', '24': '3xl' };

const families = mode === 'gap' ? GAP_FAMILIES
  : mode === 'pm' ? PM_FAMILIES
  : mode === 'snap' ? [...GAP_FAMILIES, ...PM_FAMILIES] : null;
if (!families) { console.error('mode: gap | pm | snap'); process.exit(2); }

function walk(dir, out = []) {
  for (const f of readdirSync(dir)) {
    const p = join(dir, f);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (/\.tsx?$/.test(p)) out.push(p);
  }
  return out;
}

const re = RE(families);
let changed = 0; const touched = new Set(); const skipped = {};
for (const file of walk(only ? join(SRC, only) : SRC)) {
  const text = readFileSync(file, 'utf8');
  const next = text.replace(re, (all, variants, neg, fam, step) => {
    let name;
    if (mode === 'snap') {
      // between-block spacing (gap, space-*, margins) -> md; padding -> sm / lg
      const between = fam.startsWith('gap') || fam.startsWith('space') || fam.startsWith('m')
        || fam.startsWith('scroll-m');
      name = (between ? SNAP_GAP : SNAP_PM)[step];
    } else name = SCALE[step];
    if (!name) { if (step !== '0' && step !== 'px' && !(mode === 'snap')) skipped[step] = (skipped[step] || 0) + 1; return all; }
    changed++; touched.add(file);
    return `${variants}${neg}${fam}-${name}`;
  });
  if (next !== text && !dry) writeFileSync(file, next);
}
console.log(`${mode}: ${changed} rewrites in ${touched.size} files`
  + (Object.keys(skipped).length ? ` (left: ${JSON.stringify(skipped)})` : ''));
