/**
 * Ephemeral server feeds that are not slices: the `level` stream (VoiceBar
 * amplitude), agent tail lines, conversation stream lines, act toasts, and
 * the connection lifecycle itself. All of it originates on the server or in
 * the transport — none of it is invented client-side.
 */

import { create } from 'zustand';
import type { LevelPayload, PairingPayload } from 'vori-types';

export type ConnState =
  | 'connecting' | 'syncing' | 'live' | 'reconnecting' | 'unreachable' | 'ended';

export interface Toast {
  id: number;
  text: string;
  error: boolean;
}

interface LiveState {
  conn: ConnState;
  queuedActs: number;
  level: LevelPayload | null;
  /** the live remote-pairing QR + passcode, or null while none is up —
   *  re-sent every server tick while WAITING, never persisted (see
   *  PairingPayload); a stale value clears itself within one tick of the
   *  pairing block leaving the terminal too. */
  pairing: PairingPayload | null;
  /** bounded per-agent tail lines that arrived over the stream since load */
  tails: Record<string, string[]>;
  toasts: Toast[];
  /** How many resyncs have been asked for. `Connection.resync()` bumps it
   *  and App.tsx hands it to every route ErrorBoundary as its reset key,
   *  so the one action that re-fetches the state also clears the sections
   *  a bad piece of it crashed. Never read as a count — only as "this
   *  changed". */
  resyncs: number;
  /** How many transports have come up under this page.
   *  `Connection.bindTransport` bumps it once per successful open, and
   *  anything registered with the SERVER rather than with this store —
   *  a shell attachment, which dies with the connection that asked for
   *  it — re-registers when the number changes.
   *  It exists because the freeze took away an accident: a drop used to
   *  unmount the whole app, so every per-connection subscription re-registered
   *  for free on the remount. The app holds now, and nothing re-registers on its
   *  own. Never read as a count — only as "this is a different
   *  connection", the same discipline as `resyncs`.
   *
   *  Known gap, deliberately not closed here: the desktop's own
   *  `Connection.open()` socket path does not bump this, so a desktop
   *  reconnect still leaves an attached shell silently dead. That is
   *  today's behaviour on that path and D2 does not change it. */
  bindEpoch: number;
  /** True while the remote-web-ui speaker (rtc.ts's `<audio>` element) is
   *  known paused with a live track behind it — a WebKit autoplay pause
   *  that will not recover on its own. Read by SpeakerFaultBanner, the
   *  tap-to-resume affordance; a silent speaker is otherwise invisible to
   *  the person holding the phone. */
  speakerFault: boolean;
  /**
   * Slices that are still catching up behind a hello, by name
   * (state-sync design §3.6).
   *
   * The answer was "neither banner nor scrim, as posed": audio opens the
   * moment the connection is up, the app is interactive from channel-open,
   * and a small non-blocking status somewhere at the top says syncing
   * until the state has landed. So this is deliberately NOT part of
   * `conn` — `live` still means "the hello landed and acts can go out",
   * which is what every surface in the app gates interactivity on, and
   * this is the separate, quieter fact that some of the heavy slices are
   * still arriving.
   *
   * Empty is the normal state and renders nothing at all.
   */
  syncingSlices: string[];
  /** F8: whole seconds since the Mac's last 1 Hz `live` tick, once it is
   *  more than 2 s late; null while ticks are current — and null forever
   *  against an old backend that never sends one (the check is armed by
   *  the first tick, not by the connection). */
  staleS: number | null;
  setStaleS: (s: number | null) => void;
  setConn: (c: ConnState) => void;
  setSyncing: (slices: string[]) => void;
  setQueued: (n: number) => void;
  setLevel: (p: LevelPayload) => void;
  setPairing: (p: PairingPayload) => void;
  pushTail: (label: string, line: string) => void;
  bumpResync: () => void;
  bumpBind: () => void;
  toast: (text: string, error?: boolean) => void;
  dropToast: (id: number) => void;
  setSpeakerFault: (fault: boolean) => void;
}

let toastId = 0;
const TAIL_LIMIT = 400;

export const useLive = create<LiveState>((set) => ({
  conn: 'connecting',
  queuedActs: 0,
  level: null,
  pairing: null,
  tails: {},
  toasts: [],
  resyncs: 0,
  bindEpoch: 0,
  speakerFault: false,
  syncingSlices: [],
  staleS: null,
  setStaleS: (staleS) => set((st) => (st.staleS === staleS ? st : { staleS })),
  setConn: (conn) => set({ conn }),
  setSyncing: (syncingSlices) => set({ syncingSlices }),
  setQueued: (queuedActs) => set({ queuedActs }),
  setLevel: (level) => set({ level }),
  setPairing: (p) => set({ pairing: p.url ? p : null }),
  pushTail: (label, line) =>
    set((s) => ({
      tails: {
        ...s.tails,
        [label]: [...(s.tails[label] ?? []), line].slice(-TAIL_LIMIT),
      },
    })),
  bumpResync: () => set((s) => ({ resyncs: s.resyncs + 1 })),
  bumpBind: () => set((s) => ({ bindEpoch: s.bindEpoch + 1 })),
  toast: (text, error = false) =>
    set((s) => {
      const id = ++toastId;
      setTimeout(() => useLive.getState().dropToast(id), 5000);
      return { toasts: [...s.toasts, { id, text, error }] };
    }),
  dropToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
  setSpeakerFault: (speakerFault) => set({ speakerFault }),
}));
