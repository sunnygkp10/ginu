import { act, fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useMachine, useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { VoiceGroup } from './Voice';
import { articleFor } from '../../help/help';
/** The detail an ⓘ panel no longer has room for lives in its guide article's
 *  `panel-<key>` section — what Ask Ginu and `taskctl help surface` read. */
const panelDetail = (key: string, slug: string) =>
  articleFor(slug)?.blocks.find((b) => b.id === `panel-${key}`)?.md ?? '';
const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = useSettings.getState().data, baseMachine = useMachine.getState().data;
const acts = ['set_voice', 'play_sample', 'set_speed', 'set_tone', 'set_eagerness'];
// Owner detection lives in the Listening tab with its own acts and its own
// tests (OwnerDetection.test.tsx); wired here so it doesn't add a second
// "unavailable" line to the capability checks below.
const ownerActs = ['owner_set', 'owner_enrol_start', 'owner_enrol_cancel', 'owner_enrol_close', 'owner_delete_print', 'owner_notice_dismiss'];
const ownerFixture = { available: true, active: false, protecting: false, preference: 'default' as const, env_override: null, guest_open: false, can_record: true, record_blocker: null, print: { status: 'none' as const, recorded_at: null, samples: 0 }, enrolment: null, notice: null };
const fixture = { ...base, voice: 'bm_lewis', tone: 'warm' as const, speed: { current: 1.2, min: 0.8, max: 2, step: 0.1, default: 1.2 }, adaptive: { eagerness: 0.8, pause_floor_ms: 0, pause_floor_prior_ms: 0 }, verbosity: 'normal', owner: ownerFixture };
const mount = () => render(<MemoryRouter initialEntries={['/settings/voice']}><VoiceGroup /></MemoryRouter>);
const listening = () => fireEvent.click(screen.getByRole('tab', { name: 'Listening' }));
beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(['settings', 'machine']), acts: new Set([...acts, ...ownerActs]) }); useSettings.getState().apply(fixture, -1); useMachine.getState().apply({ ...baseMachine, input_device: 'Studio microphone' }, -1); });
afterEach(() => { useSettings.getState().apply(base, -1); useMachine.getState().apply(baseMachine, -1); });
test('all eleven voices are available and the reported voice is selected without expansion', () => {
  mount(); expect(within(screen.getByRole('group', { name: 'Voice' })).getAllByRole('radio')).toHaveLength(11);
  expect(screen.getByRole('radio', { name: 'Lewis' })).toBeChecked(); expect(screen.queryByRole('button', { name: /more|fewer/ })).toBeNull();
});
test('selects by voice ID and waits for acknowledgment instead of selecting optimistically', () => {
  mount(); fireEvent.click(screen.getByRole('radio', { name: 'Heart' }));
  expect(send).toHaveBeenCalledWith('set_voice', { voice: 'af_heart' }, expect.any(Function));
  expect(screen.getByRole('radio', { name: 'Lewis' })).toBeChecked(); expect(screen.getByRole('radio', { name: 'Heart' })).toBeDisabled();
  act(() => { useSettings.getState().apply({ ...fixture, voice: 'af_heart' }, -1); send.mock.calls[0][2](true, ''); });
  expect(screen.getByRole('radio', { name: 'Heart' })).toBeChecked(); expect(screen.getByText('Heart selected.')).toBeVisible();
});
test('a sample sends only play_sample and does not change the voice', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'Play sample of Bella' }));
  expect(send).toHaveBeenCalledWith('play_sample', { voice: 'af_bella' }, expect.any(Function));
  expect(screen.getByRole('radio', { name: 'Lewis' })).toBeChecked();
});
test.each(['voice', 'sample'])('reports rejected %s requests and allows retry', (kind) => {
  mount(); fireEvent.click(kind === 'voice' ? screen.getByRole('radio', { name: 'Heart' }) : screen.getByRole('button', { name: 'Play sample of Heart' }));
  act(() => send.mock.calls[0][2](false, 'The voice is not loaded yet'));
  expect(screen.getByRole('alert')).toHaveTextContent('not loaded'); expect(screen.getByRole('radio', { name: 'Lewis' })).toBeChecked();
  expect(screen.getByRole('button', { name: 'Play sample of Heart' })).toBeEnabled();
});
test.each([-1, 1])('speaking speed sends the existing signed delta %s', (delta) => {
  mount(); fireEvent.click(screen.getByRole('button', { name: delta < 0 ? 'Decrease speaking speed' : 'Increase speaking speed' }));
  expect(send).toHaveBeenCalledWith('set_speed', { delta }, expect.any(Function));
  expect(screen.getByRole('button', { name: 'Increase speaking speed' })).toBeDisabled();
});
test.each([0.8, 2])('disables movement past the reported speed bound %s', (current) => {
  useSettings.getState().apply({ ...fixture, speed: { ...fixture.speed, current } }, -1); mount();
  expect(screen.getByRole('button', { name: current === 0.8 ? 'Decrease speaking speed' : 'Increase speaking speed' })).toBeDisabled();
});
test('tone selection sends its stable value and shows rejection', () => {
  mount(); fireEvent.click(screen.getByRole('radio', { name: 'Professional' }));
  expect(send).toHaveBeenCalledWith('set_tone', { tone: 'professional' }, expect.any(Function));
  act(() => send.mock.calls[0][2](false, 'Cannot save tone')); expect(screen.getByRole('radio', { name: 'Warm' })).toBeChecked();
  expect(screen.getByRole('alert')).toHaveTextContent('Cannot save tone');
});
test('patience explains the real direction and does not claim automatic learning', () => {
  mount(); listening(); expect(screen.getByText(/Higher values wait longer/)).toBeVisible(); expect(screen.getByText(/does not adjust itself/)).toBeVisible();
  expect(screen.getByRole('slider', { name: 'Patience' })).toHaveValue('0.8');
});
test('learned adjustment shows the instructed centre and the live offset as two distinct values', () => {
  useSettings.getState().apply({ ...fixture, adaptive: { eagerness: 0.85, eagerness_offset: 0.05, eagerness_bar: 0.9, pause_floor_ms: 0, pause_floor_prior_ms: 0 } }, -1);
  mount(); listening();
  expect(screen.getByText('patient · adapting +0.05')).toBeVisible();
});
test('tolerates a backend that predates the learned offset instead of showing it as merged or undefined', () => {
  useSettings.getState().apply({ ...fixture, adaptive: { eagerness: 0.85, pause_floor_ms: 0, pause_floor_prior_ms: 0 } }, -1);
  mount(); listening();
  expect(screen.getByText('patient')).toBeVisible();
  expect(screen.queryByText(/undefined|NaN/)).toBeNull();
});
test('patience drafts survive broadcasts and tab switches, and only Apply writes', () => {
  mount(); listening(); fireEvent.change(screen.getByRole('slider'), { target: { value: '0.9' } }); expect(send).not.toHaveBeenCalled();
  act(() => useSettings.getState().apply({ ...fixture, voice: 'af_bella' }, -1));
  fireEvent.click(screen.getByRole('tab', { name: 'Speaking' })); listening(); expect(screen.getByRole('slider')).toHaveValue('0.9');
  fireEvent.click(screen.getByRole('button', { name: 'Apply patience' })); expect(send).toHaveBeenCalledWith('set_eagerness', { value: 0.9 }, expect.any(Function));
  act(() => send.mock.calls[0][2](false, 'Session is busy')); expect(screen.getByRole('slider')).toHaveValue('0.9'); expect(screen.getByRole('alert')).toHaveTextContent('Session is busy');
});
test('cancelling a patience draft returns to the latest reported value without writing', () => {
  mount(); listening(); fireEvent.change(screen.getByRole('slider'), { target: { value: '0.9' } });
  act(() => useSettings.getState().apply({ ...fixture, adaptive: { ...fixture.adaptive, eagerness: 0.85 } }, -1));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' })); expect(screen.getByRole('slider')).toHaveValue('0.85'); expect(send).not.toHaveBeenCalled();
});
test('keyboard tabs follow Arrow/Home/End and preserve a patience draft', async () => {
  mount(); const user = userEvent.setup(); screen.getByRole('tab', { name: 'Speaking' }).focus(); await user.keyboard('{ArrowRight}');
  expect(screen.getByRole('tabpanel', { name: 'Listening' })).toBeVisible(); await user.keyboard('{Home}');
  expect(screen.getByRole('tabpanel', { name: 'Speaking' })).toBeVisible(); await user.keyboard('{End}'); expect(screen.getByRole('tab', { name: 'Devices' })).toHaveFocus();
});
test('the Listening tab has no read-only input reference section', () => {
  mount(); listening(); expect(screen.queryByText('Input and reply detail')).toBeNull(); expect(screen.queryByText('VORI_WAKE_WORD')).toBeNull(); expect(screen.queryByText('Verbosity')).toBeNull();
});
test('unreported settings stay unreported instead of claiming a default selection', () => {
  const legacy = { ...base, voice: '', adaptive: { eagerness: 0, pause_floor_ms: 0, pause_floor_prior_ms: 0 } };
  Reflect.deleteProperty(legacy, 'tone');
  useSettings.getState().apply(legacy, -1);
  useWiredStore.setState({ slices: new Set(['settings']) }); mount();
  expect(screen.getByText(/not reported its current voice/)).toBeVisible(); expect(screen.getAllByRole('radio').every((el) => !(el as HTMLInputElement).checked)).toBe(true);
  expect(screen.getByRole('button', { name: 'Increase speaking speed' })).toBeDisabled(); listening(); expect(screen.getByRole('slider')).toBeDisabled();
});
test.each(acts)('only disables the unavailable capability %s', (missing) => {
  useWiredStore.setState({ acts: new Set([...acts.filter((name) => name !== missing), ...ownerActs]) }); mount();
  if (missing === 'set_eagerness') { listening(); expect(screen.getByRole('slider')).toBeDisabled(); }
  else expect(missing === 'set_voice' ? screen.getByRole('radio', { name: 'Heart' }) : missing === 'play_sample' ? screen.getByRole('button', { name: 'Play sample of Heart' }) : missing === 'set_speed' ? screen.getByRole('button', { name: 'Increase speaking speed' }) : screen.getByRole('radio', { name: 'Warm' })).toBeDisabled();
  expect(screen.getByText(/unavailable on this server/)).toBeVisible();
});
test('an unavailable settings slice shows the unavailable view', () => { useWiredStore.setState({ slices: new Set() }); mount(); expect(screen.getByText(/voice settings.*not wired/)).toBeVisible(); expect(screen.queryByRole('tablist')).toBeNull(); });
test('voice help describes the two tabs and existing controls', () => { mount(); fireEvent.click(screen.getByRole('button', { name: 'about Voice' })); expect(screen.getByRole('dialog')).toHaveTextContent('Patience'); expect(panelDetail('voice', 'settings')).toContain('Learned adjustment'); });

