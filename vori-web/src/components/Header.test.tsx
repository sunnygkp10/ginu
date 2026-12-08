import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PageHeader, PaneHeader, SectionHeader } from './Header';

describe('PaneHeader', () => {
  it('renders every slot in order on the pane-header class', () => {
    const { container } = render(
      <PaneHeader title="Notes" count={3} info={<i data-testid="info" />} actions={<button>go</button>} />,
    );
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).toContain('vori-pane-header');
    expect(root.className).toContain('after:bg-line');
    const text = Array.from(root.children).map((c) => c.textContent ?? '');
    expect(text[0]).toBe('Notes');
    expect(text[1]).toBe('3');
    expect(screen.getByTestId('info')).toBeTruthy();
    expect(root.lastElementChild?.className).toContain('ml-auto');
    expect(screen.getByRole('button', { name: 'go' })).toBeTruthy();
  });

  it('renders children where the title would, and spreads extra props', () => {
    render(<PaneHeader data-drag-handle data-testid="h" className="touch-none"><b>strip</b></PaneHeader>);
    const root = screen.getByTestId('h');
    expect(root.hasAttribute('data-drag-handle')).toBe(true);
    expect(root.className).toContain('touch-none');
    expect(root.className).toContain('vori-pane-header');
    expect(screen.getByText('strip')).toBeTruthy();
  });
});

describe('PageHeader', () => {
  it('is an h1 at the title role and semibold', () => {
    render(<PageHeader description="about" actions={<span>act</span>}>Settings</PageHeader>);
    const h = screen.getByRole('heading', { level: 1, name: 'Settings' });
    expect(h.className).toContain('text-title');
    expect(h.className).toContain('font-semibold');
    expect(screen.getByText('about')).toBeTruthy();
    expect(screen.getByText('act')).toBeTruthy();
  });
});

describe('SectionHeader', () => {
  it('is an h2 with the heading variant by default', () => {
    render(<SectionHeader>Group</SectionHeader>);
    const h = screen.getByRole('heading', { level: 2, name: 'Group' });
    expect(h.className).toContain('text-heading');
    expect(h.className).not.toContain('font-');
  });
  it('eyebrow is mono, label and uppercase', () => {
    render(<SectionHeader variant="eyebrow">Eyebrow</SectionHeader>);
    const h = screen.getByRole('heading', { level: 2 });
    expect(h.className).toContain('font-mono');
    expect(h.className).toContain('text-label');
    expect(h.className).toContain('uppercase');
  });
});
