#!/usr/bin/env node
/**
 * Spacing is a token (frontend-arch §5.5.4). Padding, margin, gap and
 * space-between come from the nine `--space-*` steps and nothing else, so a
 * screen's rhythm can only be moved in one place.
 *
 * .tsx / .ts   a padding, margin, gap or space utility whose suffix is not a
 *              scale name, `0`, `px`, `auto` or `reverse` fails: `p-2`,
 *              `gap-2.5`, `-mx-3`, `mt-[7px]`. Tailwind's default numeric
 *              scale no longer compiles (tailwind.config.ts), so a miss is a
 *              layout collapse as well as a lint failure.
 * .css         `padding`, `margin`, `gap`, `row-gap`, `column-gap` and their
 *              longhands must be var(--space-*), 0 or auto — or a calc() made of
 *              those and plain numbers (`calc(var(--space-3xl) * 2)`, a negative
 *              `calc(var(--space-sm) * -1)`). `padding: 9px 11px` fails.
 *
 * Width, height, inset, translate and size utilities are sizing, not
 * spacing, and are not looked at: `w-4 h-9 top-2` pass. Test files are
 * skipped: they assert on class names and carry ids that look like them.
 *
 * A real arbitrary value goes in ALLOW below with the reason it is one.
 *
 *   node scripts/lint-space.mjs [--src <dir>]
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { readTokens } from './design-tokens.mjs';

const HERE = new URL('.', import.meta.url).pathname;

/** the scale's names, read from index.css so there is one list */
export const STEPS = new Set(readTokens().spacing.map((s) => s.replace('--space-', '')));

/** file (relative to src/) → exempt arbitrary values, each with its reason */
export const ALLOW = {
  'app/App.tsx': [
    { value: 'pb-[var(--phone-tabbar-h,112px)]',
      reason: 'the phone tab bar is a measured height (--phone-tabbar-h); the main pane clears exactly that, '
        + 'which no fixed step can say.' },
  ],
  'scratchpad/renderers.tsx': [
    { value: 'pr-[64px]',
      reason: 'a code block reserves room on the right for the absolutely-positioned copy button '
        + '(about 60px with its label); a 32px step would put code under it.' },
  ],
  'scratchpad/MarkdownView.tsx': [
    { value: 'pr-[64px]', reason: 'same copy-button clearance as renderers.tsx.' },
  ],
  'screens/memory/MemoryScreen.tsx': [
    { value: 'pl-[22px]',
      reason: 'a file row indents past the ▾/▸ disclosure glyph and its space on the row above; the number '
        + 'is the width of that glyph, not a gap.' },
  ],
  'screens/settings/Appearance.tsx': [
    { value: 'pb-[96px]',
      reason: 'the page ends with room to scroll the last card clear of the floating voice bar; a 32px step is '
        + 'shorter than the bar.' },
  ],
  'search/SearchDialog.tsx': [
    { value: 'pt-[15vh]',
      reason: 'the dialog sits a fraction of the viewport down, so it moves with the window height; '
        + 'a fixed step cannot.' },
  ],
  'components/CommandMenu.tsx': [
    { value: 'mt-[1px]', reason: 'a one-pixel optical nudge of a glyph against its label; there is no 1px step.' },
  ],
  'components/GinuLockup.tsx': [
    { value: '-ml-[7px]',
      reason: 'logo artwork: the beta badge tucks into the wordmark by a distance taken from the approved mock.' },
    { value: 'px-[2.4px]', reason: 'logo artwork: the beta badge padding, from the same mock x 0.8.' },
    { value: 'py-[0.8px]', reason: 'logo artwork: the beta badge padding, from the same mock x 0.8.' },
  ],
};

/** declaration exemptions in stylesheets: file → [{ match, reason }] */
export const CSS_ALLOW = {
  'screens/work/work.css': [
    { match: /^margin-bottom:\s*1em$/,
      reason: 'the paragraph gap in Work prose is one line of the reader\'s own text size, so it follows the '
        + 'type scale and zoom; a px step would not.' },
  ],
};

const FAMILIES = [
  'scroll-px', 'scroll-py', 'scroll-pt', 'scroll-pr', 'scroll-pb', 'scroll-pl', 'scroll-ps', 'scroll-pe', 'scroll-p',
  'scroll-mx', 'scroll-my', 'scroll-mt', 'scroll-mr', 'scroll-mb', 'scroll-ml', 'scroll-ms', 'scroll-me', 'scroll-m',
  'gap-x', 'gap-y', 'gap', 'space-x', 'space-y',
  'px', 'py', 'pt', 'pr', 'pb', 'pl', 'ps', 'pe', 'p',
  'mx', 'my', 'mt', 'mr', 'mb', 'ml', 'ms', 'me', 'm',
];

