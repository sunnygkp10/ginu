/**
 * The tap-to-resume affordance (outbound-speech-dead note §5
 * candidate 2). rtc.ts already retries `.play()` on its own — on every
 * track, on visibility, on any tap on the session screen — but none of
 * that is guaranteed to land, and a silent speaker with nothing on screen
 * is not debuggable by the person holding the phone. This is the one
 * explicit, always-reachable way back, for whenever the quiet retries
 * don't.
 */
import { InlineAlert } from '../components/InlineAlert';
import { Button } from '../components/Button';
import { phaseClass, usePresence } from '../app/motion';
import { useLive } from '../store/live';
import { resumeSpeaker } from './rtc';

export function SpeakerFaultBanner() {
  const fault = useLive((s) => s.speakerFault);
  const presence = usePresence(fault, true);
  if (!presence.mounted) return null;
  return (
    <div
      ref={presence.ref}
      className={`fixed inset-x-0 top-0 z-[75] flex justify-center px-lg ${phaseClass('toast', presence.phase, presence.instant)}`}
      style={{ paddingTop: 'calc(env(safe-area-inset-top) + 0.5rem)' }}
    >
      <InlineAlert tone="error" className="items-center bg-raised" action={<Button variant="secondary" size="compact" onClick={() => resumeSpeaker()}>Tap to resume</Button>}>
        <span className="text-fg">Speaker paused</span>
      </InlineAlert>
    </div>
  );
}
