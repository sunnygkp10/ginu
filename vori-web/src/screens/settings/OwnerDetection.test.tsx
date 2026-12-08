import { act, fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { OwnerPrintRow, OwnerState } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { OwnerDetection, OwnerNotice } from './OwnerDetection';
import { VoiceGroup } from './Voice';

const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = useSettings.getState().data;
const ACTS = ['owner_set', 'owner_enrol_start', 'owner_enrol_cancel', 'owner_enrol_close', 'owner_delete_print', 'owner_notice_dismiss', 'owner_set_line', 'set_eagerness'];

const owner = (patch: Partial<OwnerState> = {}): OwnerState => ({
  available: true, active: false, protecting: false, preference: 'default', env_override: null,
  guest_open: false, can_record: true, record_blocker: null,
  print: { status: 'none', recorded_at: null, samples: 0 },
  enrolment: null, notice: null, ...patch,
});
const recorded = (patch: Partial<OwnerState> = {}) => owner({ active: true, protecting: true, print: { status: 'recorded', recorded_at: 1791000000, samples: 5 }, ...patch });
const items = (oks: (boolean | null)[], reason = 'Too noisy. There’s too much background sound.') =>
  oks.map((ok, i) => ({ n: i + 1, ok, reason: ok === false ? reason : null }));
const running = (oks: (boolean | null)[], state: 'listening' | 'checking' | 'prompting' = 'listening') => ({
  state, step: oks.findIndex((o) => o !== true) + 1, total: 5, done: oks.filter((o) => o === true).length,
  prompt: 'Please read every word at your normal speaking pace and volume.', items: items(oks), tip: null, message: null,
});

const setOwner = (o: OwnerState | undefined) => useSettings.getState().apply({ ...base, owner: o }, -1);
function Where() { const loc = useLocation(); return <output data-testid="where">{loc.pathname + loc.search}</output>; }
const mount = (path = '/settings/voice') => render(<MemoryRouter initialEntries={[path]}><Routes><Route path="*" element={<><OwnerDetection /><Where /></>} /></Routes></MemoryRouter>);

beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(['settings']), acts: new Set(ACTS) }); });
afterEach(() => { useSettings.getState().apply(base, -1); });

test.each([
  ['none', owner(), 'No voiceprint recorded', 'Record my voiceprint'],
  ['legacy', owner({ print: { status: 'legacy', recorded_at: null, samples: 0 } }), 'An older voiceprint is on file and is not used. Record a new one.', 'Record my voiceprint'],
  ['unreadable', owner({ print: { status: 'unreadable', recorded_at: null, samples: 0 } }), 'The voiceprint file could not be read. It was set aside.', 'Record my voiceprint'],
  ['recorded', recorded(), 'Voiceprint recorded', 'Re-record my voiceprint'],
] as const)('status %s renders its text and its record button', (_k, o, text, button) => {
  setOwner(o); mount();
  expect(screen.getByText(text)).toBeVisible();
  expect(screen.getByRole('button', { name: button })).toBeEnabled();
});

test('recorded shows the green check with date and sample count, and keeps the old print while re-recording', () => {
  setOwner(recorded()); mount();
  const row = screen.getByText('Voiceprint recorded').closest('p')!;
  expect(row.querySelector('svg.text-ok')).not.toBeNull();
  expect(row).toHaveTextContent('5 samples');
  expect(row).toHaveTextContent(/2026/);
  expect(screen.getByText(/keeps your current voiceprint in use/)).toBeVisible();
});

test('the toggle reports the real state and sends owner_set', () => {
  setOwner(recorded()); mount();
  const toggle = screen.getByRole('switch', { name: 'Owner detection' });
  expect(toggle).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(toggle);
  expect(send).toHaveBeenCalledWith('owner_set', { enabled: false }, expect.any(Function));
  expect(toggle).toHaveAttribute('aria-busy', 'true');
  act(() => send.mock.calls[0][2](true, 'Owner detection is off.'));
  expect(screen.getByText('Owner detection is off.')).toBeVisible();
});

