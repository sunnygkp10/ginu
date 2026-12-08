#!/usr/bin/env node
/**
 * Fixture allowlist (frontend-arch §7.1): every fixture named in
 * src/fixtures/ must be in the ALLOWED list in src/fixtures/index.ts, and
 * no module outside src/fixtures/ and src/main.tsx may import from
 * fixtures — there is no runtime path from a fixture into the store.
 */

import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

const SRC = new URL('../src', import.meta.url).pathname;
const index = readFileSync(join(SRC, 'fixtures/index.ts'), 'utf8');
const allowedBlock = index.match(/ALLOWED = \[(.*?)\]/s);
if (!allowedBlock) {
  console.error('lint-fixtures: ALLOWED list missing from src/fixtures/index.ts');
  process.exit(1);
}
const allowed = new Set([...allowedBlock[1].matchAll(/'([^']+)'/g)].map((m) => m[1]));

const states = readFileSync(join(SRC, 'fixtures/states.ts'), 'utf8');
const cases = [...states.matchAll(/case '([^']+)':/g)].map((m) => m[1]);
const failures = [];
for (const c of cases) {
  if (!allowed.has(c)) failures.push(`fixture '${c}' is not in the ALLOWED list`);
}

function walk(dir) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) {
      if (relative(SRC, path) === 'fixtures') continue;
      walk(path);
      continue;
    }
    if (!/\.tsx?$/.test(entry)) continue;
    const rel = relative(SRC, path);
    if (rel === 'main.tsx') continue;
    const text = readFileSync(path, 'utf8');
    if (/from ['"].*fixtures/.test(text)) {
      failures.push(`${rel} imports from fixtures/ — only main.tsx may`);
    }
  }
}
walk(SRC);

if (failures.length) {
  console.error('lint-fixtures:');
  for (const f of failures) console.error('  ' + f);
  process.exit(1);
}
console.log(`lint-fixtures: clean (${allowed.size} allowlisted)`);
