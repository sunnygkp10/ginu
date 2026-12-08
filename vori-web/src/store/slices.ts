/**
 * One Zustand store per schema slice — an exact mirror of what the server
 * sent, versioned. `apply()` is the ONLY writer and only the connection
 * layer calls it (frontend-arch §5.1); screens read through selector hooks.
 *
 * `version === -1` means "nothing received yet". Screens must not render a
 * default value as if it came from the server (the no-fake-data rule §7):
 * gate on `useWired` + a received version.
 */

import { create } from 'zustand';
import type { SliceName, Slices } from 'vori-types';
import { applyDiff as mergeDiff, type DiffSections } from './diff';

export interface SliceStore<T> {
  data: T;
  version: number;
  /**
   * The server sent a diff computed from a version this client does not
   * hold, and a `sync` for this slice is in flight (state-sync design
   * §3.4). The data on screen is the last good state and keeps being
   * painted — a gap is a slice that is BEHIND, never a slice that is
   * wrong, and blanking it would be the one thing worse than lag.
   *
   * Read by the syncing status, not by the screens.
   */
  gap: boolean;
  apply: (data: T, version: number) => void;
  /** Merge a diff onto the held data (design §3.7). Only ever called by
   *  the connection layer, which has already checked the version rule. */
  merge: (patch: DiffSections, version: number) => void;
  setGap: (gap: boolean) => void;
}

/**
 * Fields whose own schema default IS the honest "not reported" reading —
 * `mic_permission`'s own comment already promises `unknown` is what an
 * older backend leaves it at, the same word the UI already shows for "no
 * session has said otherwise". That is NOT true of most fields (`tone`'s
 * default is a real, selectable value; `audio_health`'s is a populated
 * object) — filling those in on a field the server never sent would be
 * exactly the no-fake-data violation the module doc above warns about, and
 * two existing tests hold that line (Engine.test.tsx's "an older backend
 * with no audio_health key at all reads as not reported, not a crash",
 * Voice.test.tsx's "unreported settings stay unreported instead of
 * claiming a default selection"). So this is opt-in per slice, not a
 * blanket merge: only a field named here gets defaulted when a full
 * replacement omits it; everything else stays `undefined`, exactly as
 * before, and a screen that reads it unguarded still has to guard.
 */
function createSliceStore<K extends SliceName>(
  initial: Slices[K], safeDefaults: ReadonlyArray<keyof Slices[K]> = [],
) {
  return create<SliceStore<Slices[K]>>((set) => ({
    data: initial,
    version: -1,
    gap: false,
    apply: (data, version) => {
      let merged = data;
      for (const key of safeDefaults) {
        if (data[key] !== undefined) continue;
        if (merged === data) merged = { ...data };
        merged[key] = initial[key];
      }
      set({ data: merged, version, gap: false });
    },
    merge: (patch, version) =>
      set((s) => ({
        // The double cast is the schema boundary showing through: a slice
        // interface is a closed shape and a patch is by definition the
        // part of it the server chose to name, so there is no type that
        // describes "this object with those keys replaced". The merge
        // itself is tested against the same fixtures the server is.
        data: mergeDiff(s.data as unknown as Record<string, unknown>,
                        patch) as unknown as Slices[K],
        version,
        gap: false,
      })),
    // Guarded, not because the write is expensive but because every
    // settled patch clears a flag that is almost always already clear,
    // and an unconditional `set` is a store notification — one extra
    // render of every subscriber, per patch, forever.
    setGap: (gap) => set((s) => (s.gap === gap ? s : { ...s, gap })),
  }));
}

export const useSession = createSliceStore<'session'>({
  mode: 'normal', mic_attention: 'voice', incognito: false,
  activity: 'listening', activity_detail: '', transport: 'local',
  remote: { state: 'off', capability: '', remaining_s: 0 },
  started_at: 0, duration_s: 0, model: '', permission_mode: '',
  cpu_pct: 0, mem_pct: 0, speaker_muted: false, vault: {},
  landing: false, greeting: { heading: '', body: '' },
});

export const useConversation = createSliceStore<'conversation'>({
  lines: [], pending: [], speaking: {}, partial: '',
  turn_active: false, turn_tools: [], turn_count: 0,
});

export const useAgents = createSliceStore<'agents'>({
  agents: {}, scratchpad: {},
});

