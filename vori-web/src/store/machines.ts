/** Machine-local identities (decision 0035). Labels resolve only at the legacy migration door. */
export interface SavedMachine { id: string; name: string; url: string }
export function createSavedMachine(name: string, url: string): SavedMachine {
  // getRandomValues, not randomUUID: randomUUID is secure-context only, and
  // this runs inside view.ts load(), whose catch silently discards EVERY
  // preference. Over plain http from a LAN address that would reset the app
  // on every load, with no error anyone could see.
  const bytes = crypto.getRandomValues(new Uint8Array(6));
  const id = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return { id, name, url };
}
export function machineUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null;
    return url.href.replace(/\/$/, '');
  } catch { return null; }
}
export function migrateMachines(raw: Record<string, unknown>): Record<string, unknown> {
  const rows = Array.isArray(raw.machines) ? raw.machines : [];
  const machines: SavedMachine[] = rows.filter((row) => row && typeof row.name === 'string' && typeof row.url === 'string').map((row) =>
    typeof row.id === 'string' && row.id ? { id: row.id, name: row.name, url: row.url } : createSavedMachine(row.name, row.url));
  const selection = typeof raw.activeMachine === 'string' ? raw.activeMachine : '';
  let activeMachine = selection;
  if (selection && raw.machineIdentityVersion !== 1) {
    const matches = machines.filter((row) => row.name === selection);
    // An existing ID is already a binding, never resolve it as a name.
    if (!machines.some((row) => row.id === selection)) activeMachine = matches.length === 1 ? matches[0].id : `unresolved:${selection}`;
  }
  return { ...raw, machines, activeMachine, machineIdentityVersion: 1 };
}
export function selectedMachineUrl(machines: SavedMachine[], id: string): string | null {
  const matches = machines.filter((row) => row.id === id);
  return matches.length === 1 ? machineUrl(matches[0].url) : null;
}
