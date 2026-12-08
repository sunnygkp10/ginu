import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { Count, Tag } from './Tag';

describe('Tag', () => {
  test('neutral is the pasted chip, and uppercase', () => {
    render(<Tag>cron</Tag>);
    const cls = screen.getByText('cron').className;
    for (const c of ['rounded-sm', 'border-transparent', 'bg-hover-soft', 'px-xs', 'py-3xs', 'font-mono', 'text-label', 'text-fg-faint', 'uppercase']) {
      expect(cls.split(' ')).toContain(c);
    }
  });

  test('accent carries the accent border and text', () => {
    render(<Tag tone="accent">1.2.3 ready</Tag>);
    const cls = screen.getByText('1.2.3 ready').className.split(' ');
    expect(cls).not.toContain('border-accent');
    expect(cls).toContain('border-transparent');
    expect(cls).toContain('text-accent');
    expect(cls).toContain('uppercase');
  });

  test('status reads the named token for its text colour', () => {
    render(<Tag tone="status" color="thinking">analyst</Tag>);
    const el = screen.getByText('analyst');
    expect(el.style.color).toBe('var(--thinking)');
    expect(el.style.getPropertyValue('--tag-tint')).toBe('var(--thinking)');
    expect(el.className).toContain('color-mix(in_srgb,var(--tag-tint');
    expect(el.style.borderColor).toBe('');
    expect(el.className.split(' ')).toContain('uppercase');
  });

  test('verbatim keeps the user\'s own text at body size, uncased', () => {
    render(<Tag verbatim>kubectl</Tag>);
    const cls = screen.getByText('kubectl').className.split(' ');
    expect(cls).toContain('text-body');
    expect(cls).not.toContain('text-label');
    expect(cls).not.toContain('uppercase');
  });

  test('passes className, title and children through', () => {
    render(<Tag className="gap-2xs" title="why">x<b>y</b></Tag>);
    const el = screen.getByTitle('why');
    expect(el.className).toContain('gap-2xs');
    expect(el.textContent).toBe('xy');
  });
});

describe('Count', () => {
  test('is plain faint mono label text, with no border', () => {
    render(<Count>12</Count>);
    const cls = screen.getByText('12').className.split(' ');
    expect(cls).toEqual(expect.arrayContaining(['font-mono', 'text-label', 'text-fg-faint']));
    expect(cls).not.toContain('border');
  });
});
