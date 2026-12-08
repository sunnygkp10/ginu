#!/usr/bin/env node
/**
 * Phase 12 codemod for stylesheets: every padding, margin and gap length
 * becomes the nearest `--space-*` step (frontend-arch §5.5.4).
 *
 *   node scripts/codemods/space-css-codemod.mjs [--dry] <file.css> ...
 *
 * Rounding: to the nearest step; a tie goes to the SMALLER step (nothing
 * gets looser), except two: 10px -> 8 (sm) in padding and
 * 12 (md) in margin and gap; 14px -> 16 (lg) in padding and 12 (md) in
 * margin and gap. 0 and auto stay. A negative length becomes
 * calc(var(--space-x) * -1). Anything it will not guess at (em, %, calc,
 * a length over 36px that is not a multiple of 32, which is a column or an indent rather than a gap) is
 * printed and left alone, for a human to decide.
 */
import { readFileSync, writeFileSync } from 'node:fs';

const STEPS = [[2, '3xs'], [4, '2xs'], [6, 'xs'], [8, 'sm'], [12, 'md'], [16, 'lg'], [20, 'xl'], [24, '2xl'], [32, '3xl']];
const PROP = /(^|[;{\s])((?:padding|margin)(?:-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?)?|gap|row-gap|column-gap)(\s*:\s*)([^;}]+)/g;

export function snap(px, prop) {
  const between = !prop.startsWith('padding');
  if (px === 10) return between ? 'md' : 'sm';
  if (px === 14) return between ? 'md' : 'lg';
  let best = STEPS[0];
  for (const s of STEPS) if (Math.abs(s[0] - px) < Math.abs(best[0] - px)) best = s;
  return best[1];
}

/** one value token -> [replacement, why-not] */
function convert(tok, prop) {
  if (tok === '0' || tok === 'auto' || tok === '!important' || /^var\(--space-/.test(tok)) return [tok];
  const m = tok.match(/^(-?)(\d*\.?\d+)px$/);
  if (!m) return [tok, `\`${tok}\` is not a px length`];
  const px = Number(m[2]);
  if (px === 0) return ['0'];
  // an exact multiple of the largest step is written as one (64px -> 3xl * 2)
  if (px > 36 && px % 32 === 0 && !m[1]) return [`calc(var(--space-3xl) * ${px / 32})`];
  if (px > 36) return [tok, `${tok} is wider than a spacing step`];
  const name = snap(px, prop);
  return [m[1] ? `calc(var(--space-${name}) * -1)` : `var(--space-${name})`];
}

export function transform(text, report = []) {
  return text.replace(PROP, (all, pre, prop, colon, value) => {
    // leave comments' contents and @apply alone: this only sees declarations
    const parts = value.trim().split(/\s+(?![^(]*\))/);
    const out = parts.map((t) => {
      const [r, why] = convert(t, prop);
      if (why) report.push(`${prop}: ${value.trim()}  — ${why}`);
      return r;
    });
    const trail = value.match(/\s*$/)[0];
    return `${pre}${prop}${colon}${out.join(' ')}${trail}`;
  });
}

const args = process.argv.slice(2);
if (args.length && import.meta.url === new URL(`file://${process.argv[1]}`).href) {
  const dry = args.includes('--dry');
  for (const f of args.filter((a) => !a.startsWith('--'))) {
    const text = readFileSync(f, 'utf8');
    // keep comments untouched
    const comments = [];
    const masked = text.replace(/\/\*[\s\S]*?\*\//g, (c) => { comments.push(c); return `\u0000${comments.length - 1}\u0000`; });
    const report = [];
    const next = transform(masked, report).replace(/\u0000(\d+)\u0000/g, (_, i) => comments[Number(i)]);
    if (!dry && next !== text) writeFileSync(f, next);
    let n = 0; for (const _ of masked.matchAll(PROP)) n++;
    console.log(`${f}: ${n} spacing declarations${next !== text ? ' rewritten' : ''}`);
    for (const r of report) console.log(`  left: ${r}`);
  }
}
