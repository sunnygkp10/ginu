import { act, fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import type { Platform } from '../../keys/chord';
import { dispatcher } from '../../keys/dispatch';
import { useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { ShortcutsGroup } from './Shortcuts';

const desktopShell = vi.hoisted(() => ({ on: true }));
vi.mock('../../app/desktop', async (orig) => ({ ...(await orig<typeof import('../../app/desktop')>()), inDesktopShell: () => desktopShell.on }));
const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...args: unknown[]) => send(...args), query: vi.fn() } }));
const base = useSettings.getState().data;
const ACTS = ['set_keybinding', 'reset_keybinding', 'reset_all_keybindings'];
const mount = () => render(<MemoryRouter initialEntries={['/settings/shortcuts']}><ShortcutsGroup /></MemoryRouter>);
const setPlatform = (p: Platform) => { (dispatcher as { platform: Platform }).platform = p; };
const original = dispatcher.platform;
const store = (overrides: Record<string, Record<string, string | null>>, dropped: string[] = []) =>
  act(() => useSettings.getState().apply({ ...base, keybindings: { version: 1, overrides, dropped } }, -1));
const press = (init: KeyboardEventInit) => act(() => { window.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })); });
const row = (label: string) => screen.getByText(label, { selector: 'span' }).closest('li') as HTMLElement;
const edit = (label: string) => fireEvent.click(screen.getByRole('button', { name: `Edit ${label}` }));
const ackOk = () => send.mockImplementation((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => { cb?.(true, ''); return 'rid'; });

beforeEach(() => {
  desktopShell.on = true;
  send.mockReset(); ackOk();
  setPlatform('linux');
  useWiredStore.setState({ ready: true, slices: new Set(['settings']), acts: new Set(ACTS) });
  useSettings.getState().apply(base, -1);
});
afterEach(() => { setPlatform(original); useSettings.getState().apply(base, -1); });

test('lists the registry by group even when the backend sends no keybindings at all', () => {
  Reflect.deleteProperty(base, 'keybindings');
  mount();
  for (const g of ['Everywhere', 'App', 'Conversation', 'Terminal']) expect(screen.getByRole('region', { name: g })).toBeVisible();
  expect(screen.queryByRole('region', { name: 'Machine feed' })).toBeNull(); // nothing lives there yet
  expect(within(row('Mute / unmute microphone')).getByLabelText('Mute / unmute microphone shortcut')).toHaveTextContent('Ctrl+Shift+M');
  expect(within(row('New line without submitting')).getByLabelText(/shortcut/)).toHaveTextContent('Shift+Enter');
});

test('does not render the terminal UI keys the server still reports, nor rows without a handler or for another platform', () => {
  useSettings.getState().apply({ ...base, keyboard: [{ keys: 'ctrl-P', action: 'permission mode', advertised: true }] }, -1);
  const { unmount } = mount();
  expect(screen.queryByText('permission mode')).toBeNull();
  expect(screen.queryByText('ctrl-P')).toBeNull();
  expect(screen.getByText('Search everything')).toBeVisible(); // its handler landed, so Settings lists it
  expect(screen.getByText('Paste', { selector: 'span' })).toBeVisible();
  unmount();
  setPlatform('mac');
  mount();
  expect(screen.queryByText('Paste')).toBeNull(); // Windows and Linux only
});

test('fixed rows and the OS-wide hotkey offer no edit control', () => {
  mount();
  for (const label of ['Close the open panel', 'Quit Ginu', 'Mute / unmute microphone']) {
    expect(within(row(label)).queryByRole('button', { name: /Edit/ })).toBeNull();
  }
  expect(within(row('Quit Ginu')).getByText(/Fixed/)).toBeVisible();
  expect(within(row('Mute / unmute microphone')).getByText(/Cannot be changed yet/)).toBeVisible();
});

test('Edit, press a chord, Save: one act with this platform, and the editor closes on the ack', async () => {
  mount();
  edit('Search everything');
  expect(screen.getByRole('status')).toHaveTextContent('Press the new shortcut');
  press({ code: 'F5', key: 'F5' });
  expect(screen.getByText('F5', { selector: 'kbd' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await act(async () => {});
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith('set_keybinding', { id: 'search.global', platform: 'linux', chord: 'F5' }, expect.any(Function));
  expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
});

test('Save spins while the act is pending, and a server refusal stays on screen', async () => {
  let ack: (ok: boolean, why: string) => void = () => {};
  send.mockImplementation((_n: string, _p: unknown, cb: typeof ack) => { ack = cb; return 'rid'; });
  mount();
  edit('Search everything'); press({ code: 'F5', key: 'F5' });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(screen.getByRole('button', { name: 'Save' })).toHaveAttribute('aria-busy', 'true');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  await act(async () => ack(false, 'that shortcut is fixed'));
  expect(screen.getByRole('alert')).toHaveTextContent('that shortcut is fixed');
  expect(screen.getByRole('button', { name: 'Save' })).not.toHaveAttribute('aria-busy');
});

test('Escape cancels capture and sends nothing; the old action does not fire during capture and does again after', () => {
  const rename = vi.fn();
  const off = dispatcher.subscribe('search.global', rename);
  dispatcher.setBindings({ ...dispatcher.getBindings(), 'search.global': 'Mod+KeyK' });
  mount();
  edit('Search everything');
  press({ code: 'KeyK', key: 'k', ctrlKey: true });           // the row's own current chord, while capturing
  expect(rename).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Record again' }));
  press({ code: 'Escape', key: 'Escape' });
  expect(screen.queryByRole('status')).toBeNull();
  expect(send).not.toHaveBeenCalled();
  press({ code: 'KeyK', key: 'k', ctrlKey: true });
  expect(rename).toHaveBeenCalledOnce();      // dispatch resumed
  off();
});

test('while a chord is being recorded the dispatcher itself is paused, whatever reaches it', () => {
  const rename = vi.fn();
  const off = dispatcher.subscribe('search.global', rename);
  dispatcher.setBindings({ ...dispatcher.getBindings(), 'search.global': 'Mod+KeyK' });
  mount();
  edit('Search everything');
  expect(dispatcher.handle(new KeyboardEvent('keydown', { code: 'KeyK', key: 'k', ctrlKey: true, cancelable: true }))).toBe(false);
  expect(rename).not.toHaveBeenCalled();
  press({ code: 'Escape', key: 'Escape' });
  expect(dispatcher.handle(new KeyboardEvent('keydown', { code: 'KeyK', key: 'k', ctrlKey: true, cancelable: true }))).toBe(true);
  off();
});

test('a chord already used in the same place is refused inline, names the other action, and Save stays disabled', () => {
  mount();
  edit('Search everything');
  press({ code: 'Comma', key: ',', ctrlKey: true });
  expect(screen.getByRole('alert')).toHaveTextContent('Already used by “Open Settings” in the app.');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(send).not.toHaveBeenCalled();
});

test('a conflict with a changeable action offers to take the key, and does it in two acts', async () => {
  mount();
  edit('Paste (alternate)');
  press({ code: 'KeyV', key: 'V', ctrlKey: true });   // Paste owns Ctrl+V in the same scope
  expect(screen.getByRole('alert')).toHaveTextContent('Already used by “Paste”');
  fireEvent.click(screen.getByRole('button', { name: 'Take it from “Paste”' }));
  await act(async () => {});
  expect(send.mock.calls.map((c) => [c[0], c[1]])).toEqual([
    ['set_keybinding', { id: 'terminal.paste', platform: 'linux', chord: null }],
    ['set_keybinding', { id: 'terminal.paste-shifted', platform: 'linux', chord: 'Mod+KeyV' }],
  ]);
});

test('an OS-reserved chord, a bare key and a protected terminal key are each refused with their own reason', () => {
  mount();
  edit('Search everything'); press({ code: 'Tab', key: 'Tab', altKey: true });
  expect(screen.getByRole('alert')).toHaveTextContent('Your system keeps this key for the window switcher.');
  fireEvent.click(screen.getByRole('button', { name: 'Record again' })); press({ code: 'KeyJ', key: 'j' });
  expect(screen.getByRole('alert')).toHaveTextContent('a bare key would fire while you type');
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  edit('New line without submitting'); press({ code: 'KeyD', key: 'd', ctrlKey: true });
  expect(screen.getByRole('alert')).toHaveTextContent('has to reach the shell');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(send).not.toHaveBeenCalled();
});

test('a guarded row refuses a chord outside its list', () => {
  mount();
  edit('Send message'); press({ code: 'KeyJ', key: 'j', ctrlKey: true });
  expect(screen.getByRole('alert')).toHaveTextContent('can only be: Enter, Shift+Enter, Ctrl+Enter, Alt+Enter');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
});

test('Backspace removes a shortcut: the act carries a null chord', async () => {
  mount();
  edit('Search everything'); press({ code: 'Backspace', key: 'Backspace' });
  expect(screen.getByRole('status')).toHaveTextContent('Remove this shortcut');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await act(async () => {});
  expect(send).toHaveBeenCalledWith('set_keybinding', { id: 'search.global', platform: 'linux', chord: null }, expect.any(Function));
});

test('a stored override shows as customised and can be reset; an unchanged row has no reset', async () => {
  store({ 'search.global': { linux: 'F6' } });
  mount();
  expect(within(row('Search everything')).getByLabelText(/shortcut/)).toHaveTextContent('F6');
  expect(within(row('Search everything')).getByText('Customised')).toBeVisible();
  expect(within(row('Send message')).queryByRole('button', { name: /Reset/ })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Reset Search everything' }));
  await act(async () => {});
  expect(send).toHaveBeenCalledWith('reset_keybinding', { id: 'search.global' }, expect.any(Function));
});

test('an override stored for another platform does not change this one', () => {
  store({ 'search.global': { mac: 'F6' } });
  mount();
  expect(within(row('Search everything')).getByLabelText(/shortcut/)).toHaveTextContent('Ctrl+K');
  expect(within(row('Search everything')).getByText('Default')).toBeVisible();
});

test('stored ids that no longer resolve are ignored and reported, never applied elsewhere', () => {
  store({ 'gone.action': { linux: 'F6' } }, ['old.thing']);
  mount();
  expect(screen.getByText(/2 saved shortcuts no longer exist and were ignored/)).toBeVisible();
  expect(screen.queryByText('F6')).toBeNull();
});

test('Reset all asks first, then sends one act', async () => {
  store({ 'search.global': { linux: 'F6' } });
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Reset all' }));
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Keep' }));
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Reset all' }));
  fireEvent.click(screen.getAllByRole('button', { name: 'Reset all' })[0]);
  await act(async () => {});
  expect(send).toHaveBeenCalledWith('reset_all_keybindings', {}, expect.any(Function));
});

test('search narrows by label or by chord', () => {
  mount();
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'paste' } });
  expect(screen.getByText('Paste', { selector: 'span' })).toBeVisible();
  expect(screen.queryByText('Search everything')).toBeNull();
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'ctrl+k' } });
  expect(screen.getByText('Search everything')).toBeVisible();
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zzzz' } });
  expect(screen.getByRole('status')).toHaveTextContent('No shortcuts match');
});

