/**
 * A scratchpad DOCUMENT wears the app faces (Lexend; Plex Mono for real code):
 * `.pad-doc` sets no font-family and there is no gradient ground. The shared .doc-prose /
 * .doc-measure rules stay face-less because onboarding and settings use them
 * in the app font. jsdom computes no CSS, so these read the sources the
 * browser would.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import MarkdownView from './MarkdownView';
import tailwind from '../../tailwind.config';

const ROOT = join(__dirname, '../..');
const read = (p: string) => readFileSync(join(ROOT, p), 'utf8');
const fontsCss = read('public/fonts/fonts.css');
const indexCss = read('src/index.css');

/** the body of the first rule whose selector is exactly `sel` */
function rule(css: string, sel: string): string {
  const esc = sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(?:^|\\})\\s*${esc}\\s*\\{([^}]*)\\}`, 'm').exec(css)?.[1] ?? '';
}

describe('the pad wears the app faces', () => {
  it('.doc-measure sets a measure, not a font-family', () => {
    expect(rule(indexCss, '.doc-measure')).not.toMatch(/font-family/);
    expect(rule(indexCss, '.doc-measure')).toMatch(/margin-inline/);
  });
  it('.doc-prose sets no font-family either', () => {
    expect(rule(indexCss, '.doc-prose')).not.toMatch(/font-family/);
  });
  it('defines no reading-face tokens or utilities', () => {
    expect(indexCss).not.toMatch(/--font-reading/);
    const fam = (tailwind.theme as { fontFamily: Record<string, string[]> }).fontFamily;
    expect(Object.keys(fam)).not.toContain('reading-head');
    expect(fam.sans[0]).toBe('Lexend');
  });
  it('.pad-doc sets no font-family and the pad has no gradient ground', () => {
    expect(rule(indexCss, '.pad-doc')).not.toMatch(/font-family/);
    expect(indexCss).not.toMatch(/\.pad-ground/);
    expect(indexCss).not.toMatch(/\.pad-doc[^{}]*\{[^{}]*var\(--font-(display|prose|label)\)/);
    expect(rule(indexCss, '.pad-card.pad-card')).not.toMatch(/gradient|backdrop/);
  });
  it('bundles no reading font files or @font-face rules', () => {
    expect(fontsCss).not.toMatch(/Spectral|Schibsted/i);
    const files = readdirSync(join(ROOT, 'public/fonts'));
    expect(files.filter((f) => /spectral|schibsted/i.test(f))).toEqual([]);
  });
  it('still ships the app faces locally and never reaches for a font CDN', () => {
    expect(existsSync(join(ROOT, 'public/fonts/lexend-400-latin.woff2'))).toBe(true);
    for (const text of [fontsCss, indexCss, read('index.html')]) {
      expect(text).not.toMatch(/fonts\.(googleapis|gstatic)\.com/);
    }
  });
});

describe('headings in a document', () => {
  const md = '# One\n\n## Two\n\n### Three\n\n#### Four\n\nbody';
  for (const reading of [true, false]) {
    it(`carry no font-family class (reading=${reading})`, () => {
      const html = renderToStaticMarkup(createElement(MarkdownView, { text: md, reading }));
      expect(html).not.toMatch(/font-reading|font-(sans|mono|serif)\b/);
    });
  }
});
