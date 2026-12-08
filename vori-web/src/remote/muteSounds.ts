/**
 * The phone's ears on the two mute facts the Mac publishes (mutenudge): who
 * has the user muted, and the once-per-mute nudge counter. Nothing here
 * decides anything — the Mac judges when the user has talked into an automatic
 * mute long enough; this only keeps `chime.ts` told who muted the user and
 * plays the nudge when the counter moves.
 */

import { useEffect, useRef } from 'react';
import { useSession } from '../store/slices';
import { nudgeChime, setMuteBy } from './chime';

export function useMuteSounds(): void {
  const muteBy = useSession((s) => s.data.mute_by);
  const nudges = useSession((s) => s.data.muted_speech_nudge);
  // The first value seen is history — a reload or a reconnect hands back the
  // count as it stands, and replaying it would nudge about a mute long over.
  const seen = useRef<number | undefined>(undefined);

  useEffect(() => {
    setMuteBy(muteBy);
  }, [muteBy]);

  useEffect(() => {
    if (nudges === undefined) return;
    const prev = seen.current;
    seen.current = nudges;
    if (prev !== undefined && nudges > prev) nudgeChime();
  }, [nudges]);
}
