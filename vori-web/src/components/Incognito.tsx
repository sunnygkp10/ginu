/**
 * Incognito, made visible. The backend's `/incognito` (session command) stops
 * the transcript, notes, logs and learning; until now it was voice-only and
 * invisible. Three pieces, one source of truth (`session.incognito`):
 *
 *   useIncognito()      the flag, read as `=== true` so a backend that does
 *                       not serve the field reads as off, never undefined
 *   IncognitoToggle     the ghost button in the voice controls
 *   IncognitoMark       the ghost glyph, for headers and Ginu's icon
 *   IncognitoBanner     the honest line on the overview while it is on
 */

import { Ghost } from 'lucide-react';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { useWired } from '../store/wired';
import { ICON } from './icons';
import { InlineAlert } from './InlineAlert';
import { PendingButton } from './PendingButton';
import { pendingAct } from './pendingAction';

/** The one wording. Generic on purpose: it names no provider or employer. */
export const INCOGNITO_NOTICE =
  'Incognito — Ginu saves nothing from here. Your model provider or organisation may still log requests.';

export function useIncognito(): boolean {
  return useSession((s) => s.data.incognito === true);
}

export function IncognitoMark({ size = ICON.control, className }: { size?: number; className?: string }) {
  const on = useIncognito();
  if (!on) return null;
  return (
    <span role="img" aria-label="Incognito" data-testid="incognito-mark"
          className={className} style={{ color: 'var(--accent)' }}>
      <Ghost size={size} />
    </span>
  );
}

export function IncognitoToggle({ size = ICON.control, className = '' }: { size?: number; className?: string }) {
  const on = useIncognito();
  const wired = useWired({ acts: ['session_command'] });
  if (!wired.wired) return null;
  return (
    <PendingButton
      aria-label={on ? 'turn incognito off' : 'turn incognito on'}
      aria-pressed={on}
      title={on ? 'Incognito is on — Ginu saves nothing' : 'Incognito — Ginu saves nothing from here'}
      className={className}
      style={on ? { color: 'var(--accent)' } : undefined}
      onClick={() => pendingAct('session_command', { name: 'incognito', arg: on ? 'off' : 'on' }, (ok, why) => {
        if (!ok) useLive.getState().toast(why || 'incognito did not change', true);
      })}
    >
      <Ghost size={size} />
    </PendingButton>
  );
}

export function IncognitoBanner() {
  if (!useIncognito()) return null;
  return (
    <InlineAlert tone="warning" icon={<Ghost size={ICON.control} strokeWidth={1.5} />}
                 data-testid="incognito-banner" className="mx-lg mt-sm shrink-0">
      {INCOGNITO_NOTICE}
    </InlineAlert>
  );
}
