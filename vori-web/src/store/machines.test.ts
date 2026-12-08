import { afterEach, expect, test, vi } from 'vitest';
import { createSavedMachine, machineUrl, migrateMachines, selectedMachineUrl, type SavedMachine } from './machines';
import { useView } from './view';
import { Connection, defaultServerUrl } from '../connection/connection';
import { useLive } from './live';
afterEach(() => { vi.unstubAllGlobals(); useView.setState({ machines: [], activeMachine: '' }); useLive.setState({ conn: 'connecting' }); });
const legacy = [{ name: 'Studio', url: 'https://studio.example.invalid' }];
function migrated(raw: Record<string, unknown>) { return migrateMachines(raw) as { machines: SavedMachine[]; activeMachine: string; machineIdentityVersion: 1 }; }
test('an existing unique saved selection still reaches its original address after migration', () => {
  const prefs = migrated({ machines: legacy, activeMachine: 'Studio' });
  expect(selectedMachineUrl(prefs.machines, prefs.activeMachine)).toBe(legacy[0].url);
  expect(migrateMachines(prefs)).toEqual(prefs);
});
test('two old records with the same name cannot silently pick a host', () => {
  const prefs = migrated({ machines: [...legacy, { name: 'Studio', url: 'https://other.example.invalid' }], activeMachine: 'Studio' });
  expect(selectedMachineUrl(prefs.machines, prefs.activeMachine)).toBeNull();
  expect(prefs.activeMachine).not.toBe('');
});
test('a missing old selection stays refused rather than becoming the default', () => {
  const prefs = migrated({ machines: legacy, activeMachine: 'Missing' });
  expect(prefs.activeMachine).not.toBe(''); expect(selectedMachineUrl(prefs.machines, prefs.activeMachine)).toBeNull();
});
test('renaming a display label cannot redirect a saved binding', () => {
  const first = createSavedMachine('Studio', 'https://first.example.invalid');
  const other = createSavedMachine('Other', 'https://other.example.invalid');
  expect(selectedMachineUrl([{ ...first, name: 'Renamed' }, { ...other, name: 'Studio' }], first.id)).toBe(first.url);
});
test('an unresolved modern ID is never resolved again as a display name', () => {
  const row = createSavedMachine('missing-id', 'https://other.example.invalid');
  const prefs = migrated({ machines: [row], activeMachine: 'missing-id', machineIdentityVersion: 1 });
  expect(selectedMachineUrl(prefs.machines, prefs.activeMachine)).toBeNull();
});
test('duplicate stored IDs are refused', () => { const row = createSavedMachine('Studio', 'https://one.example.invalid'); expect(selectedMachineUrl([row, { ...row, url: 'https://two.example.invalid' }], row.id)).toBeNull(); });
test.each(['not an address', 'javascript:alert(1)', 'https://user:pass@example.invalid', 'https://example.invalid?token=secret', 'https://example.invalid#fragment'])('rejects an unusable saved address %s', (url) => expect(machineUrl(url)).toBeNull());
test('address normalization preserves a supported server path', () => expect(machineUrl('https://studio.example.invalid/vault/')).toBe('https://studio.example.invalid/vault'));
test('the connection opens the selected ID’s address, independent of its label', () => { const row = createSavedMachine('Any label', 'https://studio.example.invalid/vault'); useView.setState({ machines: [row], activeMachine: row.id }); expect(defaultServerUrl()).toBe('wss://studio.example.invalid/vault/ws'); });
test('a refused saved binding opens no socket and exposes unreachable recovery', () => {
  const socket = vi.fn(); vi.stubGlobal('WebSocket', socket);
  useView.setState({ machines: [], activeMachine: 'missing-id' });
  const connection = new Connection(); connection.start();
  expect(socket).not.toHaveBeenCalled(); expect(defaultServerUrl()).toBeNull(); expect(useLive.getState().conn).toBe('unreachable'); connection.stop();
});
test('returning to the default is an explicit empty selection', () => { const prefs = migrated({ machines: legacy, activeMachine: '' }); expect(prefs.activeMachine).toBe(''); });
