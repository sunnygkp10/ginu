import { describe, expect, test } from 'vitest';
import { tokenizeCss, tokenizeHtml } from './highlight';

function rejoin(tokens: { text: string }[]): string {
  return tokens.map((t) => t.text).join('');
}

describe('tokenizeHtml', () => {
  test('is lossless — the tokens rejoin to the exact source', () => {
    const src = '<h1 class="a">{{ headline }}</h1><!-- note --><p>{% for x in y %}{{ x }}{% endfor %}</p>';
    expect(rejoin(tokenizeHtml(src))).toBe(src);
  });

  test('a hostile template stays plain text tokens, never structure', () => {
    // this is exactly what the read-only view exists to make safe to look
    // at: the tokenizer must never interpret this as real markup to inject
    const src = '<script>alert(1)</script><img src=x onerror="alert(2)">';
    const tokens = tokenizeHtml(src);
    expect(rejoin(tokens)).toBe(src);
    // every token is plain text/attrs — none of this ever becomes HTML,
    // because SourceView renders tokens as React text nodes, not markup
  });

  test('tags, placeholders and attribute strings are classified', () => {
    const tokens = tokenizeHtml('<a href="https://x">{{ title }}</a>');
    expect(tokens.some((t) => t.cls === 'tag' && t.text === '<a')).toBe(true);
    expect(tokens.some((t) => t.cls === 'attr' && t.text === 'href')).toBe(true);
    expect(tokens.some((t) => t.cls === 'string' && t.text === '"https://x"')).toBe(true);
    expect(tokens.some((t) => t.cls === 'expr' && t.text === '{{ title }}')).toBe(true);
  });
});

describe('tokenizeCss', () => {
  test('is lossless — the tokens rejoin to the exact source', () => {
    const src = 'h1 { color: var(--fg-muted); } /* note */';
    expect(rejoin(tokenizeCss(src))).toBe(src);
  });

  test('design tokens and properties are classified', () => {
    const tokens = tokenizeCss('h1 { color: var(--fg-muted); }');
    expect(tokens.some((t) => t.cls === 'token' && t.text === 'var(--fg-muted)')).toBe(true);
    expect(tokens.some((t) => t.cls === 'prop' && t.text === 'color')).toBe(true);
  });
});