test('turning on with no voiceprint opens the guided intro with the advice', () => {
  setOwner(owner()); mount();
  fireEvent.click(screen.getByRole('switch', { name: 'Owner detection' }));
  act(() => send.mock.calls[0][2](true, 'On. Record a voiceprint to start protecting.'));
  const intro = screen.getByRole('group', { name: 'Before you record' });
  expect(within(intro).getByText('Find a quiet room.')).toBeVisible();
  expect(within(intro).getByText('Only you should be speaking.')).toBeVisible();
  expect(within(intro).getByText(/Record on the microphone you use/)).toBeVisible();
  expect(within(intro).getByText(/This is advice; Ginu doesn’t check it/)).toBeVisible();
  fireEvent.click(within(intro).getByRole('button', { name: 'Start' }));
  expect(send).toHaveBeenLastCalledWith('owner_enrol_start', {}, expect.any(Function));
});

test('active without a recorded print says it is not protecting yet', () => {
  setOwner(owner({ active: true, preference: 'on' })); mount();
  expect(screen.getByText(/no voiceprint is recorded, so it isn’t protecting yet/)).toBeVisible();
});

test('an environment override disables the switch and says why', () => {
  setOwner(recorded({ env_override: 'on' })); mount();
  expect(screen.getByRole('switch', { name: 'Owner detection' })).toBeDisabled();
  expect(screen.getByText(/VORI_OWNER_VERIFY/)).toBeVisible();
});

test('during enrolment: phrase, n of 5, green ticks with text, a rejected slot with its reason and Try again', () => {
  const oks = [true, true, true, false, null];
  setOwner(owner({ enrolment: running(oks) })); mount();
  expect(screen.getByText('Please read every word at your normal speaking pace and volume.')).toBeVisible();
  expect(screen.getByText('3 of 5 done')).toBeVisible();
  expect(screen.getByRole('progressbar', { name: 'Voiceprint samples recorded' })).toHaveAttribute('aria-valuenow', '3');
  expect(screen.getByText('Read the phrase now.')).toBeVisible();
  for (const n of [1, 2, 3]) {
    const tick = screen.getByText(`Sample ${n}: good`).closest('li')!;
    expect(tick.querySelector('svg.text-ok')).not.toBeNull();
  }
  const bad = screen.getByText(/Sample 4: Too noisy/).closest('li')!;
  expect(bad).toHaveTextContent('Try again.');
  expect(screen.getByText('Sample 5: waiting')).toBeVisible();
  expect(screen.getByText('Recording… 3 of 5')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Delete my voiceprint' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Cancel recording' }));
  expect(send).toHaveBeenCalledWith('owner_enrol_cancel', {}, expect.any(Function));
});

test('a tip shows after repeated failures', () => {
  setOwner(owner({ enrolment: { ...running([true, false, null, null, null]), tip: 'Move somewhere quieter, or turn off the fan, TV or music.' } })); mount();
  expect(screen.getByText('Move somewhere quieter, or turn off the fan, TV or music.')).toBeVisible();
});

test('finished shows Voiceprint saved and that detection is on; Done closes it', () => {
  setOwner(recorded({ enrolment: { ...running([true, true, true, true, true]), state: 'finished', message: 'Voiceprint saved.' } })); mount();
  expect(screen.getByText('Voiceprint saved')).toBeVisible();
  expect(screen.getByText('Owner detection is on.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Done' }));
  expect(send).toHaveBeenCalledWith('owner_enrol_close', {}, expect.any(Function));
  act(() => { send.mock.calls[0][2](true, 'Closed.'); setOwner(recorded()); });
  expect(screen.getByText('Voiceprint recorded')).toBeVisible();
});

