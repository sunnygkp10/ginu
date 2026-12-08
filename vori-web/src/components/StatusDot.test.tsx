import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { StatusDot } from './StatusDot';

describe('StatusDot', () => {
  test('sm is 6px and md is 8px, both round', () => {
    render(<><StatusDot data-testid="s" /><StatusDot data-testid="m" size="md" /></>);
    const s = screen.getByTestId('s').className.split(' ');
    const m = screen.getByTestId('m').className.split(' ');
    expect(s).toEqual(expect.arrayContaining(['h-1.5', 'w-1.5', 'rounded-pill']));
    expect(m).toEqual(expect.arrayContaining(['h-2', 'w-2', 'rounded-pill']));
  });

  test('colour is a token name', () => {
    render(<StatusDot data-testid="d" color="ok" />);
    expect(screen.getByTestId('d').style.background).toBe('var(--ok)');
  });

  test('hollow is a ring in the colour, not a fill', () => {
    render(<StatusDot data-testid="d" color="fg-faint" hollow />);
    const el = screen.getByTestId('d');
    expect(el.style.borderColor).toBe('var(--fg-faint)');
    expect(el.style.background).toBe('');
  });

  test('with no colour it follows the text colour', () => {
    render(<StatusDot data-testid="d" />);
    expect(screen.getByTestId('d').className).toContain('bg-current');
  });

  test('a label makes it a named image; otherwise it is hidden', () => {
    render(<><StatusDot label="needs you" /><StatusDot data-testid="x" /></>);
    expect(screen.getByRole('img', { name: 'needs you' })).toBeTruthy();
    expect(screen.getByTestId('x').getAttribute('aria-hidden')).toBe('true');
  });

  test('className passes through for positioning and motion', () => {
    render(<StatusDot data-testid="d" className="absolute animate-pulse" />);
    expect(screen.getByTestId('d').className).toContain('animate-pulse');
  });
});
