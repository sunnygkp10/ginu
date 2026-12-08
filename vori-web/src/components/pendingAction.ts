import { connection } from '../connection/connection';
import { create } from 'zustand';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';

/** Adapt an acknowledged action to the shared button's promise lifetime.
 * Keep each caller's existing success/refusal handling. */
export function pendingAct(...[name, params, callback]: Parameters<typeof connection.act>): Promise<void> {
  return new Promise((resolve) => {
    connection.act(name, params, (ok, why, data) => {
      try {
        if (callback) callback(ok, why, data);
        else if (!ok) useLive.getState().toast(why || 'The action could not be completed.', true);
      } finally { resolve(); }
    });
  });
}

/** The three switches a tap can flip ahead of the Mac's word (F6). */
export type ControlField = 'paused' | 'mic_muted' | 'speaker_muted';
export type ControlOverlay = Partial<Record<ControlField, boolean>>;

/** No ack inside this long and the tap is undone. */
export const CONTROL_ACK_TIMEOUT_MS = 5000;

/** What the person asked for, shown at once. An entry exists exactly while its
 *  tap is unsettled, so its presence is also what the button's spinner reads. */
export const useControlOverlay = create<ControlOverlay>(() => ({}));

const timers = new Map<ControlField, ReturnType<typeof setTimeout>>();

function settle(field: ControlField): void {
  const t = timers.get(field);
  if (t) clearTimeout(t);
  timers.delete(field);
  if (useControlOverlay.getState()[field] === undefined) return;
  useControlOverlay.setState((s) => {
    const next = { ...s };
    delete next[field];
    return next;
  }, true);
}

// A session patch always wins: the moment the Mac publishes a different value
// for a switch, the overlay on it goes, whatever it said.
useSession.subscribe((state, prev) => {
  const overlay = useControlOverlay.getState();
  for (const field of Object.keys(overlay) as ControlField[]) {
    if (state.data[field] !== prev.data[field]) settle(field);
  }
});

function isControlState(data: unknown): data is Partial<Record<ControlField, boolean>> {
  return typeof data === 'object' && data !== null
    && (['paused', 'mic_muted', 'speaker_muted'] as const).every(
      (k) => (data as Record<string, unknown>)[k] === undefined
        || typeof (data as Record<string, unknown>)[k] === 'boolean');
}

/** Tap a switch: show `value` now, send the act, settle on the ack.
 *  - ack carries `{paused, mic_muted, speaker_muted}` → applied to the session;
 *  - ack without it (an older backend) → wait for the session patch;
 *  - `ok:false` → revert and say why; silence for 5 s → revert. */
export function optimisticAct(
  name: 'mic_mute' | 'speaker_mute' | 'pause',
  field: ControlField,
  value: boolean,
): void {
  settle(field);
  useControlOverlay.setState({ [field]: value });
  timers.set(field, setTimeout(() => settle(field), CONTROL_ACK_TIMEOUT_MS));
  connection.act(name, { on: value }, (ok, why, data) => {
    if (useControlOverlay.getState()[field] !== value) return;   // already settled
    if (!ok) {
      settle(field);
      useLive.getState().toast(why || 'The action could not be completed.', true);
      return;
    }
    if (isControlState(data) && Object.keys(data).length > 0) {
      const state = data as Partial<Record<ControlField, boolean>>;
      useSession.setState((s) => ({ data: { ...s.data, ...state } }));
      settle(field);
    } else if (useSession.getState().data[field] === value) {
      settle(field);
    }
    // otherwise keep the overlay: the session patch, or the timer, settles it
  });
}
