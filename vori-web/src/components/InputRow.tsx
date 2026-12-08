/**
 * The block under the conversation: the composer box (`Draft`) with Attach and
 * Send beside it, then the face, the state word, the mutes and the standing AI
 * disclaimer. It is a footer of its own, so the box grows upward over the
 * transcript instead of scrolling inside a fixed-height field.
 */

import { Draft, fileDropProps } from './Draft';
import { MuteButtons } from './VoiceBar';
import { Face, Plinth, STATE_WORD, stateColorVar } from './Face';
import { useSession } from '../store/slices';
import { useDisplayActivity } from './useDisplayActivity';
import { ROW_RULE } from './Divider';

/** The state word, face, plinth and mutes — InputRow's own footer, pulled
 *  out so a caller that shows those controls somewhere else (the floating
 *  bar's popover, Home's pinned phone bar, mobile-view task 15) can still
 *  reach them without a second, drifting copy of the markup. */
export function StatusRow({ className = 'flex items-center gap-md' }: { className?: string }) {
  const session = useSession((s) => s.data);
  const displayActivity = useDisplayActivity();
  return (
    <div className={className}>
      <span className="shrink-0"><Face activity={displayActivity} bold /></span>
      <span
        className="shrink-0 font-mono text-label font-semibold uppercase"
        style={{ color: stateColorVar(displayActivity), letterSpacing: '0.5px' }}
      >
        {STATE_WORD[displayActivity] ?? displayActivity}
      </span>
      <span className="shrink-0"><Plinth activity={displayActivity} /></span>
      {/* the one unbounded-length thing in this row — a tool name, a
          path — so it is the one that gives way: it shrinks and ellipses
          rather than pushing the word, the meter or the mute buttons
          (fixed sizes, a 44px tap target among them) off the edge. */}
      {session.activity_detail && (
        <span className="min-w-0 flex-1 truncate font-mono text-body text-fg-faint">{session.activity_detail}</span>
      )}
      <span className="ml-auto flex shrink-0">
        <MuteButtons />
      </span>
    </div>
  );
}

export function InputRow({ compact }: {
  /** Drop the status row — the face, the state word, the plinth and the
   *  mutes. The floating bar's popover already carries every one of them
   *  directly beneath it, and Home's phone layout reaches them from the
   *  phone nav bar — either way, showing them again here would be the same
   *  row twice a few pixels apart. */
  compact?: boolean;
} = {}) {
  return (
    <div
      // Full (desktop) row: sized to its content, voice controls right under its top rule.
      className={`flex min-w-0 shrink-0 flex-col px-2xl ${
        compact ? 'pb-0 pt-sm' : 'pb-sm pt-sm'} ${ROW_RULE.above}`}
      data-key-scope="conversation"
      // dropping a file anywhere on the controls attaches it too
      {...fileDropProps}
    >
      <Draft />
      {!compact && <StatusRow className="flex items-center gap-md" />}
      {/* Quiet standing disclaimer: the smallest role, muted, no padding of its
          own — the controls sit directly on it. */}
      <p className="-mx-lg select-none text-balance text-center text-label leading-tight tracking-tight text-fg-faint md:mx-0 md:tracking-normal">
        Ginu uses AI and can make mistakes. Check important work.
      </p>
    </div>
  );
}