test('cancelled or failed says nothing was saved', () => {
  setOwner(owner({ enrolment: { ...running([true, null, null, null, null]), state: 'cancelled', message: 'Cancelled. Nothing was saved.' } })); mount();
  expect(screen.getByText('Nothing was saved')).toBeVisible();
  expect(screen.getByText('Cancelled. Nothing was saved.')).toBeVisible();
});

test('delete asks to confirm before sending, and is disabled with no print', () => {
  setOwner(owner()); const { unmount } = mount();
  expect(screen.getByRole('button', { name: 'Delete my voiceprint' })).toBeDisabled();
  unmount();
  setOwner(recorded()); mount();
  fireEvent.click(screen.getByRole('button', { name: 'Delete my voiceprint' }));
  expect(send).not.toHaveBeenCalled();
  const dialog = screen.getByRole('dialog', { name: 'Delete your voiceprint?' });
  expect(within(dialog).getByText(/can’t be recovered/)).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
  expect(send).toHaveBeenCalledWith('owner_delete_print', {}, expect.any(Function));
});

test('Record is disabled with the reason when recording is not possible here', () => {
  setOwner(owner({ can_record: false, record_blocker: 'Record at the computer’s microphone, not the phone.' })); mount();
  expect(screen.getByRole('button', { name: 'Record my voiceprint' })).toBeDisabled();
  expect(screen.getByText('Record at the computer’s microphone, not the phone.')).toBeVisible();
});

test('the notice banner offers Re-record, Turn off and Dismiss, each doing its own thing', () => {
  setOwner(recorded({ notice: { kind: 'near_miss', since: 1, count: 3 } }));
  render(<MemoryRouter initialEntries={['/']}><Routes><Route path="*" element={<><OwnerNotice /><Where /></>} /></Routes></MemoryRouter>);
  const banner = screen.getByRole('status', { name: 'Owner detection notice' });
  expect(banner).toHaveTextContent('Ginu is ignoring this voice because Owner detection is on.');
  fireEvent.click(within(banner).getByRole('button', { name: 'Turn off' }));
  expect(send).toHaveBeenLastCalledWith('owner_set', { enabled: false }, expect.any(Function));
  act(() => send.mock.calls[0][2](true, ''));
  fireEvent.click(within(banner).getByRole('button', { name: 'Dismiss' }));
  expect(send).toHaveBeenLastCalledWith('owner_notice_dismiss', {}, expect.any(Function));
  act(() => send.mock.calls[1][2](true, ''));
  fireEvent.click(within(banner).getByRole('button', { name: 'Re-record' }));
  expect(screen.getByTestId('where')).toHaveTextContent('/settings/voice?tab=Listening&record=1');
});

test('the notice banner is absent without a notice', () => {
  setOwner(recorded());
  render(<MemoryRouter><OwnerNotice /></MemoryRouter>);
  expect(screen.queryByRole('status', { name: 'Owner detection notice' })).toBeNull();
});

