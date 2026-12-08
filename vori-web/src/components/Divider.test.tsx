import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Divider, DividerGroup, ROW_RULE } from './Divider';

describe('Divider', () => {
  it.each(['bar', 'rail', 'row'] as const)('%s is aria-hidden and painted in --line', (p) => {
    const { container } = render(<Divider placement={p} />);
    const el = container.firstElementChild as HTMLElement;
    expect(el).toHaveAttribute('aria-hidden', 'true');
    expect(el.dataset.divider).toBe(p);
    expect(el.className).toContain('bg-line');
    expect(el.className).not.toMatch(/border\b/);
  });

  it('bar is vertical and half the bar tall, rail is 60% wide', () => {
    const { container } = render(<><Divider placement="bar" /><Divider placement="rail" /></>);
    const [bar, rail] = Array.from(container.children) as HTMLElement[];
    expect(bar.className).toContain('w-px');
    expect(bar.className).toContain('--pane-header-h)/2');
    expect(rail.className).toContain('w-3/5');
  });

  it('row is inset on both sides, so it never reaches the edge', () => {
    const { container } = render(<Divider placement="row" />);
    expect((container.firstElementChild as HTMLElement).className).toContain('mx-md');
  });

  it('a group draws its line from the rendered children only', () => {
    const { container } = render(<DividerGroup><span>a</span><span>b</span></DividerGroup>);
    expect(container.firstElementChild!.className).toContain('[&>*+*]:after:bg-line');
  });

  it.each(Object.keys(ROW_RULE) as (keyof typeof ROW_RULE)[])('the %s row rule is painted in --line and inset at both ends', (side) => {
    const c = ROW_RULE[side];
    expect(c).toContain(':bg-line');
    if (side === 'start') {
      expect(c).toContain(':top-[var(--space-md)]');
      expect(c).toContain(':bottom-[var(--space-md)]');
    } else {
      expect(c).toContain(':left-[var(--space-md)]');
      expect(c).toContain(':right-[var(--space-md)]');
    }
    expect(c).not.toMatch(/(^|\s)(?:[\w-]+:)*border-[tblr](\s|$)/);
  });
});
