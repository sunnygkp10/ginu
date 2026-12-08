/**
 * The typed line's one door: the same `say` act the message field sends, with
 * the same local echo (design §8.4). The field and the scratchpad's clickable
 * choice both go through here, so an answer clicked on a card reads in the
 * transcript exactly as if it had been typed.
 */
import { connection } from '../connection/connection';
import { useLive } from './live';
import { usePendingSay } from './pendingSay';

/** Send `text` as a typed turn. `done` fires with the server's ack. */
export function sayTyped(text: string, done?: (ok: boolean, why?: string) => void): void {
  // drawn only when the act actually left the wire: a discarded turn (not
  // connected) already gets its own toast, and a permanently-stuck pending
  // line on top of that would be worse than the one signal alone
  const wasLive = useLive.getState().conn === 'live';
  let rid = '';
  rid = connection.act('say', { text }, (ok, why) => {
    if (!ok) usePendingSay.getState().fail(rid, why ?? '');
    done?.(ok, why);
  });
  if (wasLive) usePendingSay.getState().start(rid, text);
}