// Home's projection of `agents` (phone Home payload, option 1): only the
// records Home draws — live lanes, and open VS Code tabs for the dock.
// Never received from an older backend;
// Home reads `agents` then (`useWired`).
export const useAgentsLive = createSliceStore<'agents_live'>({ agents: {} });

// The bell's projection of `agents`: only lanes blocked on a person, slim. Never
// received from an older backend; the bell reads `agents` then
// (`useNewsAgents`, `useWired`).
export const useAgentsNews = createSliceStore<'agents_news'>({ agents: {} });

// The VS Code chat tabs (design §12). Empty until an engine that has them
// says otherwise, which is also what an older engine leaves here forever.
export const useIde = createSliceStore<'ide'>({ tabs: {}, models: [] });

export const useAttention = createSliceStore<'attention'>({
  queue: [], awaiting_answer: false, pending_consent: {},
  pacing: { gap_s: 0, nudge_gap_s: 0, unanswered: 0, muted: false, silent_until: 0 },
});

export const usePermissions = createSliceStore<'permissions'>({
  pending: [], standing_grants: [], server_grants: [], tool_grants: [], grant_origins: {}, mode: '',
});

export const useReview = createSliceStore<'review'>({
  active: {}, lease_paths: [], pending: [],
});

export const useMemoryMeta = createSliceStore<'memory_meta'>({
  files: [], incognito: false,
  counts: {}, assumptions_unconfirmed: 0, unreconciled: 0,
  embedding: {}, last_write: {}, dreamer: {},
});

export const useSettings = createSliceStore<'settings'>({
  voice: '', speed: { current: 0, default: 0, min: 0, max: 0, step: 0 },
  tone: 'warm', verbosity: '', diagnostics: false,
  ui: { components: false, panels: true }, keyboard: [],
  model: '', worker_model: '',
  adaptive: { eagerness: 0, pause_floor_ms: 0, pause_floor_prior_ms: 0 },
  worker_cap: { current: 4, default: 4, min: 1, max: 20 },
  provenance: {},
  scratchpad: { autoclose: false, idle_floor_s: 60, idle_per_chars: 400, idle_per_chars_s: 1,
               idle_ceiling_s: 120, countdown_s: 15 },
  engine: {
    platform: 'claude', platforms: ['claude'],
    availability: [],
    effort_choices: {},
    rows: {
      light: { alias: null, pinned: false, source: 'default', effort: null, default_effort: '' },
      standard: { alias: null, pinned: false, source: 'default', effort: null, default_effort: '' },
      deep: { alias: null, pinned: false, source: 'default', effort: null, default_effort: '' },
    },
    cli_version: '', mapped_at: null,
  },
});

export const useProfile = createSliceStore<'profile'>({ fields: [], usage: [] });

export const useProjects = createSliceStore<'projects'>({
  products: [], projects: [], active: '',
});

// `projects.streams` on its own, for Home's register. Same fallback rule as
// `useAgentsLive`: an older backend never sends it and Home reads
// `projects.streams` instead.
export const useStreams = createSliceStore<'streams'>({ streams: [] });

export const useMachine = createSliceStore<'machine'>({
  input_device: '', output_device: '', device_pair: '', coupled: false,
  audio_health: { watchdog: '', aec: '' }, wakelock_reasons: [],
  // onboarding design §7.2. `unknown` until a session says otherwise, which
  // is also what an older backend leaves it at — the surfaces that render
  // this must treat unknown as "say nothing", not as "denied".
  mic_permission: { state: 'unknown', hint: '' },
  roles: {}, services: {},
}, ['mic_permission']);

// D3 (machine-channel.md §4.2/§5): the ops-log channel — `machine_channel`,
// never `machine`, which is the device/audio slice above.
export const useMachineChannel = createSliceStore<'machine_channel'>({
  lines: [], cursor: 0, pause_at: 0,
});

export const useShells = createSliceStore<'shells'>({
  shells: [], groups: [], tmux: { present: false, version: '', hint: '' },
});

export const useExtensions = createSliceStore<'extensions'>({
  agents: [], skills: [], triggers: [], integrations: [], workflows: [],
  surfaces: [], vocabulary: {}, packs: [], counts: {}, policy: {},
});

export const useExtActivity = createSliceStore<'ext_activity'>({
  triggers: [], runs: [], awaiting: {}, pending_install: {}, probing: [],
  hooks_wired: false,
});

