/** Mobile nav v2 E2: Extensions pages on a phone — no second child row, and the
 *  top bar's back arrow goes to the one-level-up page. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ChildNav } from './nav';
import { TopBar } from './TopBar';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));
const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

beforeEach(() => {
  mode.desktop = false;
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }
function at(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <TopBar />
      <ChildNav />
      <Routes><Route path="*" element={<Where />} /></Routes>
    </MemoryRouter>,
  );
}
/** happy-dom does not run Tailwind, so "not drawn below md" is the class pair */
const column = () => screen.getByRole('navigation', { name: 'Extensions sections', hidden: true });

test('the child row is hidden below md and kept from md up', () => {
  at('/extensions/skills');
  expect(column().className).toMatch(/(^|\s)hidden(\s|$)/);
  expect(column().className).toMatch(/md:flex/);
});

test('a list page backs to Settings', () => {
  at('/extensions/skills');
  fireEvent.click(screen.getByRole('button', { name: 'back to Settings' }));
  expect(screen.getByTestId('at').textContent).toBe('/settings');
});

test('a detail page backs to its list', () => {
  at('/extensions/skills/my-skill');
  expect(column().className).toMatch(/(^|\s)hidden(\s|$)/);
  fireEvent.click(screen.getByRole('button', { name: /^back to / }));
  expect(screen.getByTestId('at').textContent).toBe('/extensions/skills');
});

test('the desktop column lists vocabulary and extensions settings, selects and navigates', () => {
  mode.desktop = true;
  at('/extensions/vocabulary');
  const nav = column();
  const rows = Array.from(nav.querySelectorAll<HTMLAnchorElement>('[data-child-row]'));
  expect(rows.map((r) => r.getAttribute('href'))).toEqual([
    '/extensions/agents', '/extensions/skills', '/extensions/triggers', '/extensions/surfaces',
    '/extensions/integrations', '/extensions/workflows', '/extensions/vocabulary', '/extensions/settings',
  ]);
  const current = rows.filter((r) => r.getAttribute('aria-current') === 'page');
  expect(current.map((r) => r.getAttribute('href'))).toEqual(['/extensions/vocabulary']);
  fireEvent.click(rows[7]);
  expect(screen.getByTestId('at').textContent).toBe('/extensions/settings');
  const after = Array.from(column().querySelectorAll<HTMLAnchorElement>('[data-child-row]'))
    .filter((r) => r.getAttribute('aria-current') === 'page');
  expect(after.map((r) => r.getAttribute('href'))).toEqual(['/extensions/settings']);
});
