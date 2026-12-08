// Red-proofs for the field lint: each case plants a raw field in a scratch
// tree and asserts it is named; the last runs the real src/.
// Run: node --test scripts/lint-fields.test.mjs (wired into pnpm lint).
import assert from 'node:assert/strict';
import test from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { rawFields } from './lint-fields.mjs';

const SCRIPT = new URL('./lint-fields.mjs', import.meta.url).pathname;

function run(files) {
  const root = mkdtempSync(join(tmpdir(), 'lint-fields-'));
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

test('a planted raw text input outside components fails the build and is named', () => {
  const r = run({ 'screens/x.tsx': 'export const a = <input type="text" value={v} onChange={(e) => set(e.target.value)} />;\n' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /screens\/x\.tsx:1\s+<input>\s+a raw text field/);
});

test('a raw textarea, a raw select and an untyped input are refused', () => {
  for (const jsx of ['<textarea rows={2} />', '<select><option /></select>', '<input value="a" />', '<input type={kind} />', '<input type="search" />',
    '<input\n  onChange={(e) => go(e)}\n  type="number"\n/>']) {
    assert.equal(rawFields(`const a = ${jsx};`).length, 1, jsx);
  }
});

test('checkbox, radio, range, file and hidden inputs are not text fields', () => {
  for (const t of ['checkbox', 'radio', 'range', 'file', 'hidden']) {
    assert.deepEqual(rawFields(`const a = <input type="${t}" onChange={(e) => go(e)} />;`), [], t);
  }
});

test('a type later in a multi-line tag, after an arrow function, is still read', () => {
  assert.deepEqual(rawFields('const a = (\n  <input\n    onChange={(e) => set(e.target.checked)}\n    type="checkbox"\n  />\n);'), []);
});

test('the components folder, test files and comments are exempt', () => {
  assert.equal(run({ 'components/Field.tsx': 'export const a = <input value="a" />;\n' }).status, 0);
  assert.equal(run({ 'screens/x.test.tsx': 'export const a = <input value="a" />;\n' }).status, 0);
  assert.equal(run({ 'screens/x.tsx': '// <input value="a" />\n/* <textarea /> */\nexport const a = 1;\n' }).status, 0);
});

test('the real src/ is clean', () => {
  const r = spawnSync('node', [SCRIPT], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
});
