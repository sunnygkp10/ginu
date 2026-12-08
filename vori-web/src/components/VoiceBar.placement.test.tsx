/** Mobile nav v2 C3: the floating bar is desktop only; a phone has the strip. */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useSession } from '../store/slices';
import { VoiceBar } from './VoiceBar';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), wake: vi.fn() } }));
const mode = vi.hoisted(() => ({ desktop: true }));
vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => mode.desktop }));

beforeEach(() => {
  mode.desktop = true;
  useSession.setState({ version: 1 });
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});
afterEach(() => { useSession.setState({ version: -1 }); });

const handle = () => screen.queryByRole('button', { name: /drag the voice bar/ });
const at = (path: string) => render(<MemoryRouter initialEntries={[path]}><VoiceBar /></MemoryRouter>);

test('desktop /agents mounts the floating bar', () => {
  at('/agents');
  expect(handle()).not.toBeNull();
});

test('desktop Home does not — its controls are on the input row', () => {
  at('/');
  expect(handle()).toBeNull();
});

test('a phone gets no floating bar on any route, nothing summons one', () => {
  mode.desktop = false;
  at('/agents');
  expect(handle()).toBeNull();
  expect(document.querySelector('[data-phone-island-toggle]')).toBeNull();
});

test('the pill publishes how much room it takes at the bottom, and takes it back when it goes', () => {
  const view = at('/agents');
  expect(document.documentElement.style.getPropertyValue('--voice-pill-clear')).toMatch(/^\d+px$/);
  view.unmount();
  expect(document.documentElement.style.getPropertyValue('--voice-pill-clear')).toBe('');
});

test('the page inset is published beside it and removed with it', () => {
  const view = at('/agents');
  expect(document.documentElement.style.getPropertyValue('--space-voice-bar')).toMatch(/^\d+px$/);
  view.unmount();
  expect(document.documentElement.style.getPropertyValue('--space-voice-bar')).toBe('');
});

test('Home and a phone publish nothing', () => {
  at('/');
  expect(document.documentElement.style.getPropertyValue('--space-voice-bar')).toBe('');
  expect(document.documentElement.style.getPropertyValue('--voice-pill-clear')).toBe('');
});
