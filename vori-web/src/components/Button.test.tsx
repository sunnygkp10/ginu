/** Pins the secondary variant's border to a token that actually clears
 *  contrast against `--bg` — `--border-strong`
 *  was (1.3-1.7:1 against `--bg` in void/ink/paper, under the WCAG 1.4.11 3:1
 *  floor), reading as an invisible, borderless button, which is exactly the
 *  variant every onboarding Skip/Decline/Import-nothing action uses. */
import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { Button } from './Button';

describe('Button secondary variant', () => {
  test('borders with the same ink as its label, not --border-strong', () => {
    render(<Button variant="secondary">Skip</Button>);
    const button = screen.getByRole('button', { name: 'Skip' });
    expect(button.style.borderColor).toBe('var(--fg-muted)');
    expect(button.style.color).toBe('var(--fg-muted)');
  });

  test('primary is the editor\'s button where the host sets one, else the plain fill', () => {
    render(<Button variant="primary">Go</Button>);
    expect(screen.getByRole('button', { name: 'Go' }).style.background).toBe('var(--btn-bg, var(--fg))');
  });
});

describe('Button size', () => {
  test('each size takes its height from a control-height token, as a min-height', () => {
    render(<><Button size="compact">C</Button><Button>D</Button><Button size="touch">T</Button></>);
    expect(screen.getByRole('button', { name: 'C' }).className).toContain('min-h-[var(--control-h-compact)]');
    expect(screen.getByRole('button', { name: 'D' }).className).toContain('min-h-[var(--control-h)]');
    expect(screen.getByRole('button', { name: 'T' }).className).toContain('min-h-[var(--control-h-touch)]');
  });

  test('keeps the tap-target class and drops the per-button breakpoint', () => {
    render(<Button>X</Button>);
    const cls = screen.getByRole('button', { name: 'X' }).className;
    expect(cls).toContain('vori-tap-min');
    expect(cls).not.toContain('md:min-h-0');
  });
});
