// Red-proofs for the CSS-literals lint: each case plants a violation in a
// scratch tree and asserts it is named; the last runs the real src/.
// Run: node --test scripts/lint-css-literals.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { scanCss, scanTs } from './lint-css-literals.mjs';

const SCRIPT = new URL('./lint-css-literals.mjs', import.meta.url).pathname;

function run(files) {
  const root = mkdtempSync(join(tmpdir(), 'lint-css-'));
  try {
    const src = join(root, 'src');
    for (const [name, text] of Object.entries(files)) {
      const path = join(src, name);
      mkdirSync(join(path, '..'), { recursive: true });
      writeFileSync(path, text);
    }
    return spawnSync('node', [SCRIPT, '--src', src], { encoding: 'utf8' });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test('the planted stylesheet fails three ways and names each declaration', () => {
  const r = run({ 'x.css': '.x { border-radius: 5px; box-shadow: 0 2px 4px black; font-weight: 550; }\n' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /x\.css:1\s+border-radius: 5px/);
  assert.match(r.stderr, /x\.css:1\s+box-shadow: 0 2px 4px black/);
  assert.match(r.stderr, /x\.css:1\s+font-weight: 550/);
});

test('an inline borderRadius number fails', () => {
  const r = run({ 'x.tsx': 'export const a = <i style={{ borderRadius: 4 }} />;\n' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /x\.tsx:1\s+borderRadius: 4/);
});

test('opacity in a :disabled rule must read the token', () => {
  assert.equal(scanCss('.a:disabled { opacity: .5; }').length, 1);
  assert.equal(scanCss('.a:disabled { opacity: var(--disabled-opacity); }').length, 0);
  assert.equal(scanCss('.a:hover:not(:disabled) { opacity: .88; }').length, 0);
});

test('tokens, 0, 50%, none, insets and rings pass', () => {
  const css = '.a { border-radius: var(--radius-surface); box-shadow: var(--elev-overlay); font-weight: 600; }\n'
    + '.b { border-radius: 0 0 var(--radius-control) var(--radius-control); box-shadow: inset 3px 0 var(--accent); }\n'
    + '.c { border-radius: 50%; box-shadow: none; }\n'
    + '.e { border-radius: var(--radius-sheet); box-shadow: var(--elev-sheet), var(--elev-bar); }\n'
    + '.f { border-radius: var(--radius-raised); }\n'
    + '.d { box-shadow: 0 0 0 1px var(--border-focus); }\n';
  assert.deepEqual(scanCss(css), []);
});

test('a themed shadow with a literal colour or blur is refused', () => {
  assert.equal(scanCss('.a { box-shadow: inset 0 1px 0 rgba(0,0,0,.2); }').length, 1);
  assert.equal(scanCss('.a { box-shadow: 0 0 8px var(--accent); }').length, 1);
});

test('a ternary is checked branch by branch, comparisons are ignored', () => {
  assert.equal(scanTs("x = { fontWeight: active ? 500 : 700 };").length, 1);
  assert.equal(scanTs("x = { fontWeight: active ? 500 : 400 };").length, 0);
  assert.equal(scanTs("x = { boxShadow: mode === 'raw' ? 'inset 0 -2px var(--accent)' : undefined };").length, 0);
  assert.equal(scanTs("x = { borderRadius: 'var(--radius-pill)' };").length, 0);
});

test('the real tree is clean', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
