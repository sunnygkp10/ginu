/** Mobile nav v2 C2: the phone top bar — back · title · search · bell. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { TopBar } from './TopBar';
import { Breadcrumb } from './crumbs';
import { InfoIcon } from '../infopanel/InfoIcon';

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

function bar(path: string, page?: React.ReactNode) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <TopBar />
      {page}
      <Routes><Route path="*" element={<Where />} /></Routes>
    </MemoryRouter>,
  );
}

test('Home has no back arrow; search and bell are at the right', () => {
  bar('/');
  expect(screen.queryByRole('button', { name: /^back to/ })).toBeNull();
  expect(screen.getByRole('button', { name: 'search everything' })).toBeTruthy();
  expect(screen.getByRole('button', { name: /^attention/ })).toBeTruthy();
});

test('Home shows the Ginu brand, not a title, with the ⓘ in the bar', () => {
  bar('/');
  expect(screen.getAllByRole('button', { name: /^about / })).toHaveLength(1);
  expect(screen.getByText('Ginu')).toBeTruthy();
  expect(screen.queryByText('Home')).toBeNull();
  expect(screen.queryByRole('link', { name: /home$/ })).toBeNull();   // not a link
  expect(document.querySelector('header [data-ginu-beta]')).toBeTruthy();   // the beta tag rides the phone brand
});

test('every other tab shows its plain title and no brand', () => {
  bar('/live');
  expect(screen.getByText('Live')).toBeTruthy();
  expect(screen.queryByRole('img', { name: 'Ginu' })).toBeNull();
  expect(document.querySelector('header svg[role="img"]')).toBeNull();
});

test('/agents has a back arrow named for its parent, and the title, with its ⓘ in the bar', () => {
  bar('/agents');
  expect(screen.getByText('Agents')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'about Agents' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'back to Live' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/live');
});

test('a tab root other than Home has no back arrow', () => {
  bar('/library');
  expect(screen.getByText('Library')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /^back to/ })).toBeNull();
});

test('the phone bar carries none of the desktop chips', () => {
  bar('/agents');
  expect(screen.queryByRole('link', { name: /home$/ })).toBeNull();
  expect(screen.queryByRole('link', { name: 'Help' })).toBeNull();
  expect(document.querySelector('a[href="/help"]')).toBeNull();
});

test('a page draws no second ⓘ for the surface the phone bar owns, nor a trail', () => {
  bar('/agents', <><Breadcrumb /><InfoIcon surface="agents" /></>);
  // the bar's one, not the page's
  expect(screen.getAllByRole('button', { name: 'about Agents' })).toHaveLength(1);
  expect(document.querySelector('header [data-tour-icon="agents"]')).toBeTruthy();
  expect(screen.queryByRole('link', { name: 'Live' })).toBeNull();
});

test('an ⓘ for another surface inside a page is untouched', () => {
  bar('/agents', <InfoIcon surface="scratchpad" />);
  // the bar's own (agents) plus the scratchpad's
  expect(screen.getAllByRole('button', { name: /^about / })).toHaveLength(2);
});

test('desktop keeps its header: the home lockup and the help menu, and no back arrow', () => {
  mode.desktop = true;
  bar('/agents');
  expect(screen.getByRole('link', { name: /home$/ })).toHaveAttribute('href', '/');
  expect(screen.getByRole('button', { name: 'help and feedback' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^back to/ })).toBeNull();
});

test('desktop pages still draw their own trail and ⓘ', () => {
  mode.desktop = true;
  bar('/agents/x', <><Breadcrumb /><InfoIcon surface="agents" /></>);
  expect(screen.getAllByRole('button', { name: 'about Agents' })).toHaveLength(1);
  expect(screen.getByRole('link', { name: 'Agents' })).toBeTruthy();
});
