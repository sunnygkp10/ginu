// Red-proofs for the divider lint: each case plants a violation in a scratch
// tree and asserts it is named; the last runs the real src/.
// Run: node --test scripts/lint-dividers.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { lineProblems } from './lint-dividers.mjs';

const SCRIPT = new URL('./lint-dividers.mjs', import.meta.url).pathname;

function run(files) {
  const root = mkdtempSync(join(tmpdir(), 'lint-dividers-'));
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

test('a planted hand-drawn separator fails the build and is named', () => {
  const r = run({ 'x.tsx': 'export const a = <div className="flex border-b border-line px-md" />;\n' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /x\.tsx:1\s+border-b\s+a hand-drawn separator/);
});

test('every side, a variant, no colour and divide-y are separators', () => {
  for (const cls of ['border-t border-line', 'border-l', 'md:border-r border-line', 'border-x', 'border-b-px', 'divide-y divide-line']) {
    assert.notDeepEqual(lineProblems(`<i className="${cls}" />`), [], cls);
  }
});

test('a docked edge, a state edge, width 0, a 2px bar and a full outline are not separators', () => {
  for (const cls of [
    'border-t border-edge', 'border-l-2 border-accent', 'border-b border-transparent', 'border-l border-error',
    'md:border-b-0', 'border-l-2 border-line', 'border border-line', 'rounded-sm border',
  ]) {
    assert.deepEqual(lineProblems(`<i className="${cls}" />`), [], cls);
  }
});

test("a table's row rules are its grid", () => {
  assert.deepEqual(lineProblems('<td className="border-b border-line px-md" />'), []);
});

test('a comment that names a separator is not one', () => {
  const r = run({ 'x.tsx': '// was border-b border-line\nexport const a = 1;\n' });
  assert.equal(r.status, 0, r.stderr);
});

test('a retired bridge name fails in a stylesheet and in a style object', () => {
  const r = run({
    'a.css': '.a { border: 1px solid var(--border); box-shadow: var(--shadow-float); }\n',
    'b.tsx': "export const s = { borderColor: 'var(--border-strong)' };\n",
  });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /a\.css:1\s+--border\s+retired/);
  assert.match(r.stderr, /b\.tsx:1\s+--border-strong\s+retired/);
  // the new names that share a prefix are not retired
  const ok = run({ 'c.css': '.c { border-color: var(--border-focus); box-shadow: var(--elev-overlay); }\n' });
  assert.equal(ok.status, 0, ok.stderr);
});

test('the real tree passes', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
