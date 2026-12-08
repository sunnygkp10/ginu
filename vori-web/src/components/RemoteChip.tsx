/**
 * The remote presence chip — TopBar, beside the machine chip. Answers one
 * question at a glance: is a phone actually driving this session right
 * now? It appears for `session.remote.state === 'connected'` — never for
 * plain `'off'` or `'dropped'` (CFG.REMOTE defaults true today, so every
 * session builds a controller; "enabled" would be a signal that's always
 * lit and therefore useless) — and for two more states relay design §5.5
 * added, each with its own reason to interrupt the same "off means
 * nothing to see" rule: `'burned'` (the window's token was ended after
 * five wrong passcodes, #3, a security event, not a routine
 * disconnect) and a `relay_health.state === 'degraded'` report (the relay
 * itself is unwell, independent of whether a phone is attached).
 *
 * `'dropped'` (the phone just disconnected) is deliberately treated the
 * same as `'off'` here, not as a softer "still live" state: the moment the
 * backend publishes `dropped`, the peer is already gone, and that state
 * can persist for the rest of the session if the phone never reconnects —
 * showing anything for it would be exactly the stale, ignorable alarm
 * this chip exists to avoid.
 *
 * A presence indicator, not a control — clicking the pill only opens a
 * tooltip with the relevant detail. Ending the session lives elsewhere:
 * the phone's own top bar (remote/RemoteSessionControls.tsx, which renders
 * in this exact slot on the remote client — never both at once), Settings
 * › Connections' Disconnect (RemoteConnections.tsx), or `/remote off`
 * typed anywhere. The ⓘ (InfoIcon, only present while the chip is) opens
 * the full explanation the same way any other surface's does.
 */

import { ShieldAlert, Smartphone, TriangleAlert } from 'lucide-react';
import { remaining } from '../app/format';
import { phaseClass, usePresence } from '../app/motion';
import { InfoIcon } from '../infopanel/InfoIcon';
import { useSession } from '../store/slices';
import { Tooltip } from './Tooltip';
import { ICON } from './icons'

export function RemoteChip() {
  // Defensive default: an older session may not publish `remote` at all
  // (Connections.tsx guards the same field the same way).
  const remote = useSession((s) => s.data.remote) ?? { state: '', capability: '', remaining_s: 0 };
  const connected = remote.state === 'connected';
  const burned = remote.state === 'burned';
  // Optional on RemoteState (vori-types): an older relay never sends it,
  // and that reads as "no report", not "degraded" — never invent a state
  // the server didn't say.
  const degraded = remote.relay_health?.state === 'degraded';
  const visible = connected || burned || degraded;
  const presence = usePresence(visible, true);
  if (!presence.mounted) return null;

  // Health takes the pill over presence when both are true — a degraded
  // relay is the more actionable fact, and a phone being connected to an
  // unwell relay is not itself reassuring.
  const tone = burned ? 'burned' : degraded ? 'degraded' : 'connected';

  const detail =
    tone === 'burned'
      ? 'remote window burned — five wrong passcodes ended it, scan a fresh code to reopen'
      : tone === 'degraded'
        ? ['relay degraded', remote.relay_health?.reason].filter(Boolean).join(' — ')
        : [
            'phone connected',
            remote.capability && remote.capability.replace('_', ' '),
            remote.remaining_s > 0 && remaining(remote.remaining_s),
          ]
            .filter(Boolean)
            .join(' · ');

  const color = tone === 'connected' ? 'var(--accent-text)' : 'var(--error)';
  const Icon = tone === 'burned' ? ShieldAlert : tone === 'degraded' ? TriangleAlert : Smartphone;
  const label = tone === 'burned' ? 'burned' : tone === 'degraded' ? 'relay' : 'remote';

  return (
    <span
      ref={presence.ref}
      className={`flex shrink-0 items-center gap-2xs ${phaseClass('fade', presence.phase, presence.instant)}`}
    >
      <Tooltip content={detail} side="bottom">
        <span
          className="flex items-center gap-xs whitespace-nowrap rounded-sm border px-sm py-xs font-mono text-body font-medium sm:px-sm"
          style={{
            borderColor: `color-mix(in srgb, ${color} 40%, transparent)`,
            color,
          }}
        >
          <Icon size={ICON.inline} strokeWidth={1.5} />
          {/* the word is a phone-width trim (mobile-component-fit), not a
             different signal — the icon (+ pulsing dot, presence only)
             alone still reads at 40 characters' worth of header space */}
          <span className="hidden sm:inline">{label}</span>
          {tone === 'connected' && (
            <span className="vori-task-pulse h-[5px] w-[5px] rounded-pill" style={{ background: color }} />
          )}
        </span>
      </Tooltip>
      <span className="hidden sm:contents"><InfoIcon surface="remote" /></span>
    </span>
  );
}