// updates-and-distribution §4.1. The defaults are the never-checked state,
// which is also what an older backend leaves here forever: `available`
// false, so nothing is indicated until a check has actually succeeded.
export const useUpdates = createSliceStore<'updates'>({
  current: '', latest: '', available: false, notes: '', pub_date: '',
  size: 0, min_os: '', checked_at: null, check_error: null, dismissed: '',
  auto_update: false, stage: 'idle', stage_error: null,
});

// service-notice plan. The defaults are "nothing to say", which is also what
// an older backend leaves here forever: no items, so nothing is rendered.
export const useNotices = createSliceStore<'notices'>({
  items: [], dismissed: [], checked_at: null,
});

/** An update is waiting and the person has not waved it away. The rule is
 *  `available && latest !== dismissed` (an exact string comparison, so a newer
 *  version raises it again), gated on a received version — a never-received
 *  slice indicates nothing rather than defaulting to a guess. */
export function useUpdateAvailable(): boolean {
  return useUpdates((s) => s.version >= 0 && s.data.available
    && s.data.latest !== '' && s.data.latest !== s.data.dismissed);
}

// identity §5 item 1. The defaults are signed out and *reachable*: unknown is
// not unreachable, so the row shows doors until a probe actually failed.
// `name` and `picture` are null until a sign-in gives them, and a backend
// older than avatarsrv never will — null is the honest default, not ''.
export const useAccount = createSliceStore<'account'>({
  signed_in: false, reachable: true, doors: [], name: null, picture: null,
});

/**
 * Is the mic closed right now? One reading, for every surface that draws a
 * mic (the voice bar, the desktop shell's global shortcut) — they used to
 * derive it separately and would drift the moment one was touched.
 * `mic_muted` is the server's own answer and the only correct one since
 * state/micflag gave the mic a door of its own: a session can sit in text
 * mode with the mic wide open for dictation, which the derivation below
 * calls muted. That derivation stays as the fallback for a backend older
 * than mutefix — absent means "derive", never a crash.
 *
 * Pause is deliberately NOT folded in: it is a display override the voice
 * bar applies over the top, and a caller that toggles the mic needs the
 * real value underneath.
 */
export function micIsMuted(s: Slices['session']): boolean {
  return s.mic_muted ?? (s.mic_attention !== 'voice' || s.activity === 'muted');
}

/** The connection layer's write door, keyed by slice name. `subscribe` is
 *  in the type (every value here is a real zustand store hook, which has
 *  always had one) so `subscribeSlices` below can use it without a second,
 *  parallel map of the same seventeen stores. */
export const sliceStores: {
  [K in SliceName]: {
    getState: () => SliceStore<Slices[K]>;
    subscribe: (
      listener: (state: SliceStore<Slices[K]>, prevState: SliceStore<Slices[K]>) => void,
    ) => () => void;
  };
} = {
  session: useSession,
  conversation: useConversation,
  agents: useAgents,
  agents_live: useAgentsLive,
  agents_news: useAgentsNews,
  ide: useIde,
  attention: useAttention,
  permissions: usePermissions,
  review: useReview,
  memory_meta: useMemoryMeta,
  settings: useSettings,
  profile: useProfile,
  machine: useMachine,
  machine_channel: useMachineChannel,
  projects: useProjects,
  streams: useStreams,
  shells: useShells,
  extensions: useExtensions,
  ext_activity: useExtActivity,
  updates: useUpdates,
  notices: useNotices,
  account: useAccount,
};

/**
 * Every slice's data+version, on every change that actually replaced
 * either — the connection layer's write side for IndexedDB persistence
 * (remote-state-transport design §9.1, build L7). A `setGap` toggle alone
 * notifies zustand too but leaves `data`/`version` referentially unchanged,
 * so it is filtered out here rather than costing a write for nothing.
 */
export function subscribeSlices(
  listener: (name: SliceName, data: unknown, version: number) => void,
): () => void {
  const names = Object.keys(sliceStores) as SliceName[];
  const unsubs = names.map((name) =>
    sliceStores[name].subscribe((s, prev) => {
      if (s.data === prev.data && s.version === prev.version) return;
      listener(name, s.data, s.version);
    }));
  return () => { for (const unsub of unsubs) unsub(); };
}

