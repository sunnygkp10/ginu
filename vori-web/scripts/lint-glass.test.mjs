import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { check } from './lint-glass.mjs';

function tree(files) {
  const dir = mkdtempSync(join(tmpdir(), 'glass-lint-'));
  for (const [name, body] of Object.entries(files)) {
    mkdirSync(join(dir, name, '..'), { recursive: true });
    writeFileSync(join(dir, name), body);
  }
  return dir;
}

test('backdrop-filter in glass.css passes', () => {
  assert.deepEqual(check(tree({ 'glass.css': '.a { backdrop-filter: blur(18px); }' })), []);
});

test('a component class that blurs is refused', () => {
  const dir = tree({ 'components/X.tsx': 'export const X = () => <div className="backdrop-blur-md" />;' });
  assert.equal(check(dir).length, 1);
});

test('an inline style that blurs is refused', () => {
  const dir = tree({ 'components/Y.tsx': "const s = { backdropFilter: 'blur(4px)' };" });
  assert.equal(check(dir).length, 1);
});

test('another stylesheet is refused', () => {
  assert.equal(check(tree({ 'foo.css': '.a { -webkit-backdrop-filter: blur(2px); }' })).length, 1);
});
