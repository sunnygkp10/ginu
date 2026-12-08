import type { DisplayActivity } from './Face';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';

/** The activity to display on screen: the session's activity when live,
 *  'reconnecting' when the transport is down and the app is frozen.
 *  (freeze-reconnect.md §4.6) */
export function useDisplayActivity(): DisplayActivity {
  const conn = useLive((s) => s.conn);
  const activity = useSession((s) => s.data.activity);

  if (conn === 'reconnecting') {
    return 'reconnecting';
  }
  // `activity` is absent before a session slice has ever been received
  // (frontend-must-tolerate-old-backend) — 'muted' is the same "nothing
  // to show yet" reading the landing already uses for this state.
  return activity ?? 'muted';
}