export function applyPatch(slice: string, data: unknown, version: number): void {
  const store = sliceStores[slice as SliceName];
  if (!store) return; // a slice this build doesn't know — never a crash
  store.getState().apply(data as never, version);
}

/**
 * A diff patch onto a slice (design §3.7). The connection layer has
 * already decided this patch is applicable; this only does the merge.
 *
 * Returns false for a slice this build does not know, so the caller can
 * leave the version alone rather than pretend to hold something it threw
 * away — the same posture `applyPatch` takes, made visible because a diff
 * chain has to stay honest about what was skipped.
 */
export function applySliceDiff(slice: string, patch: DiffSections,
                               version: number): boolean {
  const store = sliceStores[slice as SliceName];
  if (!store) return false;
  store.getState().merge(patch, version);
  return true;
}

/** Mark a slice as behind (a `sync` is in flight for it), or caught up.
 *  Never touches `data`: the screen keeps painting the last good state. */
export function setSliceGap(slice: string, gap: boolean): void {
  sliceStores[slice as SliceName]?.getState().setGap(gap);
}

/** Every slice currently marked behind — what the syncing status reads. */
export function gappedSlices(): string[] {
  return Object.entries(sliceStores)
    .filter(([, store]) => store.getState().gap)
    .map(([name]) => name);
}

/**
 * A slice the server NAMED in `root` but chose not to send, which this
 * client has never received — the belt to the epoch's braces. Left alone it would sit
 * at `-1` forever, invisible to every screen that gates on a received
 * version, because the two sides disagree about what the client holds.
 *
 * Only version 0 is repairable here, and that limit is the whole point:
 * a slice at version 0 has never been written, so the schema default the
 * store was built with IS what the server holds and nothing is invented.
 * At any higher version there is real data we do not have, and claiming
 * to hold it would manufacture exactly the stale-forever state this
 * change exists to end — so we leave it at `-1`, which makes the next
 * handshake ask for it.
 */
export function markEmptyReceived(slice: string, version: number): boolean {
  const store = sliceStores[slice as SliceName];
  if (!store || version !== 0) return false;
  const s = store.getState();
  if (s.version >= 0) return false;   // already received: never touch it
  s.apply(s.data as never, version);
  return true;
}

/** Back to "nothing received yet" without touching `data`, so every
 *  screen keeps painting the last state it had while the fresh snapshot
 *  is in flight. The next `have` then claims nothing and is answered
 *  with everything. */
export function resetVersions(): void {
  for (const store of Object.values(sliceStores)) {
    const s = store.getState();
    if (s.version >= 0) s.apply(s.data as never, -1);
  }
}

export function sliceVersion(slice: string): number {
  return sliceStores[slice as SliceName]?.getState().version ?? -1;
}

/** Is a `sync` in flight against this slice right now (state-sync §3.4)?
 *  Plain getter, not a hook — `useReceived` below is the reactive one; this
 *  is for one-shot reads (the view-latency measurement, build L5). */
export function sliceGap(slice: string): boolean {
  return sliceStores[slice as SliceName]?.getState().gap ?? false;
}

/**
 * "Do I have this slice at all" (remote-state-transport design §8.3) —
 * distinct from `useWired`'s "does this server serve it". A slice can be
 * wired (named in a past hello) and still unreceived: mid-reconnect, after
 * `resetVersions()` drops every version back to -1 while the fresh hello is
 * still in flight, or — once lazy attach (build L6) lands — a slice the
 * server has only ever NAMED, never sent. A screen gates its default data
 * on this, not on `wired` alone, or it paints the empty-store defaults as
 * if they were the server's answer.
 */
export function useReceived(slice: SliceName): boolean {
  const store = sliceStores[slice] as unknown as
    (selector: (s: SliceStore<unknown>) => boolean) => boolean;
  return store((s) => s.version >= 0);
}

/** The slice has arrived and is not catching up. A count read from a slice
 *  that has not (or is behind, `gap`) would be a guess, so a hub card waits
 *  on this and shows a loading state until it is true. */
export function useSliceFresh(slice: SliceName): boolean {
  const store = sliceStores[slice] as unknown as
    (selector: (s: SliceStore<unknown>) => boolean) => boolean;
  return store((s) => s.version >= 0 && !s.gap);
}

export function sliceVersions(): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [name, store] of Object.entries(sliceStores)) {
    const v = store.getState().version;
    if (v >= 0) out[name] = v;
  }
  return out;
}
