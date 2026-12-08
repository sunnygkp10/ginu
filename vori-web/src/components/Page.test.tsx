import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Page } from './Page';

describe('Page', () => {
  it('owns the shared padding, column and fill', () => {
    render(<Page data-testid="p">x</Page>);
    const el = screen.getByTestId('p');
    for (const c of ['h-full', 'min-w-0', 'flex', 'flex-col', 'gap-lg', 'p-lg', 'md:px-2xl', 'md:py-xl']) expect(el).toHaveClass(c);
    expect(el).not.toHaveClass('overflow-y-auto');
  });

  it('keeps room under its last row for the floating voice bar', () => {
    render(<Page data-testid="p">x</Page>);
    expect(screen.getByTestId('p')).toHaveClass('page-voice-inset');
  });

  it('has exactly two gaps, scrolls on request, and passes its own classes through', () => {
    render(<Page data-testid="p" gap="loose" scroll natural className="relative">x</Page>);
    const el = screen.getByTestId('p');
    expect(el).toHaveClass('gap-xl', 'overflow-y-auto', 'relative');
    expect(el).not.toHaveClass('h-full');
    expect(el).not.toHaveClass('gap-lg');
  });

  it('is one sheet: it paints the sheet level and a caller cannot restyle it', () => {
    render(<Page data-testid="p" className="bg-raised shadow-elev-overlay relative">x</Page>);
    const el = screen.getByTestId('p');
    expect(el).toHaveAttribute('data-sheet', 'sheet');
    expect(el).toHaveClass('bg-sheet', 'rounded-sheet', 'relative');
    expect(el).not.toHaveClass('bg-raised');
    expect(el).not.toHaveClass('shadow-elev-overlay');
  });
});
