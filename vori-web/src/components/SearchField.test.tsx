import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { SearchField } from './Field';

const css = readFileSync(resolve(process.cwd(), 'src/index.css'), 'utf8');

describe('SearchField focus treatment, decided once', () => {
  test('embedded: borderless, carries the embedded class and no bordered control chrome', () => {
    render(<SearchField embedded aria-label="find in header" />);
    const input = screen.getByLabelText('find in header');
    expect(input).toHaveClass('vori-embedded-field');
    expect(input.className).not.toMatch(/border-control-edge/);
  });

  test('bordered (default): the normal control, and no embedded class', () => {
    render(<SearchField aria-label="filter content" />);
    const input = screen.getByLabelText('filter content');
    expect(input).not.toHaveClass('vori-embedded-field');
    expect(input.className).toMatch(/border-control-edge/);
  });

  test('the embedded ring rule is a class rule that sets outline none (a utility would lose to the global rule)', () => {
    const rule = css.match(/\.vori-embedded-field:focus-visible\s*\{([^}]*)\}/);
    expect(rule, 'index.css must define .vori-embedded-field:focus-visible').not.toBeNull();
    expect(rule?.[1]).toMatch(/outline:\s*none/);
  });

  test('the global focus rule still rings every other input, so bordered fields keep the accessible ring', () => {
    expect(css).toMatch(/:is\(button, a, input, select, textarea, \[tabindex\]\):focus-visible\s*\{[^}]*outline:\s*2px solid var\(--border-focus\)/);
  });
});
