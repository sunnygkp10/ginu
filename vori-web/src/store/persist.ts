/**
 * The phone's own copy of what the server last told it (remote-state-
 * transport design §9.1): every slice's data and version, and the boot id,
 * written on apply/merge — debounced, so a burst of diff patches costs one
 * disk write, not one per patch — and read back before the first `have` a
 * fresh page sends. IndexedDB, not localStorage: `agents` alone runs to a
 * megabyte and localStorage's synchronous, ~5 MB, string-only quota is the
 * wrong shape for it (design §9.1's own reasoning).
 *
 * Scoped by a caller-supplied key, one IndexedDB database per key, so two
 * pairings (two Macs, two credentials) never share a database and neither
 * can leak into the other — `connection.ts` is the only caller, and it
 * passes the pairing credential; the design note itself is silent on a
 * phone re-pairing to a different Mac.
 *
 * Feature-detected: a test environment or a browser with no IndexedDB
 * (design §11 assumption A11) degrades to "nothing persists, nothing
 * throws" rather than breaking every store update.
 */

const DB_PREFIX = 'vori-state:';
const SLICES_STORE = 'slices';
const META_STORE = 'meta';

/** Long enough that a burst of live patches (several a second on a busy
 *  slice) costs one write; short enough that a phone killed outright loses
 *  at most a fraction of a second of the board, not a whole session. */
const WRITE_DEBOUNCE_MS = 300;

function available(): boolean {
  return typeof indexedDB !== 'undefined';
}

function openDb(key: string): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_PREFIX + key, 1);
    req.onupgradeneeded = () => {
      const dbInstance = req.result;
      if (!dbInstance.objectStoreNames.contains(SLICES_STORE)) {
        dbInstance.createObjectStore(SLICES_STORE);
      }
      if (!dbInstance.objectStoreNames.contains(META_STORE)) {
        dbInstance.createObjectStore(META_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error as Error);
  });
}

export interface PersistedState {
  slices: Record<string, { data: unknown; version: number }>;
  boot: string | null;
}

const EMPTY_STATE: PersistedState = { slices: {}, boot: null };

/**
 * Everything held for `key`. Never throws: a blocked or corrupted store
 * reads the same as an empty one — the next `have` claims nothing and the
 * server sends the world, exactly like every reload before this build.
 */
export async function loadPersisted(key: string): Promise<PersistedState> {
  if (!available()) return EMPTY_STATE;
  try {
    const dbInstance = await openDb(key);
    try {
      const slices = await new Promise<Record<string, { data: unknown; version: number }>>(
        (resolve, reject) => {
          const out: Record<string, { data: unknown; version: number }> = {};
          const tx = dbInstance.transaction(SLICES_STORE, 'readonly');
          const cursorReq = tx.objectStore(SLICES_STORE).openCursor();
          cursorReq.onsuccess = () => {
            const cursor = cursorReq.result;
            if (!cursor) { resolve(out); return; }
            out[String(cursor.key)] = cursor.value as { data: unknown; version: number };
            cursor.continue();
          };
          cursorReq.onerror = () => reject(cursorReq.error as Error);
        },
      );
      const boot = await new Promise<string | null>((resolve, reject) => {
        const tx = dbInstance.transaction(META_STORE, 'readonly');
        const req = tx.objectStore(META_STORE).get('boot');
        req.onsuccess = () => resolve((req.result as string | undefined) ?? null);
        req.onerror = () => reject(req.error as Error);
      });
      return { slices, boot };
    } finally {
      dbInstance.close();
    }
  } catch {
    return EMPTY_STATE;
  }
}

// One open connection per key, reused by every write until the key changes.
// `connection.ts` holds one key for its whole lifetime, so in practice this
// opens once per page load.
let dbCache: { key: string; db: Promise<IDBDatabase> } | null = null;
function cachedDb(key: string): Promise<IDBDatabase> {
  if (!dbCache || dbCache.key !== key) dbCache = { key, db: openDb(key) };
  return dbCache.db;
}

const pending = new Map<string, Map<string, { data: unknown; version: number }>>();
const timers = new Map<string, ReturnType<typeof setTimeout>>();

function scheduleFlush(key: string): void {
  if (timers.has(key)) return;
  timers.set(key, setTimeout(() => { void flush(key); }, WRITE_DEBOUNCE_MS));
}

async function flush(key: string): Promise<void> {
  timers.delete(key);
  const writes = pending.get(key);
  if (!writes || writes.size === 0) return;
  pending.delete(key);
  try {
    const dbInstance = await cachedDb(key);
    const tx = dbInstance.transaction(SLICES_STORE, 'readwrite');
    const store = tx.objectStore(SLICES_STORE);
    for (const [name, value] of writes) store.put(value, name);
  } catch {
    // Best-effort: a write that fails costs the NEXT reload a full resync,
    // not a bug now.
  }
}

/** Queue a slice for the next debounced flush. Fire-and-forget — the store
 *  write is never on any critical path, only on the next reload's. */
export function persistSlice(key: string, name: string, data: unknown, version: number): void {
  if (!available()) return;
  let writes = pending.get(key);
  if (!writes) { writes = new Map(); pending.set(key, writes); }
  writes.set(name, { data, version });
  scheduleFlush(key);
}

/** The boot id, written at once rather than debounced — it changes once
 *  per Mac-side process restart, never in a burst the way patches do. */
export function persistBoot(key: string, boot: string): void {
  if (!available()) return;
  void (async () => {
    try {
      const dbInstance = await cachedDb(key);
      const tx = dbInstance.transaction(META_STORE, 'readwrite');
      tx.objectStore(META_STORE).put(boot, 'boot');
    } catch {
      // best-effort, as above
    }
  })();
}
