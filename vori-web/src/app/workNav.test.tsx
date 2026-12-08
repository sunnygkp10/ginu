/** Work redesign B1: Work is served by the manifest's ChildNav like Settings and
 *  Extensions — two rows, no content, and (Q6) the same row is the phone's tabs. */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ChildNav } from './nav';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));
beforeEach(() => {
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});

test('Work nav is exactly the two manifest rows: no projects, no search, no toggle', () => {
  render(<MemoryRouter initialEntries={['/work/projects']}><ChildNav /></MemoryRouter>);
  const nav = screen.getByRole('navigation', { name: 'Work sections' });
  expect(Array.from(nav.querySelectorAll('a')).map((a) => a.getAttribute('href'))).toEqual(['/work/products', '/work/projects']);
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: /projects/ })).toHaveAttribute('aria-current', 'page');
});

test('on a phone the same row stays drawn, so it is the Products/Projects switch', () => {
  render(<MemoryRouter initialEntries={['/work/products']}><ChildNav /></MemoryRouter>);
  const cls = screen.getByRole('navigation', { name: 'Work sections' }).className;
  expect(cls).not.toMatch(/(^|\s)hidden(\s|$)/);
});