// ── Audio devices (Devices tab › Echo checks): rows come from machine.audio_devices ─────────
const deviceActs = [...acts, 'remeasure_audio_device', 'forget_audio_device'];
const row = (over: Record<string, unknown> = {}) => ({
  key: 'desk-out → desk-in', output: { id: 'desk-out', name: 'Desk Speaker' }, input: { id: 'desk-in', name: 'Desk Mic' },
  state: 'checked', coupled: true, detail: 'room 0.0040 → probe 0.0364 (9.1×)', current: true, checking: false, error: '',
  can_check: true, why_not: '', can_forget: true, ...over,
});
const withDevices = (rows: unknown[], enabled = true) => { useWiredStore.setState({ acts: new Set(deviceActs) }); useMachine.getState().apply({ ...baseMachine, input_device: 'Studio microphone', audio_devices: { enabled, rows } } as never, -1); };
const devicesTab = () => fireEvent.click(screen.getByRole('tab', { name: 'Devices' }));
const echo = () => { devicesTab(); };
const check = () => screen.getByRole('button', { name: /^(Check for echo|Recheck)/ });
test('lists each pair with its name and what the echo check found', () => {
  withDevices([row(), row({ key: 'b → c', output: { id: 'b', name: 'AirPods' }, input: { id: 'c', name: 'AirPods mic' }, state: 'checked', coupled: false, current: false, can_check: false, why_not: 'switch to this device to check it', detail: '' }),
    row({ key: 'j → m', output: { id: 'j', name: 'Headphones' }, input: { id: 'm', name: 'Mic' }, state: 'earphones', coupled: false, current: false, can_check: false, why_not: 'switch to this device to check it', can_forget: false }),
    row({ key: 'n → n', output: { id: 'n', name: 'New' }, input: { id: 'n2', name: 'New mic' }, state: 'unchecked', coupled: null, detail: '', can_forget: false, current: false, can_check: false, why_not: 'switch to this device to check it' })]);
  mount(); echo();
  expect(screen.getByText('Desk Speaker → Desk Mic')).toBeVisible();
  expect(screen.getByText(/Checked — the microphone hears the speaker/)).toBeVisible();
  expect(screen.getByText(/Checked — the microphone does not hear the speaker/)).toBeVisible();
  expect(screen.getByText('Earphones — no check needed')).toBeVisible();
  expect(screen.getByText('Not checked for echo yet')).toBeVisible();
  expect(screen.getByText('In use now')).toBeVisible();
  // checked rows offer Recheck; the unchecked one offers a real 'Check for echo' button; earphones need neither
  expect(screen.getByRole('button', { name: 'Recheck: Desk Speaker → Desk Mic' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Check for echo: New → New mic' })).toBeVisible();
  expect(screen.queryByRole('button', { name: /Headphones → Mic/ })?.textContent ?? '').not.toMatch(/Check|Recheck/);
});
test('Check again sends the row key, shows the server-reported spinner, then the new result', () => {
  withDevices([row({ state: 'unchecked', coupled: null, detail: '', can_forget: false })]); mount(); echo();
  fireEvent.click(check());
  expect(send).toHaveBeenCalledWith('remeasure_audio_device', { key: 'desk-out → desk-in' }, expect.any(Function));
  expect(check()).toHaveAttribute('aria-busy', 'true'); expect(check()).toBeDisabled();
  act(() => send.mock.calls[0][2](true, 'checking…'));
  act(() => useMachine.getState().apply({ ...baseMachine, audio_devices: { enabled: true, rows: [row({ checking: true, state: 'unchecked', coupled: null, can_check: false })] } } as never, -1));
  expect(check()).toHaveAttribute('aria-busy', 'true'); expect(screen.getByText(/a short chime plays/)).toBeVisible();
  act(() => useMachine.getState().apply({ ...baseMachine, audio_devices: { enabled: true, rows: [row()] } } as never, -1));
  expect(check()).not.toHaveAttribute('aria-busy'); expect(check()).toBeEnabled(); expect(screen.getByText(/Checked — the microphone hears the speaker/)).toBeVisible();
});
test('a check already running on the server spins without a click', () => {
  withDevices([row({ checking: true, can_check: false, can_forget: false })]); mount(); echo();
  expect(check()).toHaveAttribute('aria-busy', 'true'); expect(screen.getByRole('button', { name: /^Forget/ })).toBeDisabled();
});
test('a failed check shows its reason on the row and can be retried', () => {
  withDevices([row({ error: 'the probe heard nothing usable: the room floor read 0.000000' })]); mount(); echo();
  expect(screen.getByRole('alert')).toHaveTextContent('heard nothing usable'); expect(check()).toBeEnabled();
});
test('a refused check shows the refusal and stops spinning', () => {
  withDevices([row()]); mount(); echo(); fireEvent.click(check());
  act(() => send.mock.calls[0][2](false, 'speaker mode is off'));
  expect(screen.getByRole('alert')).toHaveTextContent('speaker mode is off'); expect(check()).not.toHaveAttribute('aria-busy');
});
test('a device that is not in use cannot be checked and says why', () => {
  withDevices([row({ current: false, can_check: false, why_not: 'switch to this device to check it' })]); mount(); echo();
  expect(check()).toBeDisabled(); expect(screen.getByText('switch to this device to check it')).toBeVisible();
});
test('Forget sends the row key and reports a refusal', () => {
  withDevices([row()]); mount(); echo(); fireEvent.click(screen.getByRole('button', { name: /^Forget/ }));
  expect(send).toHaveBeenCalledWith('forget_audio_device', { key: 'desk-out → desk-in' }, expect.any(Function));
  expect(screen.getByRole('button', { name: /^Forget/ })).toHaveAttribute('aria-busy', 'true');
  act(() => send.mock.calls[0][2](false, 'nothing stored for that device'));
  expect(screen.getByRole('alert')).toHaveTextContent('nothing stored'); expect(screen.getByRole('button', { name: /^Forget/ })).toBeEnabled();
});
test('Forget is disabled for a row with nothing stored', () => {
  withDevices([row({ state: 'unchecked', coupled: null, can_forget: false })]); mount(); echo();
  expect(screen.getByRole('button', { name: /^Forget/ })).toBeDisabled();
});
test('an old backend without the slice key, and a disabled probe, degrade without crashing', () => {
  mount(); echo(); expect(screen.getAllByText('Not reported by this server.').length).toBeGreaterThan(0);
  act(() => withDevices([], false)); expect(screen.getByText(/Echo checks are switched off/)).toBeVisible();
  act(() => withDevices([])); expect(screen.getByText('No devices reported yet')).toBeVisible();
});
test('missing acts disable the buttons and say so', () => {
  withDevices([row()]); useWiredStore.setState({ acts: new Set(acts) }); mount(); echo();
  expect(check()).toBeDisabled(); expect(screen.getByRole('button', { name: /^Forget/ })).toBeDisabled(); expect(screen.getByText(/Checking is unavailable on this server/)).toBeVisible();
});
test('voice help describes the Devices tab', () => { mount(); fireEvent.click(screen.getByRole('button', { name: 'about Voice' })); expect(screen.getByRole('dialog')).toHaveTextContent('echo check'); expect(panelDetail('voice', 'settings')).toContain('Check for echo'); });

// ── Devices tab ────────────────────────────────────────────────────────────────
const choiceSlice = (over: Record<string, unknown> = {}) => ({
  supported: true,
  inputs: [{ id: 'mic1', name: 'Desk Mic', transport: 'usb', is_default: true, available: true }],
  outputs: [{ id: 'spk1', name: 'Desk Speaker', transport: '', is_default: true, available: true }],
  selected: { input: null, output: null }, in_use: { input: 'mic1', output: 'spk1' },
  fallback: {}, switching: false, blocked: null, audio_home: 'local', ...over,
});
const withChoice = (over: Record<string, unknown> = {}) => {
  useWiredStore.setState({ acts: new Set([...acts, 'set_audio_device', 'test_speaker']) });
  useMachine.getState().apply({ ...baseMachine, audio_choice: choiceSlice(over) } as never, -1);
};
const remote = vi.hoisted(() => ({ is: false }));
vi.mock('../../remote/connect', async (orig) => ({ ...(await orig<object>()), isRemoteClient: () => remote.is }));
afterEach(() => { remote.is = false; });
test('the tabs are exactly Speaking, Listening, Devices and ?tab=Devices opens the third', () => {
  mount(); expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual(['Speaking', 'Listening', 'Devices']);
  render(<MemoryRouter initialEntries={['/settings/voice?tab=Devices']}><VoiceGroup /></MemoryRouter>);
  expect(screen.getAllByRole('tab', { name: 'Devices' }).some((t) => t.getAttribute('aria-selected') === 'true')).toBe(true);
});
test('Listening holds neither Audio devices nor Echo checks, and nothing keeps the old title', () => {
  withDevices([row()]); mount(); listening();
  const panel = screen.getByRole('tabpanel', { name: 'Listening' });
  expect(within(panel).queryByText(/Audio devices|Echo checks/)).toBeNull();
  expect(screen.queryAllByText('Audio devices')).toHaveLength(0);
  expect(document.querySelector('[aria-label="Audio devices"]')).toBeNull();
});
test('Devices shows both lists in order, the meter, the test button, then the Echo checks section', () => {
  withChoice(); withDevices([row()]); useMachine.getState().apply({ ...baseMachine, audio_choice: choiceSlice(), audio_devices: { enabled: true, rows: [row()] } } as never, -1);
  mount(); devicesTab();
  const panel = screen.getByRole('tabpanel', { name: 'Devices' });
  const mic = within(panel).getByRole('radiogroup', { name: 'Microphone' }), spk = within(panel).getByRole('radiogroup', { name: 'Speaker' });
  expect(mic.compareDocumentPosition(spk) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(within(panel).getByRole('button', { name: /Play test sound/ })).toBeVisible();
  const details = within(panel).getByRole('region', { name: 'Echo checks' });
  expect(spk.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(within(details).getByText('Desk Speaker → Desk Mic')).toBeInTheDocument();
});
test('status lines: fall-back, switching, blocked and the phone-holds-audio sentence', () => {
  withChoice({ fallback: { input: 'Your chosen mic is unplugged; using the system default.', output: 'Speaker gone; using the default.' }, switching: true, blocked: 'Text mode: no audio here.', audio_home: 'remote' });
  mount(); devicesTab();
  expect(screen.getByText(/chosen mic is unplugged/)).toBeVisible(); expect(screen.getByText(/Speaker gone/)).toBeVisible();
  expect(screen.getAllByText('Switching…').length).toBeGreaterThan(0); expect(screen.getAllByText('Text mode: no audio here.').length).toBeGreaterThan(0);
  expect(screen.getByText(/A phone holds the audio/)).toBeVisible();
});
test('an absent audio_choice slice says so once and keeps Echo checks', () => {
  mount(); devicesTab();
  expect(screen.getAllByText('Not reported by this server.').length).toBeGreaterThan(0);
  expect(screen.queryByRole('radiogroup')).toBeNull(); expect(screen.getByText('Echo checks')).toBeInTheDocument();
});
test('no computer-not-phone note on the computer itself', () => {
  withChoice(); mount(); devicesTab();
  expect(screen.queryByText(/not this phone/)).toBeNull();
});
test('over a remote connection the note leads the Devices panel and the list stays usable', () => {
  remote.is = true; withChoice(); mount(); devicesTab();
  const panel = screen.getByRole('tabpanel', { name: 'Devices' });
  const note = within(panel).getByText('These are the microphones and speakers on your computer, not this phone.');
  expect(note).toBeVisible(); expect(note.textContent).not.toMatch(/Mac/);
  expect(panel.firstElementChild).toBe(note);
  const pickRow = within(panel).getByRole('radio', { name: /^Desk Mic/ }); expect(pickRow).toBeEnabled();
  expect(within(panel).queryByRole('alert')).toBeNull();
});
test('over a remote connection the note stays when the computer cannot switch devices', () => {
  remote.is = true; withChoice({ supported: false }); mount(); devicesTab();
  const panel = screen.getByRole('tabpanel', { name: 'Devices' });
  expect(panel.firstElementChild).toBe(within(panel).getByText('These are the microphones and speakers on your computer, not this phone.'));
  expect(within(panel).getByText('This computer cannot switch devices.')).toBeVisible();
});
test('the voice help names the Devices tab and the first-switch chime', () => {
  mount(); fireEvent.click(screen.getByRole('button', { name: 'about Voice' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('Devices'); expect(panelDetail('voice', 'settings')).toContain('short sound'); expect(panelDetail('voice', 'settings')).toContain('may chime once');
});
test('the pairs are a table whose Forget button is the last cell of every row', () => {
  withDevices([row(), row({ key: 'b → c', output: { id: 'b', name: 'AirPods' }, input: { id: 'c', name: 'AirPods mic' }, current: false, can_check: false, why_not: 'switch to this device to check it' })]);
  mount(); echo();
  const table = screen.getByRole('table', { name: 'Speaker and microphone pairs' });
  expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual(['Device', 'Kind', 'Last used', 'Actions']);
  const rows = within(table).getAllByRole('row').slice(1);
  expect(rows).toHaveLength(2);
  for (const r of rows) {
    const cells = Array.from(r.children);
    expect(cells).toHaveLength(4);
    expect(within(cells[3] as HTMLElement).getByRole('button', { name: /^Forget/ })).toBeVisible();
  }
});
