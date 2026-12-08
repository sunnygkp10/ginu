/**
 * What a scratchpad document looks like, asserted on the markup: the Strands
 * chapter 2 table that came out broken (right-hand column without row lines,
 * cramped and mono), monospace kept for real code only, and a visible break
 * above each section. jsdom does not compute Tailwind, so these assert the
 * classes that carry the behaviour; the computed-style proof is in the
 * screenshots.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import MarkdownView from './MarkdownView';

const CH2 = readFileSync(join(__dirname, 'samples/strands-chapter-2.md'), 'utf8');
const indexCss = readFileSync(join(__dirname, '../index.css'), 'utf8');

function dom(text: string, props: Record<string, unknown> = {}): HTMLElement {
  const el = document.createElement('div');
  el.innerHTML = renderToStaticMarkup(createElement(MarkdownView, { text, reading: true, ...props }));
  return el;
}
const cls = (e: Element | null) => e?.getAttribute('class') ?? '';

describe('table borders (Strands chapter 2)', () => {
  it('drops the bottom border on the cells of the LAST ROW, not on the last cell of every row', () => {
    const rows = dom(CH2).querySelectorAll('tbody tr');
    expect(rows.length).toBe(7);
    for (const tr of rows) {
      // `last:[&>td]` compiles to td:last-child — every right-hand cell
      expect(cls(tr)).not.toMatch(/(^|\s)last:/);
      expect(cls(tr)).toContain('[&:last-child>td]:border-b-0');
    }
  });
  it('gives every cell of every row the same border class', () => {
    for (const td of dom(CH2).querySelectorAll('td')) expect(cls(td)).toContain('border-b');
  });
});

describe('table layout', () => {
  it('lets the table out of the text measure', () => {
    const wrap = dom(CH2).querySelector('table')!.parentElement!;
    expect(cls(wrap)).toContain('doc-wide');
    expect(cls(wrap)).toContain('overflow-x-auto');
  });
  it('holds each column to a minimum width', () => {
    const el = dom(CH2);
    for (const c of el.querySelectorAll('th, td')) expect(cls(c)).toContain('min-w-[18ch]');
  });
  it('gives prose, code and tables one column: the cap is on .doc-measure, not on a subset of blocks', () => {
    expect(indexCss).toMatch(/\.doc-measure\s*\{[^}]*max-width:\s*calc\(var\(--fs-body\) \* 46\)/);
    expect(indexCss).not.toMatch(/\.doc-measure \.doc-blocks > :not/);
  });
  it('gives cell text room to read: py-sm and normal leading', () => {
    const td = dom(CH2).querySelector('td')!;
    expect(cls(td)).toContain('py-sm');
    expect(cls(td)).toContain('leading-normal');
  });
  it('wraps long code paths inside a cell and drops the chip there', () => {
    const c = cls(dom(CH2).querySelector('td'));
    expect(c).toContain('[&_code]:[overflow-wrap:anywhere]');
    expect(c).toContain('[&_code]:bg-transparent');
    expect(c).toContain('[&_code]:p-0');
    expect(c).toContain('[&_code]:border-0');
    expect(c).toContain('[&_code]:text-fg');
  });
});

describe('table header', () => {
  it('is a rule under the header, not a fill, so paper and tide read the same', () => {
    const el = dom(CH2);
    expect(cls(el.querySelector('thead'))).not.toMatch(/\bbg-/);
    expect(cls(el.querySelector('th'))).toContain('border-b');
    expect(cls(el.querySelector('th'))).not.toContain('border-b-2');
  });
  it('is a kicker in a document (small uppercase label) and sentence-case body elsewhere', () => {
    const doc = cls(dom(CH2, { reading: true }).querySelector('th'));
    expect(doc).toContain('doc-kicker');
    expect(doc).toContain('uppercase');
    const chrome = cls(dom(CH2, { reading: false }).querySelector('th'));
    expect(chrome).toMatch(/font-semibold/);
    expect(chrome).not.toContain('uppercase');
    expect(chrome).not.toContain('fg-faint');
  });
});

describe('monospace is for real code only', () => {
  const md = '#### A small heading\n\n| Name | Note |\n|---|---|\n| plain words | with `code` inside |\n';
  for (const reading of [true, false]) {
    it(`prose cells, headers and h4 are not mono (reading=${reading})`, () => {
      const el = dom(md, { reading });
      for (const sel of ['table', 'th', 'td']) {
        for (const e of el.querySelectorAll(sel)) expect(cls(e)).not.toContain('font-mono');
      }
      const h4 = [...el.querySelectorAll('div')].find((d) => d.textContent === 'A small heading')!;
      expect(cls(h4)).not.toContain('font-mono');
      expect(cls(h4)).not.toContain('uppercase');
      expect(cls(h4)).not.toContain('fg-faint');
      expect(cls(h4)).toContain('font-semibold');
    });
    it(`inline code and fences stay mono (reading=${reading})`, () => {
      const el = dom(md + '\n```ts\nconst x = 1\n```\n', { reading });
      expect(cls(el.querySelector('td code'))).toContain('font-mono');
      expect(cls(el.querySelector('pre'))).toContain('font-mono');
    });
  }
  it('inline code shows on a raised ground too: a hairline, on the sunken fill', () => {
    const code = dom('some `code` here').querySelector('p code')!;
    expect(cls(code)).toContain('border');
    expect(cls(code)).toContain('bg-sunken');
  });
});

describe('section breaks (reading only)', () => {
  const md = '## First\n\ntext\n\n## Second\n\ntext\n\n### Sub\n\ntext\n';
  const blocks = (el: HTMLElement) => [...el.querySelector('.doc-blocks')!.children];
  it('puts a hairline and space above h2, none when it is the first block', () => {
    const [first, , second] = blocks(dom(md));
    expect(cls(first)).toContain('first:before:hidden');
    expect(cls(first)).toContain('first:mt-0');
    expect(cls(second)).toContain('before:bg-line');
    expect(cls(second)).toMatch(/\bmt-2xl\b/);
    expect(cls(second)).toMatch(/\bpt-lg\b/);
  });
  it('puts space above h3, and no second rule straight under an h2', () => {
    const sub = blocks(dom('## A\n\n### B\n\ntext\n'))[1];
    expect(cls(sub)).toMatch(/\bmt-lg\b/);
    expect(cls(sub)).toContain("[[data-h='2']+&]:before:hidden");
  });
  it('does not change spacing for the info panel', () => {
    const [h] = blocks(dom(md, { reading: false }));
    expect(cls(h)).not.toContain('border-t');
  });
});

describe('reading headings never exceed the heading role', () => {
  it('maps h1/h2/h3 to heading/subhead/body, never display or title', () => {
    const el = dom('# A\n\n## B\n\n### C', { reading: true });
    const roles = ['1', '2', '3'].map((n) => cls(el.querySelector(`[data-h="${n}"]`)));
    expect(roles[0]).toContain('text-heading');
    expect(roles[1]).toContain('text-subhead');
    expect(roles[2]).toContain('text-body');
    expect(roles.join(' ')).not.toMatch(/text-(display|title)\b/);
  });
});
