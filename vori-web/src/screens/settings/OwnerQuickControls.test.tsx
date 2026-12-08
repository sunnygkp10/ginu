import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { OwnerState } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { OwnerDetection } from './OwnerDetection';
import { OwnerQuickControls } from './OwnerQuickControls';

const send = vi.fn();
const remote = vi.hoisted(() => ({ is: false }));
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
vi.mock('../../remote/connect', async (orig) => ({ ...(await orig<object>()), isRemoteClient: () => remote.is }));
const base = useSettings.getState().data;

const owner = (patch: Partial<OwnerState> = {}): OwnerState => ({
  available: true, active: true, protecting: true, preference: 'default', env_override: null,
  guest_open: false, can_record: true, record_blocker: null,
  print: { status: 'recorded', recorded_at: 1791000000, samples: 5 }, enrolment: null, notice: null, ...patch,
});
const setOwner = (o: OwnerState | undefined) => act(() => { useSettings.getState().apply({ ...base, owner: o }, -1); });
function Where() { const loc = useLocation(); return <output data-testid="where">{loc.pathname + loc.search}</output>; }
const mount = (withToggle = true) => render(<MemoryRouter><Routes><Route path="*" element={<><OwnerQuickControls withToggle={withToggle} /><Where /></>} /></Routes></MemoryRouter>);

beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(['settings']), acts: new Set(['owner_set', 'owner_enrol_start', 'owner_enrol_cancel', 'owner_enrol_close', 'owner_delete_print', 'owner_notice_dismiss']) }); });
afterEach(() => { remote.is = false; useSettings.getState().apply(base, -1); });

test('the toggle reflects the shared setting and sends owner_set, spinning while pending', () => {
  setOwner(owner()); mount();
  const toggle = screen.getByRole('switch', { name: 'Owner detection' });
  expect(toggle).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(toggle);
  expect(send).toHaveBeenCalledWith('owner_set', { enabled: false }, expect.any(Function));
  expect(toggle).toHaveAttribute('aria-busy', 'true');
  setOwner(owner({ active: false, protecting: false }));
  act(() => send.mock.calls[0][2](true, ''));
  expect(screen.getByRole('switch', { name: 'Owner detection' })).toHaveAttribute('aria-checked', 'false');
  expect(screen.getByRole('switch', { name: 'Owner detection' })).not.toHaveAttribute('aria-busy', 'true');
});

test('it is the same setting as Settings: both switches follow one state', () => {
  setOwner(owner({ active: false, protecting: false }));
  render(<MemoryRouter><OwnerQuickControls withToggle /><OwnerDetection /></MemoryRouter>);
  const switches = screen.getAllByRole('switch', { name: 'Owner detection' });
  expect(switches).toHaveLength(2);
  expect(switches.every((s) => s.getAttribute('aria-checked') === 'false')).toBe(true);
  setOwner(owner());
  expect(screen.getAllByRole('switch', { name: 'Owner detection' }).every((s) => s.getAttribute('aria-checked') === 'true')).toBe(true);
});

test.each([
  ['no voiceprint', owner({ print: { status: 'none', recorded_at: null, samples: 0 } })],
  ['an unusable voiceprint', owner({ print: { status: 'legacy', recorded_at: null, samples: 0 } })],
  ['an older backend with no owner state', undefined],
])('hidden with %s', (_n, o) => {
  setOwner(o); mount();
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.queryByRole('link', { name: 'Re-record voiceprint' })).toBeNull();
});

test('the link opens the guided recording on the Listening tab', () => {
  setOwner(owner()); mount();
  const link = screen.getByRole('link', { name: 'Re-record voiceprint' });
  expect(link).toHaveAttribute('href', '/settings/voice?tab=Listening&record=1');
  fireEvent.click(link);
  expect(screen.getByTestId('where')).toHaveTextContent('/settings/voice?tab=Listening&record=1');
});

test('hidden over a remote connection', () => {
  remote.is = true; setOwner(owner()); mount();
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.queryByRole('link', { name: 'Re-record voiceprint' })).toBeNull();
});

// --- per microphone
const withPrints = (mic: OwnerState['mic']) => owner({
  prints: [{ key_id: 'a1b2c3d4e5f6', label: 'MacBook Pro Microphone', in_use: !!mic?.has_print, connected: true, status: 'recorded', recorded_at: 1791000000, samples: 5 }],
  mic,
});

test('on a mic with its own voiceprint: re-record that one', () => {
  setOwner(withPrints({ key_id: 'a1b2c3d4e5f6', label: 'MacBook Pro Microphone', has_print: true })); mount();
  expect(screen.getByText('Your voiceprint for this microphone. If Ginu ignores you on it, re-record it here or turn this off.')).toBeVisible();
  expect(screen.getByRole('link', { name: 'Re-record voiceprint for this mic' })).toHaveAttribute('href', '/settings/voice?tab=Listening&record=1');
});

test('on a mic with none (others exist): record one, and say the others are used more loosely', () => {
  setOwner(withPrints({ key_id: 'ffffffffffff', label: 'AirPods Pro', has_print: false })); mount();
  expect(screen.getByText('No voiceprint for this microphone yet. Ginu is using your others, more loosely.')).toBeVisible();
  expect(screen.getByRole('link', { name: 'Record a voiceprint for this mic' })).toHaveAttribute('href', '/settings/voice?tab=Listening&record=1');
  expect(screen.getByRole('switch', { name: 'Owner detection' })).toHaveAttribute('aria-checked', 'true');
});

test('a computer that can’t tell mics apart keeps the single-voiceprint wording', () => {
  setOwner(withPrints({ key_id: null, label: 'USB Mic', has_print: false })); mount();
  expect(screen.getByRole('link', { name: 'Re-record voiceprint' })).toBeVisible();
});

test('per-mic state over a remote connection: still hidden', () => {
  remote.is = true; setOwner(withPrints({ key_id: 'ffffffffffff', label: 'AirPods Pro', has_print: false })); mount();
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.queryByRole('link')).toBeNull();
});

test('unwired (an older backend without owner_set): hidden', () => {
  useWiredStore.setState({ acts: new Set([]) });
  setOwner(withPrints({ key_id: 'ffffffffffff', label: 'AirPods Pro', has_print: false })); mount();
  expect(screen.queryByRole('switch')).toBeNull();
});

// --- Settings > Voice > Devices: status, no switch
test('Devices: no switch; a tick and Re-record when this mic has a print', () => {
  setOwner(withPrints({ key_id: 'a1b2c3d4e5f6', label: 'MacBook Pro Microphone', has_print: true })); mount(false);
  expect(screen.queryByRole('switch')).toBeNull();
  expect(screen.getByText('Voice fingerprint recorded for this mic')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Re-record' }));
  expect(screen.getByTestId('where')).toHaveTextContent('/settings/voice?tab=Listening&record=1');
});

test('Devices: a mic with none gets a clear record action, even with no voiceprint anywhere', () => {
  setOwner(withPrints({ key_id: 'ffffffffffff', label: 'AirPods Pro', has_print: false })); mount(false);
  expect(screen.getByText(/so Ginu knows it is you on it/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Record a voice fingerprint' })).toBeEnabled();
  setOwner(owner({ print: { status: 'none', recorded_at: null, samples: 0 } }));
  expect(screen.getByRole('button', { name: 'Record a voice fingerprint' })).toBeVisible();
});

test('Devices: hidden remotely and on an older backend', () => {
  setOwner(undefined); mount(false); expect(screen.queryByRole('button')).toBeNull();
});
