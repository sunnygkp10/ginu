/** Mobile nav v2 C1: the phone's four tabs. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { PhoneBottomChrome as PhoneTabBar } from './nav';
import { useAgents, useAttention, useExtActivity, usePermissions, useUpdates } from '../store/slices';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));

const mode = vi.hoisted(() => ({ desktop: false }));
vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

type Settable = { setState: (p: Record<string, unknown>) => void; getState: () => { data: unknown } };
const slice = (s: unknown) => s as Settable;
const set = (s: unknown, patch: Record<string, unknown>) => slice(s).setState(patch);

beforeEach(() => {
  mode.desktop = false;
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});
afterEach(() => {
  for (const s of [useAgents, useAttention, useExtActivity, usePermissions, useUpdates]) {
    set(s, { version: -1, gap: false });
  }
});

function Where() { const l = useLocation(); return <span data-testid="at">{l.pathname}</span>; }

function bar(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <PhoneTabBar />
      <Routes><Route path="*" element={<Where />} /></Routes>
    </MemoryRouter>,
  );
}

function allReceived() {
  act(() => {
    for (const s of [useAgents, useAttention, useExtActivity, usePermissions]) {
      set(s, { version: 1, gap: false });
    }
  });
}

test('four tabs with their hrefs, the fourth is More', () => {
  bar();
  expect(screen.getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/');
  expect(screen.getByRole('link', { name: 'Live' })).toHaveAttribute('href', '/live');
  expect(screen.getByRole('link', { name: 'Library' })).toHaveAttribute('href', '/library');
  expect(screen.getByRole('link', { name: 'More' })).toHaveAttribute('href', '/more');
  expect(screen.queryByRole('link', { name: 'Profile' })).toBeNull();
});

test('the lit tab follows the chrome table, an inner page lights its parent tab', () => {
  bar('/agents');
  expect(screen.getByRole('link', { name: 'Live' })).toHaveAttribute('aria-current', 'page');
  expect(screen.getByRole('link', { name: 'Home' })).not.toHaveAttribute('aria-current');
});

test('desktop renders no phone bar at all', () => {
  mode.desktop = true;
  bar();
  expect(screen.queryByRole('link', { name: 'Live' })).toBeNull();
});

test('Live shows a loading placeholder, not a number, until its slices arrive', () => {
  bar();
  expect(screen.getByRole('status', { name: 'Loading needs-you count' })).toBeTruthy();
  allReceived();
  expect(screen.queryByRole('status', { name: 'Loading needs-you count' })).toBeNull();
});

test('Live badge is absent at 0 and shows the stage count when something needs you', () => {
  bar();
  allReceived();
  expect(screen.queryByLabelText(/need you/)).toBeNull();
  act(() => {
    set(usePermissions, {
      data: { ...(usePermissions.getState().data as object),
        pending: [{ id: 'p1', agent: 'a1', tool: 'Bash', summary: 'x', at: 1 }] },
    });
  });
  expect(screen.getByLabelText('1 need you')).toBeTruthy();
});

test('Live badge ignores finished-unreviewed work: 5 done + 1 blocked reads 1, and 5 done alone reads nothing', () => {
  bar();
  allReceived();
  act(() => { set(usePermissions, { data: { ...(usePermissions.getState().data as object), pending: [] } }); });
  const rec = (label: string, status: string) => [label, { label, status, needs_you: true, updated_at: 100, terminal_at: 100, spawned_at: 1 }];
  const done = [1, 2, 3, 4, 5].map((i) => rec(`d${i}`, 'done'));
  act(() => { set(useAgents, { data: { agents: Object.fromEntries(done) } }); });
  expect(screen.queryByLabelText(/need you/)).toBeNull();
  act(() => { set(useAgents, { data: { agents: Object.fromEntries([...done, rec('b1', 'blocked')]) } }); });
  expect(screen.getByLabelText('1 need you')).toBeTruthy();
});

test('a slice catching up (gap) puts the placeholder back rather than a stale count', () => {
  bar();
  allReceived();
  act(() => { set(useAgents, { gap: true }); });
  expect(screen.getByRole('status', { name: 'Loading needs-you count' })).toBeTruthy();
});

test('the avatar pip follows the updates slice and respects dismissal', () => {
  const { container } = bar();
  expect(container.querySelector('[data-update-pip]')).toBeNull();
  act(() => {
    set(useUpdates, { version: 1, data: { ...(useUpdates.getState().data as object), available: true, latest: '0.3.0', dismissed: '' } });
  });
  expect(container.querySelector('[data-update-pip]')).not.toBeNull();
  act(() => {
    set(useUpdates, { data: { ...(useUpdates.getState().data as object), dismissed: '0.3.0' } });
  });
  expect(container.querySelector('[data-update-pip]')).toBeNull();
});

test('a tab tap replaces the history entry, so back skips the tab it left', () => {
  function Back() { const nav = useNavigate(); return <button onClick={() => nav(-1)}>back</button>; }
  render(
    <MemoryRouter initialEntries={['/', '/live']} initialIndex={1}>
      <PhoneTabBar />
      <Back />
      <Routes><Route path="*" element={<Where />} /></Routes>
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByRole('link', { name: 'Library' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/library');
  fireEvent.click(screen.getByRole('button', { name: 'back' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/');   // not /live
});

test('Live counts only what a lane is stopped on: of a review, a reminder and an approval the server sent, it reads 1', () => {
  bar();
  allReceived();
  const item = (id: string, kind: string) => ({ id, action: `Do ${id}`, kind, why: '', ref: '', goal_kind: '', goal_id: '',
    source_kind: 'lane', source_id: 'r', parts: [], n_parts: 0, done_when: 'manual', due_at: 0, not_before: 0,
    facts: {}, state: 'open', raised_at: 1, seen_at: 0, closed_at: 0, closed_by: '', closed_note: '' });
  act(() => {
    set(useAttention, {
      data: { ...(useAttention.getState().data as object),
        items: [item('att_1', 'review'), item('att_2', 'do'), item('perm:a:1', 'approve')] },
    });
  });
  expect(screen.getByLabelText('1 need you')).toBeTruthy();
});
