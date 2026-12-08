/** permission modes §7.4 / T19: the header names the mode and opens Settings › Permissions. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useSession } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { TopBar } from './TopBar';
import { ModelModeChip } from './ModelModeChip';
import { modeId } from '../screens/settings/permissionModes';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn(), command: vi.fn() },
}));
vi.mock('./useBreakpoint', () => ({ useIsDesktop: () => true }));
beforeEach(() => {
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
  useWiredStore.setState({ ready: true, slices: new Set(['session']), acts: null });
});

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }

test('the desktop header shows one chip: model · mode from the session', () => {
  useSession.setState({ data: { ...useSession.getState().data, model: 'claude-opus-5', permission_mode: 'edit' } });
  render(<MemoryRouter><TopBar /></MemoryRouter>);
  expect(screen.getByRole('group', { name: /model and permission mode/ })).toHaveTextContent(/opus-5\s*·\s*Edit automatically/);
});

test('the chip is two plain links, each to where it is changed, with no menu or chevron', () => {
  const { container } = render(<MemoryRouter initialEntries={['/']}><ModelModeChip model="claude-opus-5" rawMode="full_auto" />
    <Routes><Route path="*" element={<Where />} /></Routes></MemoryRouter>);
  expect(screen.queryByRole('button')).toBeNull();
  expect(container.querySelector('svg')).toBeNull();
  expect(screen.getByRole('link', { name: /Model opus-5/ })).toHaveAttribute('href', '/settings/engine');
  fireEvent.click(screen.getByRole('link', { name: /Permission mode Full auto/ }));
  expect(screen.getByTestId('at')).toHaveTextContent('/settings/permissions');
});

test('an older backend’s CLI spelling is shown in Ginu’s words; nothing for what it cannot read', () => {
  expect(modeId('bypassPermissions')).toBe('full_auto');
  expect(modeId('plan')).toBe('read_only');
  expect(modeId('')).toBeNull();
  expect(modeId('yolo')).toBeNull();
  const { container } = render(<MemoryRouter><ModelModeChip model={undefined} rawMode="yolo" /></MemoryRouter>);
  expect(container.textContent).toBe('');
});
