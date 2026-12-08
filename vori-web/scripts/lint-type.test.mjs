// Red-proofs for the type lint: each case plants a violation in a scratch tree
// and asserts it is named; the last runs the real src/.
// Run: node --test scripts/lint-type.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { scanCss } from './lint-type.mjs';

const SCRIPT = new URL('./lint-type.mjs', import.meta.url).pathname;
const REAL_CSS = readFileSync(new URL('../src/index.css', import.meta.url), 'utf8');

function run(files) {
  const root = mkdtempSync(join(tmpdir(), 'lint-type-'));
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

// The exact scope task/workfont deleted. It passed the old lint because it
// declared custom properties, not `font-size:`.
const WORK_DESIGN = `.work-design {
  --fs-label: calc(12px * var(--type-scale));
  --fs-body: calc(16px * var(--type-scale));
  --fs-title: calc(36px * var(--type-scale));
}
@media (max-width: 767px) {
  .work-design { --fs-title: calc(30px * var(--type-scale)); }
}
`;

test('the deleted .work-design ramp override fails, in index.css and elsewhere', () => {
  for (const file of ['index.css', 'pages/work.css']) {
    const r = run({ [file]: (file === 'index.css' ? REAL_CSS : '') + WORK_DESIGN });
    assert.equal(r.status, 1, file);
    assert.match(r.stderr, /--fs-body: calc\(16px/);
    assert.match(r.stderr, /--fs-title: calc\(30px/, 'the media-query copy is caught too');
  }
});

test('the real index.css passes on its own', () => {
  assert.deepEqual(scanCss('index.css', REAL_CSS), []);
});

test('font-size lengths, calc of lengths, keywords and font shorthand fail', () => {
  const css = '.a{font-size:13px}.b{font-size:calc(10px * 2)}.c{font-size:large}.d{font:12px/1.4 sans-serif}.e{font-size:.8em}';
  assert.equal(scanCss('x.css', css).length, 5);
});

test('role references, inherit and font: inherit pass', () => {
  assert.deepEqual(scanCss('x.css', '.a{font-size:var(--fs-body)}.b{font-size:inherit}.c{font:inherit}.d{font-size:calc(var(--fs-body) * 1.2)}'), []);
});

test('ramp tokens declared outside index.css or outside its scopes fail', () => {
  assert.equal(scanCss('x.css', ':root{--type-base:14px}').length, 1);
  assert.equal(scanCss('index.css', '.card{--type-base:calc(20px * var(--type-scale))}').length, 1);
  assert.equal(scanCss('index.css', ':root{--fs-body:15px}').length, 1);
});

test('inline ramp properties and fontSize numbers in TSX fail', () => {
  const r = run({ 'x.tsx': "export const a = <i style={{ '--fs-body': '16px' }} />;\nexport const b = { fontSize: 14 };\n" });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /x\.tsx:1/);
  assert.match(r.stderr, /x\.tsx:2/);
});

test('the real src/ is clean', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
