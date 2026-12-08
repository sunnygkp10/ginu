import { afterEach, expect, test } from 'vitest';
import { dispatcher } from './dispatch';
import { startKeybindingSync } from './sync';
import { useSettings } from '../store/slices';

const base = useSettings.getState().data;
const p = dispatcher.platform;
const set = (keybindings: unknown) => useSettings.getState().apply({ ...base, keybindings } as never, -1);
let stop = () => {};
afterEach(() => { stop(); set(undefined); dispatcher.applyOverrides(undefined); });

test('an older backend with no keybindings field leaves the defaults and does not throw', () => {
  stop = startKeybindingSync();
  expect(dispatcher.getBindings()['app.mute']).toBe('Mod+Shift+KeyM');
});

test('a settings change re-points the live table without a reload, and clearing it restores defaults', () => {
  stop = startKeybindingSync();
  set({ version: 1, overrides: { 'ide.rename-tab': { [p]: 'F6' } }, dropped: [] });
  expect(dispatcher.getBindings()['ide.rename-tab']).toBe('F6');
  set({ version: 1, overrides: { 'ide.rename-tab': { [p]: null } }, dropped: [] });
  expect(dispatcher.getBindings()['ide.rename-tab']).toBeNull();
  set({ version: 1, overrides: {}, dropped: [] });
  expect(dispatcher.getBindings()['ide.rename-tab']).toBe('F2');
});

test('an override for an unknown id, and one for a fixed row, change nothing', () => {
  stop = startKeybindingSync();
  const before = { ...dispatcher.getBindings() };
  set({ version: 1, overrides: { 'gone.action': { [p]: 'F6' }, 'app.quit': { [p]: 'F6' } }, dropped: [] });
  expect(dispatcher.getBindings()).toEqual(before);
});

test('after stop, settings changes no longer reach the table', () => {
  stop = startKeybindingSync();
  stop();
  set({ version: 1, overrides: { 'ide.rename-tab': { [p]: 'F6' } }, dropped: [] });
  expect(dispatcher.getBindings()['ide.rename-tab']).toBe('F2');
});
