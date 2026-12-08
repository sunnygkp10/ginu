/**
 * The document colour contract (--doc-*): defined once in index.css, filled
 * from the active theme, and the only colour a scratchpad document's styles
 * may read. jsdom computes no CSS, so this reads the stylesheet; the contrast
 * itself was swept over every theme in a real browser.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const css = readFileSync(join(__dirname, '../index.css'), 'utf8');
const TOKENS = ['card', 'ink', 'ink-muted', 'heading', 'label', 'link', 'rule', 'quote-bar', 'quote-tint', 'code-bg'];

describe('--doc-* tokens', () => {
  for (const t of TOKENS) {
    it(`--doc-${t} is defined with a plain fallback and documented`, () => {
      expect(css).toMatch(new RegExp(`^\\s+--doc-${t}:`, 'm'));
      expect(css).toMatch(new RegExp(`\\*\\s+--doc-${t}\\s`));
    });
  }
  it('bounds the coloured text lightness for AA in both modes', () => {
    expect(css).toMatch(/max\(l, 0\.76\)/);
    expect(css).toMatch(/min\(l, 0\.46\)/);
  });
  it('headings and labels are ink, never the accent tint; only links, quote bars and fills are tinted', () => {
    const supports = css.slice(css.indexOf('@supports (color: oklch(from red l c h))'), css.indexOf('/* RHYTHM.'));
    expect(supports).not.toMatch(/--doc-heading:/);
    expect(supports).not.toMatch(/--doc-label:/);
    expect(supports).toMatch(/--doc-link: var\(--doc-tint\)/);
    expect(css).toMatch(/--doc-heading: var\(--fg\)/);
  });
  it('the document rules read colour only through --doc-* tokens', () => {
    const start = css.indexOf('/* RHYTHM.');
    const end = css.indexOf('/* ONE column');
    const block = css.slice(start, end);
    expect(block.length).toBeGreaterThan(200);
    const vars = [...block.matchAll(/var\(--([\w-]+)/g)].map((m) => m[1]);
    for (const v of vars) expect(v).toMatch(/^(doc-|space-|radius-)/);
  });
});