test('Re-record from the notice lands on Listening with the intro open', () => {
  setOwner(recorded());
  render(<MemoryRouter initialEntries={['/settings/voice?tab=Listening&record=1']}><VoiceGroup /></MemoryRouter>);
  expect(screen.getByRole('tab', { name: 'Listening' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('group', { name: 'Before you record' })).toBeVisible();
});

test('an older backend with no owner field says unavailable and does not crash', () => {
  setOwner(undefined); mount();
  expect(screen.getByText('Owner detection is unavailable on this server.')).toBeVisible();
  expect(screen.queryByRole('switch')).toBeNull();
});

// --- one voiceprint per microphone
const BUILT = 'a1b2c3d4e5f6';
const AIR = '0f9e8d7c6b5a';
const row = (key_id: string, label: string, patch: Partial<OwnerPrintRow> = {}): OwnerPrintRow => ({
  key_id, label, in_use: false, connected: false, status: 'recorded', recorded_at: 1791000000, samples: 5, ...patch,
});
const perMic = (patch: Partial<OwnerState> = {}) => recorded({
  prints: [row(BUILT, 'MacBook Pro Microphone', { in_use: true, connected: true }), row(AIR, 'AirPods Pro')],
  mic: { key_id: BUILT, label: 'MacBook Pro Microphone', has_print: true }, ...patch,
});

test('one row per voiceprint: the mic, in use or not connected, samples and date, in words not colour', () => {
  setOwner(perMic()); mount();
  const list = screen.getByRole('list', { name: 'Voiceprints' });
  const built = within(list).getByRole('listitem', { name: 'MacBook Pro Microphone' });
  expect(built).toHaveTextContent('in use');
  expect(built).toHaveTextContent('5 samples');
  expect(built).toHaveTextContent(/recorded .*2026/);
  expect(built.querySelector('svg.text-ok')).not.toBeNull();
  const air = within(list).getByRole('listitem', { name: 'AirPods Pro' });
  expect(air).toHaveTextContent('not connected');
  expect(within(air).queryByRole('button', { name: /re-record/i })).toBeNull();
  expect(within(air).getByRole('link', { name: 'Switch to this mic to re-record' })).toHaveAttribute('href', '/settings/voice?tab=Devices');
  expect(within(built).queryByRole('link', { name: 'Switch to this mic to re-record' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Re-record the voiceprint for this mic' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: 'Delete my voiceprint' })).toBeNull();
});

test('a mic with no voiceprint offers Record a voiceprint for this mic', () => {
  setOwner(perMic({ mic: { key_id: 'ffffffffffff', label: 'USB Desk Mic', has_print: false } })); mount();
  fireEvent.click(screen.getByRole('button', { name: 'Record a voiceprint for this mic' }));
  fireEvent.click(within(screen.getByRole('group', { name: 'Before you record' })).getByRole('button', { name: 'Start' }));
  expect(send).toHaveBeenLastCalledWith('owner_enrol_start', {}, expect.any(Function));
});

test('per-print delete names the mic, says the others stay in use, and sends its key_id', () => {
  setOwner(perMic()); mount();
  const air = screen.getByRole('listitem', { name: 'AirPods Pro' });
  fireEvent.click(within(air).getByRole('button', { name: 'Delete' }));
  expect(send).not.toHaveBeenCalled();
  const dialog = screen.getByRole('dialog', { name: 'Delete the voiceprint for AirPods Pro?' });
  expect(within(dialog).getByText(/can’t be undone. Ginu will use your other voiceprints/)).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
  expect(send).toHaveBeenCalledWith('owner_delete_print', { key_id: AIR }, expect.any(Function));
});

test('deleting the last voiceprint says every voice will be accepted', () => {
  setOwner(perMic({ prints: [row(BUILT, 'MacBook Pro Microphone', { in_use: true, connected: true })] })); mount();
  fireEvent.click(within(screen.getByRole('listitem', { name: 'MacBook Pro Microphone' })).getByRole('button', { name: 'Delete' }));
  expect(within(screen.getByRole('dialog')).getByText(/every voice is accepted/)).toBeVisible();
});

test('the first voiceprint (unknown mic) explains itself and asks once which mic it was', () => {
  setOwner(perMic({ prints: [row('unknown', 'unknown mic')], mic: { key_id: BUILT, label: 'MacBook Pro Microphone', has_print: false } })); mount();
  const item = screen.getByRole('listitem', { name: 'Your first voiceprint (unknown mic)' });
  expect(item).toHaveTextContent('used on mics without their own');
  expect(within(item).getByText(/doesn’t know which microphone it was recorded on/)).toBeVisible();
  fireEvent.click(within(item).getByRole('button', { name: 'Was this recorded on MacBook Pro Microphone?' }));
  expect(send).toHaveBeenCalledWith('owner_attribute_unknown', {}, expect.any(Function));
});

test('no attribute question when the mic in use already has its own voiceprint', () => {
  setOwner(perMic({ prints: [row(BUILT, 'MacBook Pro Microphone', { in_use: true, connected: true }), row('unknown', 'unknown mic')] })); mount();
  expect(screen.queryByRole('button', { name: /Was this recorded on/ })).toBeNull();
});

test('a computer that can’t tell mics apart says so and keeps one voiceprint', () => {
  setOwner(perMic({ prints: [row('unknown', 'unknown mic')], mic: { key_id: null, label: 'USB Mic', has_print: false } })); mount();
  expect(screen.getByText('This computer can’t tell microphones apart yet, so Ginu keeps one voiceprint.')).toBeVisible();
  expect(screen.queryByRole('button', { name: /Was this recorded on/ })).toBeNull();
  expect(screen.getByRole('button', { name: 'Re-record my voiceprint' })).toBeEnabled();
});

test('audio on the phone: rows still listed, none in use, recording refused with the reason', () => {
  setOwner(perMic({ mic: null, can_record: false, record_blocker: 'Record at the computer’s microphone, not the phone.',
    prints: [row(BUILT, 'MacBook Pro Microphone', { connected: true }), row(AIR, 'AirPods Pro')] })); mount();
  expect(screen.getByRole('listitem', { name: 'MacBook Pro Microphone' })).toHaveTextContent('connected');
  expect(screen.getByRole('listitem', { name: 'MacBook Pro Microphone' })).not.toHaveTextContent('in use');
  expect(screen.getByRole('button', { name: 'Re-record my voiceprint' })).toBeDisabled();
  expect(screen.getByText('Record at the computer’s microphone, not the phone.')).toBeVisible();
});

test('the recording names the mic it is for', () => {
  setOwner(perMic({ enrolment: { ...running([true, null, null, null, null]), mic_label: 'AirPods Pro' } })); mount();
  expect(screen.getByText(/Recording a voiceprint for/)).toHaveTextContent('Recording a voiceprint for AirPods Pro.');
});

const banner = (patch: Partial<OwnerState> = {}) => perMic({
  mic: { key_id: 'ffffffffffff', label: 'AirPods Pro', has_print: false },
  notice: { kind: 'no_print_for_mic', since: 1, key_id: 'ffffffffffff', mic_label: 'AirPods Pro' }, ...patch,
});
const mountNotice = () => render(<MemoryRouter initialEntries={['/']}><Routes><Route path="*" element={<><OwnerNotice /><Where /></>} /></Routes></MemoryRouter>);

test('a mic with no voiceprint: the banner asks to record one, never the re-record text', () => {
  setOwner(banner()); mountNotice();
  const box = screen.getByRole('status', { name: 'Owner detection notice' });
  expect(box).toHaveTextContent('No voiceprint for this mic yet. Record one now?');
  expect(box).not.toHaveTextContent('record your voiceprint again');
  expect(within(box).queryByRole('button', { name: 'Turn off' })).toBeNull();
});

test('Record is one tap: exactly one act, then the recording opens', () => {
  setOwner(banner()); mountNotice();
  fireEvent.click(screen.getByRole('button', { name: 'Record' }));
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith('owner_enrol_start', {}, expect.any(Function));
  act(() => send.mock.calls[0][2](true, 'Recording started.'));
  expect(screen.getByTestId('where')).toHaveTextContent('/settings/voice?tab=Listening');
});

test('Not now dismisses (that mic, for the session — the server decides)', () => {
  setOwner(banner()); mountNotice();
  fireEvent.click(screen.getByRole('button', { name: 'Not now' }));
  expect(send).toHaveBeenCalledWith('owner_notice_dismiss', {}, expect.any(Function));
});

test('Record is disabled with the reason when recording is not possible', () => {
  setOwner(banner({ can_record: false, record_blocker: 'Incognito is on, so a voiceprint can’t be saved.' })); mountNotice();
  expect(screen.getByRole('button', { name: 'Record' })).toBeDisabled();
  expect(screen.getByText('Incognito is on, so a voiceprint can’t be saved.')).toBeVisible();
});

test('a near miss on a mic with its own print keeps the old notice', () => {
  setOwner(perMic({ notice: { kind: 'near_miss', since: 1, count: 3 } })); mountNotice();
  expect(screen.getByRole('status', { name: 'Owner detection notice' })).toHaveTextContent('record your voiceprint again');
  expect(screen.queryByRole('button', { name: 'Record' })).toBeNull();
});

test('the phone notice says voices on the phone are not checked and offers Record', () => {
  setOwner(banner({ mic: null, phone: { in_use: true, has_print: false }, notice: { kind: 'no_phone_print', since: 1 } })); mountNotice();
  expect(screen.getByText(/Voices on the phone aren’t being checked yet/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Record' }));
  expect(send).toHaveBeenCalledWith('owner_enrol_start', {}, expect.any(Function));
});

test('with the phone as the input, the record button is for the phone', () => {
  setOwner(perMic({ mic: null, phone: { in_use: true, has_print: false } })); mount();
  expect(screen.getByRole('button', { name: 'Record a phone voiceprint' })).toBeEnabled();
});

const line = (patch = {}) => ({ value: 0.7, default: 0.7, custom: false, min: 0.4, max: 0.9, ...patch });
const scores = [
  { ts: 1791000000, score: 0.82, line: 0.7, accepted: true, audio: 'local' as const },
  { ts: 1791000060, score: 0.62, line: 0.7, accepted: false, audio: 'remote' as const },
];

test('the strictness slider shows the line and the recent scores, newest first', () => {
  setOwner(recorded({ line: line(), scores })); mount();
  expect(screen.getByRole('slider', { name: 'How sure before answering' })).toHaveValue('0.7');
  const rows = within(screen.getByRole('list', { name: 'Recent match scores' })).getAllByRole('listitem');
  expect(rows[0]).toHaveTextContent('0.62refusedline 0.70 · phone');
  expect(rows[1]).toHaveTextContent('0.82accepted');
  // the same scores are marked on the slider's own scale (0.4–0.9): 0.62 → 44%, 0.82 → 84%
  const marks = screen.getByRole('img', { name: /Recent match scores: 0.82 answered, 0.62 refused/ }).querySelectorAll('.owner-mark');
  expect([...marks].map((m) => (m as HTMLElement).style.left)).toEqual(['84%', '44%']);
  expect(marks[1].className).toContain('owner-mark-refused');
  expect(screen.getByText(/does not change as you talk/)).toBeVisible();
});

test('Apply line sends the draft; Reset to default sends null and is only on when a line is set', () => {
  setOwner(recorded({ line: line(), scores })); mount();
  expect(screen.getByRole('button', { name: 'Reset to default' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Apply line' })).toBeDisabled();
  fireEvent.change(screen.getByRole('slider', { name: 'How sure before answering' }), { target: { value: '0.55' } });
  fireEvent.click(screen.getByRole('button', { name: 'Apply line' }));
  expect(send).toHaveBeenLastCalledWith('owner_set_line', { value: 0.55 }, expect.any(Function));
  act(() => send.mock.calls[0][2](true, 'Acceptance line set to 0.55.'));
  act(() => setOwner(recorded({ line: line({ value: 0.55, custom: true }), scores })));
  expect(screen.getByText(/Set by you; the automatic line is 0.70/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Reset to default' }));
  expect(send).toHaveBeenLastCalledWith('owner_set_line', { value: null }, expect.any(Function));
});

test('an older backend with no line shows no slider', () => {
  setOwner(recorded()); mount();
  expect(screen.queryByRole('slider', { name: 'How sure before answering' })).toBeNull();
});
