import { test } from 'node:test';
import assert from 'node:assert/strict';
import { radiusShadowFailures } from './lint-colors.mjs';
import { tokenSets } from './design-tokens.mjs';

const words = (line) => radiusShadowFailures(line).map((f) => f.word);

test('flags dead radius and off-token shadow classes', () => {
  assert.deepEqual(
    words('className="rounded rounded-full rounded-lg shadow-xl shadow"'),
    ['rounded', 'rounded-full', 'rounded-lg', 'shadow-xl', 'shadow'],
  );
});

test('flags inside a template literal and behind variants', () => {
  assert.deepEqual(words('className={`flex md:rounded-lg ${a ? "x" : ""}`}'), ['md:rounded-lg']);
  assert.deepEqual(words('className="hover:shadow-lg"'), ['hover:shadow-lg']);
});

test('flags a bad side-radius key', () => {
  assert.deepEqual(words('className="rounded-t-lg"'), ['rounded-t-lg']);
});

test('passes the Ginu tokens', () => {
  for (const ok of [
    'rounded-sm', 'rounded-t-md', 'md:rounded-md', 'rounded-pill', 'rounded-none',
    'rounded-tl-sm', 'shadow-none', 'drop-shadow-sm',
    'rounded-sheet', 'rounded-raised', 'md:rounded-sheet', 'rounded-t-raised',
    'shadow-elev-bar', 'shadow-elev-sheet', 'shadow-elev-raised', 'shadow-elev-overlay',
    'rounded-[3px]', 'shadow-[0_0_1px_red]',
  ]) {
    assert.deepEqual(words(`className="${ok}"`), [], ok);
  }
});

test('ignores a variable called rounded (Profile.tsx)', () => {
  assert.deepEqual(words('  const rounded = Math.round(minutes);'), []);
  assert.deepEqual(words('  const remainder = rounded % 60;'), []);
  assert.deepEqual(words('  return `${rounded} min`;'), []);
});

test('the redesign utilities are in the token manifest (phase 1)', () => {
  const { TOKENS, RADII, SHADOWS } = tokenSets();
  for (const c of ['bar', 'sheet', 'overlay', 'line', 'edge', 'control-edge', 'hover-soft']) {
    assert.ok(TOKENS.has(c), `colour ${c}`);
  }
  for (const c of ['bg', 'raised', 'hover']) assert.ok(TOKENS.has(c), `colour ${c}`);
  for (const r of ['sheet', 'raised', 'sm', 'md', 'pill']) assert.ok(RADII.has(r), `radius ${r}`);
  for (const sh of ['elev-bar', 'elev-sheet', 'elev-raised', 'elev-overlay']) {
    assert.ok(SHADOWS.has(sh), `shadow ${sh}`);
  }
  // the phase 1 bridge is gone (phase 14), so its utilities compile to nothing
  for (const c of ['border', 'border-strong']) assert.ok(!TOKENS.has(c), `colour ${c} is retired`);
  for (const sh of ['float', 'sheet', 'dialog', 'panel']) assert.ok(!SHADOWS.has(sh), `shadow ${sh} is retired`);
});
