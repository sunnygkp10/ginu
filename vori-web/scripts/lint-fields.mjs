#!/usr/bin/env node
/**
 * One text field. A text input, a textarea and a select are drawn by
 * `TextField`, `TextArea` and `Dropdown` in src/components, which give every
 * field the same outline (--control-edge, 3:1) and a fill that follows the
 * surface it sits on. This lint fails a raw one anywhere else:
 *
 *   <input>  with no type, a text-like type (text, search, number, email,
 *            password, url, tel, date…) or a type that is not a literal
 *   <textarea>
 *   <select>
 *
 * Not text fields, and so allowed: checkbox, radio, range, file, hidden,
 * button, submit, reset, color, image. Everything under src/components/ is
 * exempt (that is where the fields live, plus the composer and the time
 * digits). A borderless input inside a container that draws the chrome is
 * `<TextField bare>`, not a raw `<input>`. Test files are skipped.
 *
 *   node scripts/lint-fields.mjs [--src <dir>]
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { stripComments } from './lint-colors.mjs';

const HERE = new URL('.', import.meta.url).pathname;
const NOT_TEXT = new Set(['checkbox', 'radio', 'range', 'file', 'hidden', 'button', 'submit', 'reset', 'color', 'image']);
const OPEN = /<(input|textarea|select)(?=[\s/>])/g;

/** The text of the JSX tag starting at `from`: up to the first `>` outside braces and quotes. */
function tagText(text, from) {
  let depth = 0;
  let quote = '';
  for (let i = from; i < text.length; i += 1) {
    const c = text[i];
    if (quote) { if (c === quote && text[i - 1] !== '\\') quote = ''; continue; }
    if (depth === 0 && (c === '"' || c === "'")) { quote = c; continue; }
    if (depth > 0 && (c === '"' || c === "'" || c === '`')) { quote = c; continue; }
    if (c === '{') depth += 1;
    else if (c === '}') depth -= 1;
    else if (c === '>' && depth === 0) return text.slice(from, i + 1);
  }
  return text.slice(from);
}

/** Violations in one source text (comments already blanked): [{ line, tag }]. */
export function rawFields(text) {
  const out = [];
  for (const m of text.matchAll(OPEN)) {
    const tag = tagText(text, m.index);
    if (m[1] === 'input') {
      const type = /(?:^|\s)type\s*=\s*(?:"([^"]*)"|'([^']*)')/.exec(tag);
      const literal = type ? (type[1] ?? type[2]).toLowerCase() : null;
      if (literal && NOT_TEXT.has(literal)) continue;
    }
    out.push({ line: text.slice(0, m.index).split('\n').length, tag: m[1] });
  }
  return out;
}

export function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) { if (name !== 'node_modules') walk(p, out); }
    else if (/\.tsx$/.test(name) && !/\.test\.tsx$/.test(name)) out.push(p);
  }
  return out;
}

export function check(srcDir) {
  const problems = [];
  for (const file of walk(srcDir)) {
    const rel = relative(srcDir, file).split(sep).join('/');
    if (rel.startsWith('components/')) continue;
    for (const { line, tag } of rawFields(stripComments(readFileSync(file, 'utf8')))) {
      problems.push(`${rel}:${line}  <${tag}>  a raw text field; use TextField, TextArea or Dropdown (TextField bare for a borderless one)`);
    }
  }
  return problems;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const at = process.argv.indexOf('--src');
  const src = at > 0 ? process.argv[at + 1] : join(HERE, '..', 'src');
  const problems = check(src);
  if (problems.length) {
    console.error('lint-fields:\n' + problems.map((p) => '  ' + p).join('\n'));
    process.exit(1);
  }
  console.log('lint-fields: ok');
}