const UTILITY = new RegExp(
  `(?<![\\w\\-.\\[/])((?:[a-z0-9\\-_\\[\\]&>*=()]+:)*)(-?)(${FAMILIES.join('|')})-(\\[[^\\]\\s]+\\]|\\$\\{|[A-Za-z0-9.]+)`,
  'g');

const lineOf = (text, index) => text.slice(0, index).split('\n').length;
const blank = (m) => m.replace(/[^\n]/g, ' ');

/** why a suffix is wrong, or null */
function check(family, suffix) {
  if (suffix === '${') return 'a computed spacing class cannot be checked or compiled: choose between whole class names';
  if (STEPS.has(suffix) || suffix === '0' || suffix === 'px') return null;
  if (suffix === 'auto' && /^(m|scroll-m)/.test(family)) return null;
  if (suffix === 'reverse' && /^space-/.test(family)) return null;
  if (suffix.startsWith('[')) return `arbitrary value ${suffix}: use a step, or allowlist it with a reason in lint-space.mjs`;
  return `\`${suffix}\` is not a spacing step: use ${[...STEPS].join(' · ')}`;
}

/** [{ line, text, why }] for one .ts/.tsx file */
export function scanTsx(text) {
  const clean = text
    .replace(/\/\*[\s\S]*?\*\//g, blank)
    .replace(/(^|[^:'"`\\])\/\/[^\n]*/g, (m, pre) => pre + blank(m.slice(pre.length)));
  const hits = [];
  for (const m of clean.matchAll(UTILITY)) {
    const why = check(m[3], m[4]);
    if (why) hits.push({ line: lineOf(clean, m.index), text: `${m[2]}${m[3]}-${m[4]}`, why });
  }
  return hits;
}

const CSS_PROP = /(^|[;{\s])((?:padding|margin)(?:-(?:top|right|bottom|left|inline|block)(?:-(?:start|end))?)?|gap|row-gap|column-gap)\s*:\s*([^;}]+)/g;

/** split on whitespace outside parentheses */
function words(value) {
  const out = [];
  let depth = 0;
  let cur = '';
  for (const ch of value) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (depth === 0 && /\s/.test(ch)) { if (cur) out.push(cur); cur = ''; continue; }
    cur += ch;
  }
  if (cur) out.push(cur);
  return out;
}

/** why one stylesheet value word is wrong, or null */
function checkWord(w) {
  if (['0', 'auto', '!important', 'inherit', 'initial', 'unset'].includes(w)) return null;
  if (/^var\(--space-[\w-]+\)$/.test(w)) return null;
  if (/^calc\(/.test(w)) {
    // only steps, numbers and arithmetic: no px, no em
    const rest = w.replace(/var\(--space-[\w-]+\)/g, '').replace(/^calc/, '');
    if (/^[\d\s.+\-*/()]*$/.test(rest)) return null;
  }
  return `\`${w}\` is not a step: use var(--space-*), 0 or auto (or a calc() of steps)`;
}

/** [{ line, text, why }] for one stylesheet */
export function scanCss(text) {
  const clean = text.replace(/\/\*[\s\S]*?\*\//g, blank);
  const hits = [];
  for (const m of clean.matchAll(CSS_PROP)) {
    const value = m[3].trim();
    const bad = words(value).map(checkWord).find(Boolean);
    if (bad) {
      const at = m.index + m[1].length;
      hits.push({ line: lineOf(clean, at), text: `${m[2]}: ${value}`, why: bad });
    }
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
    if (/\.test\.tsx?$/.test(entry) || !/\.(tsx?|css)$/.test(entry)) continue;
    out.push(path);
  }
  return out;
}

/** every failure under src, as printable lines, allowlist applied */
export function scanTree(src) {
  const failures = [];
  for (const path of walk(src)) {
    const rel = relative(src, path).split(sep).join('/');
    const css = path.endsWith('.css');
    const allow = ALLOW[rel] ?? [];
    const cssAllow = CSS_ALLOW[rel] ?? [];
    for (const h of css ? scanCss(readFileSync(path, 'utf8')) : scanTsx(readFileSync(path, 'utf8'))) {
      if (css ? cssAllow.some((a) => a.match.test(h.text)) : allow.some((a) => a.value === h.text)) continue;
      failures.push(`${rel}:${h.line}  ${h.text}  — ${h.why}`);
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
    console.error('lint-space: padding, margin and gap are tokens (frontend-arch §5.5.4):');
    for (const f of failures) console.error('  ' + f);
    process.exit(1);
  }
  console.log('lint-space: clean');
}

if (process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href) main();
