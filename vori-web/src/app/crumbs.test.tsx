/** An ancestor crumb is a link: muted ink, the accent on hover. It is never
 *  the listening state colour, which means state and nothing else. */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { Breadcrumb } from './crumbs';

vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => true }));

test('the parent crumb is muted ink with an accent hover, not the listening colour', () => {
  render(<MemoryRouter initialEntries={['/extensions/settings']}><Breadcrumb /></MemoryRouter>);
  const link = screen.getByRole('link', { name: 'Extensions' });
  expect(link).toHaveClass('text-fg-muted', 'hover:text-accent-text');
  expect(link.getAttribute('style') ?? '').not.toContain('--listening');
});
