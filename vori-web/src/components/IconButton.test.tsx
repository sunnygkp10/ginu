import { render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import userEvent from '@testing-library/user-event';
import { IconButton } from './IconButton';

describe('IconButton', () => {
  test('the label is the accessible name and the tooltip', () => {
    render(<IconButton label="Send"><svg /></IconButton>);
    const b = screen.getByRole('button', { name: 'Send' });
    expect(b.getAttribute('title')).toBe('Send');
  });

  test('is square at the control height and keeps the tap target', () => {
    render(<IconButton label="A"><svg /></IconButton>);
    const cls = screen.getByRole('button', { name: 'A' }).className;
    expect(cls).toContain('min-h-[var(--control-h)]');
    expect(cls).toContain('min-w-[var(--control-h)]');
    expect(cls).toContain('vori-tap-min');
  });

  test('size picks the matching token on both axes', () => {
    render(<IconButton label="C" size="compact"><svg /></IconButton>);
    const cls = screen.getByRole('button', { name: 'C' }).className;
    expect(cls).toContain('min-h-[var(--control-h-compact)]');
    expect(cls).toContain('min-w-[var(--control-h-compact)]');
  });

  test('variant styles and click work as on Button', async () => {
    const onClick = vi.fn();
    render(<IconButton label="Go" variant="primary" onClick={onClick}><svg /></IconButton>);
    const b = screen.getByRole('button', { name: 'Go' });
    expect(b.style.background).toBe('var(--btn-bg, var(--fg))');
    await userEvent.click(b);
    expect(onClick).toHaveBeenCalledOnce();
  });

  test('ghost has no outline or inline fill: it is classes, so hover can fill it', () => {
    render(<IconButton label="G" variant="ghost" size="compact"><svg /></IconButton>);
    const b = screen.getByRole('button', { name: 'G' });
    expect(b.className).toContain('hover:bg-hover-soft');
    expect(b.className).toContain('border-0');
    expect(b.style.background).toBe('');
    expect(b.style.border).toBe('');
    expect(b.className).toContain('md:min-h-[calc(var(--control-h-compact)-var(--space-2xs))]');
  });

  test('ghost shows pressed through aria-pressed', () => {
    render(<IconButton label="P" variant="ghost" aria-pressed><svg /></IconButton>);
    const b = screen.getByRole('button', { name: 'P' });
    expect(b.getAttribute('aria-pressed')).toBe('true');
    expect(b.className).toContain('aria-pressed:bg-hover-soft');
  });
});
