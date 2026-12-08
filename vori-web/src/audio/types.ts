/**
 * PROVISIONAL, but only for what the backend has not landed. The slice shape
 * (`MachineAudioChoice`, `AudioDeviceRow`, `AudioKind`) is real as of C1 and
 * lives in `vori-types/src/schema.ts`; it is re-exported here so the picker's
 * imports stay put. What remains local, to be deleted with C2, C7 and C8: the
 * act params, the `mic` level field and the cast that sends the two acts.
 */

import type { AudioDeviceRow, AudioKind, MachineAudioChoice } from 'vori-types';
import { connection } from '../connection/connection';

export type { AudioDeviceRow, AudioKind, MachineAudioChoice };

/** C2 `set_audio_device` params; `id: null` = follow the system. */
export interface SetAudioDeviceParams { kind: AudioKind; id: string | null }

/** C7: `LevelPayload` plus the microphone's peak since the last tick —
 *  linear RMS 0–1, or null while a phone holds the audio. Absent from an
 *  older backend. */
export interface MicLevelPayload { mic?: number | null }

/** The two acts are not in `ActName` yet, so `connection.act` will not take
 *  them typed. One cast, here, instead of one per caller; it goes with this
 *  file when C2 and C8 land. */
export function sendProvisionalAct(
  name: 'set_audio_device' | 'test_speaker',
  params: SetAudioDeviceParams | Record<string, never>,
  onAck: (ok: boolean, why?: string) => void,
): void {
  (connection.act as (n: string, p: unknown, cb: typeof onAck) => string)(name, params, onAck);
}
