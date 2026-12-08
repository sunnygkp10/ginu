// Red-proofs for the text-label lint. Each case plants one violation in a
// scratch tree and asserts the lint names it; the last runs the real,
// checked-in baseline against the real src/.
// Run: node --test scripts/lint-label.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { compare, scan } from './lint-label.mjs';

const SCRIPT = new URL('./lint-label.mjs', import.meta.url).pathname;

function run(files, baseline) {
  const root = mkdtempSync(join(tmpdir(), 'lint-label-'));
  try {
    const src = join(root, 'src');
    for (const [name, text] of Object.entries(files)) {
      const path = join(src, name);
      mkdirSync(join(path, '..'), { recursive: true });
      writeFileSync(path, text);
    }
    writeFileSync(join(root, 'baseline.json'), JSON.stringify(baseline));
    return spawnSync('node', [SCRIPT, '--src', src, '--baseline', join(root, 'baseline.json')], { encoding: 'utf8' });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test('scan flags text-label without uppercase, and only that', () => {
  assert.deepEqual(scan('<i className="text-label text-fg-faint" />'), [1]);
  assert.deepEqual(scan('<i className="text-label uppercase" />'), []);
  assert.deepEqual(scan('<i className="font-mono text-label md:uppercase" />'), []);
  assert.deepEqual(scan('<i className="text-body" />'), []);
  assert.deepEqual(scan('<i className={`a\n text-label ${x}`} />'), [1]);
});

test('scan reads variants and ignores comments', () => {
  assert.deepEqual(scan('<i className="md:text-label" />'), [1]);
  assert.deepEqual(scan("// \"text-label\" in a note\n/* 'text-label' */\nconst a = 1;"), []);
});

test('compare: rise and new file fail, a fall only reminds', () => {
  assert.equal(compare({ 'a.tsx': [1, 2] }, { 'a.tsx': 1 }).failures.length, 1);
  assert.equal(compare({ 'b.tsx': [3] }, {}).failures.length, 1);
  const fall = compare({ 'a.tsx': [1] }, { 'a.tsx': 2, 'gone.tsx': 1 });
  assert.equal(fall.failures.length, 0);
  assert.equal(fall.shrunk.length, 2);
});

test('a new file with a lowercase label fails the build and is named', () => {
  const r = run({ 'new.tsx': 'export const A = () => <i className="text-label text-fg-faint" />;\n' }, {});
  assert.equal(r.status, 1);
  assert.match(r.stderr, /new\.tsx: new file/);
});

test('one more in a baselined file fails the build', () => {
  const two = 'const a = "text-label";\nconst b = "text-label";\n';
  const r = run({ 'old.tsx': two }, { 'old.tsx': 1 });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /old\.tsx: 2 text-label/);
});

test('text-label with uppercase passes, and the exempt components are skipped', () => {
  const r = run({
    'ok.tsx': 'const a = "text-label uppercase";\n',
    'components/Tag.tsx': 'const a = "text-label";\n',
    'components/NavBadge.tsx': 'const a = "text-label";\n',
  }, {});
  assert.equal(r.status, 0, r.stderr);
});

test('a fall passes and says to lower the baseline', () => {
  const r = run({ 'a.tsx': 'const a = "text-label";\n' }, { 'a.tsx': 3 });
  assert.equal(r.status, 0);
  assert.match(r.stdout, /Lower it/);
});

test('the real tree passes against the checked-in baseline', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
