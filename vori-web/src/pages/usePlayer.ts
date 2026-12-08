/**
 * The recorded explainer's browser side, state half (htmlpad design 14.3,
 * task 3E.1). `usePlayer()` reads the Mac player's published slice
 * (`session.player`, `vori/pages/player.py`); `sendPlayer` posts a press
 * as the `page.player` act. No UI here — `Player.tsx` draws it.
 *
 * Tolerant of an older backend: the key is absent until a recording is
 * loaded, and an engine that predates the player never sends it, so an
 * absent or empty slice is `null` and nothing downstream dereferences it.
 */

import type { PlayerSlot } from 'vori-types';
import { connection } from '../connection/connection';
import { useSession } from '../store/slices';

/** The commands the Mac's `page.player` act takes (`player.CMDS`, less
 *  `status`, which a button never sends). */
export type PlayerCmd = 'play' | 'pause' | 'seek' | 'stop';

/** The published slice, or `null` when nothing is loaded. */
export function usePlayer(): PlayerSlot | null {
  return useSession((s) => {
    const p = (s.data as { player?: PlayerSlot } | undefined)?.player;
    return p && typeof p === 'object' && p.id ? p : null;
  });
}

/** Post one press. `t` (seconds) rides along on `seek`, and on `play` to
 *  start from a point; `id` names the recording the press was made on, so
 *  the Mac refuses a press that outlived its page. Returns the request id. */
export function sendPlayer(
  cmd: PlayerCmd, t?: number, id?: string,
  done?: (ok: boolean, why?: string) => void,
): string {
  const payload: { cmd: PlayerCmd; t?: number; id?: string } = { cmd };
  if (t !== undefined) payload.t = t;
  if (id) payload.id = id;
  return connection.act('page.player', payload, done);
}
