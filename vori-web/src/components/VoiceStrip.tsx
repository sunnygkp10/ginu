/**
 * The voice strip (mobile nav v2 C3): the phone's one voice surface, docked
 * above the tab bar on every route including Home. It replaces the floating
 * island and the sixth tab, both gone.
 *
 * What it shows is status, not control: the face, the state word and the live
 * level signal (the plinth) say what Ginu is doing. The spoken sentence is not
 * repeated here (a phone leaves it no room; Home shows it); a connection word
 * (`syncing`, `reconnecting`) rides beside them when there is one. The CONTROLS are exactly three buttons —
 * mic, speaker, pause — the picker lives under Settings › Voice.
 *
 * The strip is a plain `div` with a click handler on itself, not a button
 * holding buttons: a tap anywhere that is not one of the three goes Home, and
 * on Home it scrolls the transcript to the latest line instead.
 *
 * Until the session slice has arrived there is nothing true to say, so the
 * word and level are a placeholder rather than the "muted" the activity
 * defaults to.
 */

import { useLocation, useNavigate } from 'react-router-dom';
import { Skeleton } from './SurfaceSkeleton';
import { useConversationScroll } from '../screens/home/conversationScroll';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { ConnBadge, liveBadgeText, MuteButtons } from './VoiceBar';
import { Face, Plinth, STATE_WORD, stateColorVar } from './Face';
import { useDisplayActivity } from './useDisplayActivity';

export function VoiceStrip() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const received = useSession((s) => s.version >= 0);
  const activity = useDisplayActivity();
  const conn = useLive((s) => s.conn);
  const syncing = useLive((s) => s.syncingSlices);
  const toEnd = useConversationScroll((s) => s.toEnd);

  const connWord = conn !== 'live' || liveBadgeText(syncing) !== null;

  const onStrip = (e: React.MouseEvent) => {
    // the three controls act for themselves
    if ((e.target as HTMLElement).closest('button')) return;
    if (pathname === '/') toEnd?.();
    else navigate('/', { replace: true });
  };

  return (
    <div
      role="group"
      aria-label="voice"
      data-voice-strip
      onClick={onStrip}
      className="flex min-h-12 items-center gap-sm pl-md pr-xs"
    >
      {received ? (
        <>
          <Face activity={activity} bold />
          <span className="shrink-0 font-mono text-label font-semibold uppercase"
                style={{ color: stateColorVar(activity), letterSpacing: '0.5px' }}>
            {STATE_WORD[activity] ?? activity}
          </span>
          <Plinth activity={activity} />
        </>
      ) : (
        <Skeleton label="Loading voice state" tone="on-raised" inline className="h-4 w-28 shrink-0" />
      )}
      {/* the connection word when there is one; the sentence is on Home */}
      {connWord && (
        <span className="flex min-w-0 flex-1 items-center overflow-hidden"><ConnBadge /></span>
      )}
      <span className="ml-auto shrink-0"><MuteButtons devices={false} /></span>
    </div>
  );
}
