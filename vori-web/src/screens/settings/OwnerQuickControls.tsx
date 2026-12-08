/**
 * Owner detection, from the places you pick a microphone: the quick device
 * picker and Settings > Voice > Devices. A voiceprint recorded on one
 * microphone can reject you on another, so the switch and the way to
 * re-record sit right under the microphone list.
 *
 * Not a second store: the switch reads `settings.owner` and fires the same
 * `owner_set` act as Settings > Voice > Listening (OwnerDetection.tsx), and
 * the link opens that screen's own guided recording. Absent without a
 * voiceprint, on an older backend, and on a phone (these are the computer's).
 *
 * Two shapes. On Settings > Voice > Devices (default) there is no switch —
 * the Listening tab owns it — only whether THIS mic has a voiceprint, with a
 * Button to record or re-record. The voice-bar popover passes `withToggle`:
 * it is the quick-fix place when Ginu ignores you, so it keeps the switch.
 *
 * The switch stays global; the sentence and the link follow the mic in use
 * (per-mic plan §6): its own voiceprint to re-record, or none yet to record.
 * The link always records for whatever mic is in use when the recording
 * starts, so a stale link cannot record for the wrong one.
 */
import { CircleCheck } from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { Button } from '../../components/Button';
import { isRemoteClient } from '../../remote/connect';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { useWired } from '../../store/wired';
import { useOwnerAct, useOwnerState } from './OwnerDetection';
import { ICON } from '../../components/icons'

const RECORD = '/settings/voice?tab=Listening&record=1';

export function OwnerQuickControls({ onNavigate, withToggle = false }: { onNavigate?: () => void; withToggle?: boolean }) {
  const owner = useOwnerState();
  const { wired } = useWired({ acts: ['owner_set'] });
  const action = useOwnerAct();
  const navigate = useNavigate();
  if (isRemoteClient() || !wired || !owner) return null;
  const mic = owner.prints ? owner.mic : undefined;
  if (!withToggle) {
    // A mic that can't be told apart shares the one print; otherwise ask the mic itself.
    const has = mic?.key_id ? mic.has_print : owner.print.status === 'recorded';
    const go = () => { onNavigate?.(); navigate(RECORD); };
    return <div className="space-y-sm" role="group" aria-label="Voice fingerprint for this mic">
      {has
        ? <div className="flex flex-wrap items-center justify-between gap-md">
            <p className="flex items-center gap-sm text-body text-fg"><CircleCheck size={ICON.control} className="shrink-0 text-ok" aria-hidden="true" />Voice fingerprint recorded for this mic</p>
            <Button size="touch" variant="secondary" disabled={!owner.can_record} onClick={go}>Re-record</Button>
          </div>
        : <div className="space-y-sm">
            <p className="text-body text-fg-muted">Record a voice fingerprint for this mic so Ginu knows it is you on it.</p>
            <Button size="touch" variant="secondary" disabled={!owner.can_record} onClick={go}>Record a voice fingerprint</Button>
          </div>}
      {!owner.can_record && owner.record_blocker && <p className="text-body text-fg-muted">{owner.record_blocker}</p>}
    </div>;
  }
  if (owner.print.status !== 'recorded') return null;
  const [helper, linkText] = !mic?.key_id
    ? ['Your voiceprint was recorded on one microphone. If Ginu ignores you on this one, re-record it here or turn this off.', 'Re-record voiceprint']
    : mic.has_print
      ? ['Your voiceprint for this microphone. If Ginu ignores you on it, re-record it here or turn this off.', 'Re-record voiceprint for this mic']
      : ['No voiceprint for this microphone yet. Ginu is using your others, more loosely.', 'Record a voiceprint for this mic'];
  return <div className="space-y-2xs" role="group" aria-label="Owner detection">
    <div className="flex items-center justify-between gap-md">
      <span className="text-body text-fg">Owner detection</span>
      <EnableToggle label="Owner detection" enabled={owner.active} pending={action.pending === 'owner_set'}
        disabled={!!owner.env_override || !!action.pending}
        onToggle={(next) => action.run('owner_set', { enabled: next })} />
    </div>
    <p className="text-label text-fg-muted">{helper}</p>
    <Link to={RECORD} onClick={onNavigate}
      className="block text-label text-fg-muted underline transition hover:text-fg">{linkText}</Link>
    {action.notice.error && <p className="text-label text-error" role="alert">{action.notice.text}</p>}
  </div>;
}
