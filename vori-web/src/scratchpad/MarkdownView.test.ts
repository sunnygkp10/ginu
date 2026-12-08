// Regression guard for the bug where a ```mermaid fence pushed inside a
// markdown component rendered as raw text: MarkdownView's `pre` override
// used to print every fence the same way regardless of its language. This
// renders through react-dom/server (no live backend needed — Suspense
// resolves to its fallback synchronously when the lazy import hasn't
// settled yet) and checks which branch a fence actually took.
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import MarkdownView from './MarkdownView';

const FLOWCHART = '```mermaid\nflowchart LR\n  a --> b\n```';
const PYTHON = '```python\ndef f():\n    return 1  # one\n```';

describe('MarkdownView fences', () => {
  it('routes a mermaid fence through the Mermaid engine, not a plain code block', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: FLOWCHART }));
    // Mermaid.tsx's own loading pulse (bg-raised, vori-skeleton) is what a
    // still-resolving lazy import renders under SSR — never seeing this
    // means the fence fell through to the plain <pre> path instead.
    expect(html).toContain('vori-skeleton');
    expect(html).not.toContain('flowchart LR');
  });

  it('falls back to the plain source on a narrow viewport, matching the diagram component', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: FLOWCHART, narrow: true }));
    expect(html).not.toContain('vori-skeleton');
    expect(html).toContain('flowchart LR');
  });

  it('highlights a non-mermaid fence the same way the code component does', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: PYTHON }));
    // highlightCode wraps keywords/comments in their own <span> — plain
    // <pre><code>text</code></pre> would carry none of these.
    expect(html).toMatch(/<span[^>]*>def<\/span>/);
    expect(html).toMatch(/<span[^>]*># one<\/span>/);
  });

  it('still matches a ~~~ fence and a fence with trailing attributes', () => {
    const tilde = renderToStaticMarkup(createElement(MarkdownView, { text: '~~~mermaid\nflowchart LR\n  a --> b\n~~~' }));
    expect(tilde).toContain('vori-skeleton');
    const withMeta = renderToStaticMarkup(createElement(MarkdownView, { text: '```mermaid title="latency"\nflowchart LR\n  a --> b\n```' }));
    expect(withMeta).toContain('vori-skeleton');
  });

  it('still routes a mermaid fence nested in a list item or a blockquote', () => {
    const inList = renderToStaticMarkup(createElement(MarkdownView, {
      text: '- item\n\n  ```mermaid\n  flowchart LR\n    a --> b\n  ```',
    }));
    expect(inList).toContain('vori-skeleton');
    const inQuote = renderToStaticMarkup(createElement(MarkdownView, {
      text: '> ```mermaid\n> flowchart LR\n>   a --> b\n> ```',
    }));
    expect(inQuote).toContain('vori-skeleton');
  });
});

// Links: the `a` renderer opens externally (target=_blank, rel=noreferrer —
// the desktop shell already routes an off-origin blank-target click to the
// OS browser, so nothing here needs a Tauri API call). remark-gfm's autolink
// literal extension is what turns a bare URL into a real link at all; this
// pins that behaviour so a future plugin change can't silently drop it.
describe('MarkdownView links', () => {
  it('auto-links a bare URL', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: 'see https://ginu.ai for more.' }));
    expect(html).toContain('<a href="https://ginu.ai" target="_blank" rel="noreferrer"');
  });

  it('renders a markdown link as a real link', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: '[click here](https://ginu.ai)' }));
    expect(html).toContain('<a href="https://ginu.ai" target="_blank" rel="noreferrer"');
    expect(html).toContain('>click here</a>');
  });

  it('refuses a javascript: URL — it must never become an executable link', () => {
    const html = renderToStaticMarkup(createElement(MarkdownView, { text: '[click](javascript:alert(1))' }));
    expect(html).not.toContain('javascript:');
  });
});
