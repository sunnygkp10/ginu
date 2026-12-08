// Render wrapper for component tests: `Tooltip` (components/Tooltip.tsx)
// throws without a `TooltipProvider` ancestor, and App.tsx normally
// supplies exactly one at the root — tests render in isolation, so they
// need their own. Any *.test.tsx that renders a component using Tooltip
// (directly or via StatusPill/StateGlyph-style composition) should use
// this instead of `render` from @testing-library/react directly.
import { fireEvent, render, screen, within, type RenderOptions } from '@testing-library/react';
import type { ReactElement } from 'react';
import { TooltipProvider } from './components/Tooltip';

export function renderWithProviders(ui: ReactElement, options?: RenderOptions) {
  return render(ui, { wrapper: TooltipProvider, ...options });
}

/** Open a Dropdown and return queries scoped to its listbox. */
export function openDropdown(box: HTMLElement) {
  if (box.getAttribute('aria-expanded') !== 'true') fireEvent.click(box);
  return within(screen.getByRole('listbox'));
}

/** Drive a Dropdown the way a person does: open it, click the row with this value. */
export function chooseOption(box: HTMLElement, value: string) {
  if (box.getAttribute('aria-expanded') !== 'true') fireEvent.click(box);
  const row = screen.getByRole('listbox').querySelector(`[role="option"][data-value="${value}"]`);
  if (!row) throw new Error(`no option with value "${value}"`);
  fireEvent.click(row);
}
