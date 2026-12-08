import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test } from 'vitest';

const css = readFileSync(join(__dirname, 'glass.css'), 'utf8');
const code = css.replace(/\/\*[\s\S]*?\*\//g, '');

test('glass paints only inside @supports, so an engine without a blur never sees a see-through panel', () => {
  const t = code.trim();
  expect(t).toMatch(/^@supports\s*\(\(backdrop-filter: blur\(1px\)\) or \(-webkit-backdrop-filter: blur\(1px\)\)\)\s*\{/);
  // the one @supports block holds the whole file: its brace closes at the very end
  let depth = 0;
  let closedAt = -1;
  for (let i = 0; i < t.length; i++) {
    if (t[i] === '{') depth++;
    if (t[i] === '}' && --depth === 0) { closedAt = i; break; }
  }
  expect(closedAt).toBe(t.length - 1);
});

test('every glass rule is keyed on data-glass on, so solid is the default', () => {
  const selectors = [...code.matchAll(/([^{}]+)\{/g)].map((m) => m[1].trim()).filter((s) => !s.startsWith('@'));
  expect(selectors.length).toBeGreaterThan(0);
  for (const s of selectors) expect(s, s).toContain("[data-glass='on']");
});

test('the cards inside a glass overlay step secondary text up one level', () => {
  expect(code).toMatch(/\[data-glass-card\][\s\S]*--fg-faint:\s*var\(--fg-muted\)/);
});
