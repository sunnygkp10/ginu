import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Sheet, layoutOnly, type SheetLevel } from './Sheet';

const PAINT: Record<SheetLevel, string[]> = {
  sheet: ['bg-sheet', 'border-edge', 'rounded-sheet', 'shadow-elev-sheet'],
  raised: ['bg-raised', 'border-edge', 'rounded-raised', 'shadow-elev-raised'],
  overlay: ['bg-overlay', 'border-line', 'rounded-raised', 'shadow-elev-overlay'],
  well: ['bg-sunken', 'border-edge', 'rounded-sm'],
};

describe('Sheet', () => {
  for (const level of Object.keys(PAINT) as SheetLevel[]) {
    it(`${level} paints its own tokens`, () => {
      const { container } = render(<Sheet level={level}>x</Sheet>);
      const el = container.firstElementChild as HTMLElement;
      expect(el.dataset.sheet).toBe(level);
      for (const c of PAINT[level]) expect(el.classList.contains(c), c).toBe(true);
    });
  }

  it("a caller's className cannot set a surface", () => {
    const { container } = render(
      <Sheet level="sheet" className="flex min-h-0 bg-error md:bg-raised border-line rounded-md shadow-elev-overlay hover:ring-2 flex-1">x</Sheet>,
    );
    const el = container.firstElementChild as HTMLElement;
    for (const bad of ['bg-error', 'md:bg-raised', 'border-line', 'rounded-md', 'shadow-elev-overlay', 'hover:ring-2']) {
      expect(el.classList.contains(bad), bad).toBe(false);
    }
    for (const ok of ['flex', 'min-h-0', 'flex-1', 'bg-sheet']) expect(el.classList.contains(ok), ok).toBe(true);
  });

  it('an overlay can take the dialog radius, a flush right edge, and a full phone screen', () => {
    const dialog = render(<Sheet level="overlay" corner="sheet" phone="full">x</Sheet>).container.firstElementChild as HTMLElement;
    for (const c of ['bg-overlay', 'rounded-sheet', 'max-md:rounded-none', 'max-md:border-0']) expect(dialog.classList.contains(c), c).toBe(true);
    expect(dialog.classList.contains('rounded-raised')).toBe(false);
    const panel = render(<Sheet level="overlay" flush="right">x</Sheet>).container.firstElementChild as HTMLElement;
    for (const c of ['bg-overlay', 'border-l', 'border-line']) expect(panel.classList.contains(c), c).toBe(true);
    expect(panel.className).not.toMatch(/rounded/);
  });

  it('renders the element it is asked for', () => {
    const { container } = render(<Sheet level="sheet" as="nav">x</Sheet>);
    expect(container.firstElementChild?.tagName).toBe('NAV');
  });

  it('layoutOnly keeps layout utilities', () => {
    expect(layoutOnly('flex  gap-md border-b px-lg')).toBe('flex gap-md px-lg');
  });
});