test('without the acts the list still renders, but nothing can be edited or reset', () => {
  useWiredStore.setState({ acts: new Set() });
  store({ 'search.global': { linux: 'F6' } });
  mount();
  expect(screen.getByText(/changing shortcuts — not wired/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Edit Search everything' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Reset Search everything' })).toBeDisabled();
  expect(within(row('Search everything')).getByLabelText(/shortcut/)).toHaveTextContent('F6');
});

test('only one row is in edit at a time', () => {
  mount();
  edit('Search everything');
  expect(screen.getByRole('button', { name: 'Edit Send message' })).toBeDisabled();
});

test('opens help that describes the editor without sending a backend action', () => {
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'about Shortcuts' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('where to change them');
  expect(send).not.toHaveBeenCalled();
});

test('Rename tab is not listed: it works only in the VS Code panel', () => {
  mount();
  expect(screen.queryByText('Rename tab')).toBeNull();
});

test('a browser tab hides the desktop-app-only shortcuts; the desktop app lists them', () => {
  desktopShell.on = false;
  const { unmount } = mount();
  for (const label of ['Open Settings', 'Restart session', 'Quit Ginu', 'Mute / unmute microphone']) expect(screen.queryByText(label)).toBeNull();
  expect(screen.queryByRole('region', { name: 'Everywhere' })).toBeNull();
  expect(screen.getByText('Close the open panel')).toBeVisible();
  unmount();
  desktopShell.on = true;
  mount();
  for (const label of ['Open Settings', 'Restart session', 'Quit Ginu', 'Mute / unmute microphone']) expect(screen.getByText(label)).toBeVisible();
});
