#!/usr/bin/env node
/**
 * One divider (design-system redesign §4.2). A separator is drawn by
 * `Divider` or its `ROW_RULE` classes, in `--line`, short and centred. This
 * lint fails the two ways it gets written by hand, and the old names it
 * replaced:
 *
 *  1. A one-pixel one-sided border utility (`border-b`, `md:border-l`,
 *     `border-t-px`) or a `divide-x`/`divide-y`, in `--line` or in no colour at all (the
 *     default border colour is `--line`). Allowed: a one-sided border whose
 *     colour on the same line is `edge` (the outline of a surface docked to a
 *     screen edge) or a state, accent or transparent colour (a selection edge,
 *     a tab underline, a failed card's red edge). Width zero is always fine,
 *     and a 2px or wider bar (a blockquote, an indent rail) is a mark. A
 *     table's row rules on `<tr>`, `<th>` and `<td>` are its grid. `Sheet.tsx`
 *     owns surface outlines, the overlay's `--line` among them.
 *  2. The phase 1 bridge names, deleted in phase 14: `--border`,
 *     `--border-strong`, `--shadow-float`, `--shadow-sheet`, `--shadow-dialog`,
 *     `--shadow-panel`. In any file under src/, CSS included, outside themes'
 *     tests.
 *
 * Scope: classes in .ts/.tsx (rule 1), every source file (rule 2). Plain CSS
 * row borders in the settings, shell and work stylesheets are not rule 1's
 * business: they are not utilities.
 *
 *   node scripts/lint-dividers.mjs [--src <dir>]
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { stripComments } from './lint-colors.mjs';

const HERE = new URL('.', import.meta.url).pathname;

/** border colours that make a one-sided border something other than a separator */
const NOT_A_SEPARATOR = new Set([
  'edge', 'accent', 'accent-fill', 'accent-text', 'focus', 'error', 'ok', 'listening', 'thinking',
  'speaking', 'muted', 'ide', 'beta', 'transparent', 'current',
]);

const SIDE = /^border-(?:t|b|l|r|x|y|s|e)(?:-(px|\d+|\[[^\]]+\]))?$/;
const DIVIDE = /^divide-[xy](?:-(px|\d+|\[[^\]]+\]))?$/;
/** `border-l-accent`, `border-accent`, `md:border-t-error` → the colour name */
const COLOUR = /^(?:border(?:-(?:t|b|l|r|x|y|s|e))?|divide)-([a-z][\w-]*)$/;
const RETIRED = /--(?:border(?:-strong)?|shadow-(?:float|sheet|dialog|panel))(?![\w-])/;

const strip = (tok) => tok.replace(/^!?(?:[^:\s]+:)*/, '').replace(/^!/, '');

/** Problems on one line of a .ts/.tsx file (comments already blanked). */
export function lineProblems(line) {
  // a table's own row rules are its grid, drawn by the cells, not a layout separator
  if (/<(?:th|td|tr)\b/.test(line)) return [];
  const words = line.split(/[\s"'`{}()$,;]+/).filter(Boolean);
  const bare = words.map(strip);
  const colours = bare.map((w) => COLOUR.exec(w)?.[1]).filter((c) => c && !SIDE.test(`border-${c}`));
  const excused = colours.some((c) => NOT_A_SEPARATOR.has(c));
  const out = [];
  bare.forEach((w, i) => {
    const m = SIDE.exec(w) ?? DIVIDE.exec(w);
    // a separator is one pixel; width 0 removes a border, and a 2px or wider
    // bar (a blockquote, an indent rail, a tab underline) is a mark, not a divider
    if (!m || (m[1] !== undefined && m[1] !== 'px')) return;
    if (excused) return;
    out.push(words[i]);
  });
  return out;
}

export function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) { if (name !== 'node_modules') walk(p, out); }
    else if (/\.(css|tsx?)$/.test(name) && !/\.test\.[tj]sx?$/.test(name)) out.push(p);
  }
  return out;
}

export function check(srcDir) {
  const problems = [];
  for (const file of walk(srcDir)) {
    const rel = relative(srcDir, file).split(sep).join('/');
    const raw = readFileSync(file, 'utf8');
    const text = /\.css$/.test(rel) ? raw.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ' ')) : stripComments(raw);
    text.split('\n').forEach((line, i) => {
      if (RETIRED.test(line)) problems.push(`${rel}:${i + 1}  ${RETIRED.exec(line)[0]}  retired in phase 14; use --line, --edge or an --elev-* level`);
      if (/\.tsx?$/.test(rel) && rel !== 'components/Sheet.tsx') {
        for (const u of lineProblems(line)) problems.push(`${rel}:${i + 1}  ${u}  a hand-drawn separator; use <Divider> or ROW_RULE`);
      }
    });
  }
  return problems;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const at = process.argv.indexOf('--src');
  const src = at > 0 ? process.argv[at + 1] : join(HERE, '..', 'src');
  const problems = check(src);
  if (problems.length) {
    console.error('lint-dividers:\n' + problems.map((p) => '  ' + p).join('\n'));
    console.error('A separator is a Divider (components/Divider.tsx); a docked surface edge is border-edge.');
    process.exit(1);
  }
  console.log('lint-dividers: ok');
}
