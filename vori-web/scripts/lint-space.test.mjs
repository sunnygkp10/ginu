// Red-proofs for the spacing lint: each case plants a violation in a scratch
// tree and asserts it is named; the last runs the real src/.
// Run: node --test scripts/lint-space.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { scanCss, scanTsx } from './lint-space.mjs';

const SCRIPT = new URL('./lint-space.mjs', import.meta.url).pathname;

function run(files) {
  const root = mkdtempSync(join(tmpdir(), 'lint-space-'));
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

test('the planted className fails four ways and names each utility', () => {
  const r = run({ 'x.tsx': 'export const a = <i className="p-2 gap-2.5 mt-[7px] -mx-3" />;\n' });
  assert.equal(r.status, 1);
  for (const u of ['p-2', 'gap-2.5', 'mt-[7px]', '-mx-3']) {
    assert.match(r.stderr, new RegExp(`x\\.tsx:1\\s+${u.replace(/[[\]]/g, '\\$&')}`));
  }
  assert.equal(r.stderr.split('\n').filter((l) => /x\.tsx:1/.test(l)).length, 4);
});

test('scale names, 0, px, auto and sizing utilities pass', () => {
  assert.deepEqual(scanTsx('<i className="p-sm gap-md mx-auto w-4 h-9 top-2 -mt-2xs space-x-lg px-0 gap-px" />'), []);
});

test('a variant prefix does not hide a bad suffix, or a good one', () => {
  assert.equal(scanTsx('<i className="md:gap-3 hover:p-sm max-md:pt-16" />').length, 2);
});

test('auto is margin only, reverse is space only', () => {
  assert.equal(scanTsx('<i className="p-auto" />').length, 1);
  assert.deepEqual(scanTsx('<i className="space-x-reverse m-auto scroll-mt-auto" />'), []);
});

test('a computed spacing class fails', () => {
  assert.equal(scanTsx('const c = `mt-${depth}`;').length, 1);
});

test('comments and tests are not scanned; words that merely contain a family are not read', () => {
  assert.deepEqual(scanTsx('// p-2 was here\n/* gap-3 */\nconst s = "temp-2 step-1 up-4";'), []);
  const r = run({ 'x.test.tsx': 'expect(el).toHaveClass("p-2");\n' });
  assert.equal(r.status, 0);
});

test('an allowlisted arbitrary value passes only in its file', () => {
  const okFile = run({ 'components/CommandMenu.tsx': '<i className="mt-[1px]" />\n' });
  assert.equal(okFile.status, 0);
  const elsewhere = run({ 'components/Other.tsx': '<i className="mt-[1px]" />\n' });
  assert.equal(elsewhere.status, 1);
});

test('the planted stylesheet fails two lines', () => {
  const r = run({ 'x.css': '.x { padding: 9px 11px; gap: 10px; }\n' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /x\.css:1\s+padding: 9px 11px/);
  assert.match(r.stderr, /x\.css:1\s+gap: 10px/);
  assert.equal(r.stderr.split('\n').filter((l) => /x\.css:1/.test(l)).length, 2);
});

test('steps, 0, auto, calc of steps and negatives pass; longhands and em fail', () => {
  const ok = '.a { padding: var(--space-sm) 0; margin: 0 auto; gap: calc(var(--space-3xl) * 2); }\n'
    + '.b { margin-top: calc(var(--space-xs) * -1); padding-inline: var(--space-lg) !important; row-gap: inherit; }\n'
    + '.c { width: 12px; height: 9px; top: 3px; inset: 5px; border-width: 2px; }\n';
  assert.deepEqual(scanCss(ok), []);
  assert.equal(scanCss('.a { margin-bottom: 1em; }').length, 1);
  assert.equal(scanCss('.a { padding-left: 4px; column-gap: 2%; }').length, 2);
  assert.equal(scanCss('.a { padding: calc(var(--space-sm) + 3px); }').length, 1);
  assert.equal(scanCss('.a { padding: var(--space-sm) 5px var(--space-md); }').length, 1);
});

test('a stylesheet allowlist entry passes only in its file', () => {
  assert.equal(run({ 'screens/work/work.css': '.p { margin-bottom: 1em; }\n' }).status, 0);
  assert.equal(run({ 'screens/memory/memory.css': '.p { margin-bottom: 1em; }\n' }).status, 1);
});

test('the real tree is clean', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
